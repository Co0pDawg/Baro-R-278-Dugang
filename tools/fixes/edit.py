"""Shared editing session for the fix modules: find, rewire, add and remove items.

Items are always found by identifier and rect, never by ID. Each fix builds one
`SubEdit`, makes its changes, and calls `commit()`, which writes only the item
blocks it touched (attribute order, line endings and every other line stay
byte-identical) and appends new items before `</Submarine>`.
"""

from __future__ import annotations

from collections.abc import Mapping
import math
import re
import xml.etree.ElementTree as ET

from tools.xmltext import (
    IdAllocator,
    ItemBlock,
    XmlEditError,
    add_pin_link,
    apply_replacements,
    build_wire_index,
    clone_item_block,
    clone_wire_block,
    detect_newline,
    find_one,
    insert_items_before_closing,
    iter_item_blocks,
    remove_block_span,
    remove_pin_link,
    route_wire,
    set_attr_in_tag,
)

Rect = tuple[int, int, int, int]
SLOT_STEP = 16
SLOT_REACH = 512
_HULL_RE = re.compile(r'^  <Hull\b[^>]*\brect="([^"]+)"', re.M)


def _rect_of(text: str) -> Rect:
    """Read the `rect` of an item block's opening tag."""
    match = re.search(r'\brect="([^"]+)"', text)
    if match is None:
        raise XmlEditError("item block has no rect")
    x, y, w, h = (int(float(v)) for v in match.group(1).split(","))
    return (x, y, w, h)


def _center(rect: Rect) -> tuple[float, float]:
    """Centre of a Barotrauma rect (the rect hangs down from y)."""
    x, y, w, h = rect
    return (x + w / 2.0, y - h / 2.0)


def _overlaps(a: Rect, b: Rect) -> bool:
    """Return whether two rects share area (touching edges do not count)."""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and bx < ax + aw and ay - ah < by and by - bh < ay


class SubEdit:
    """One fix's edits to the submarine text, applied together by `commit()`."""

    def __init__(self, text: str) -> None:
        """Index the sub's item blocks, wires and hulls."""
        self.text = text
        self.newline = detect_newline(text)
        self.blocks = iter_item_blocks(text)
        self.by_id: dict[int, ItemBlock] = {b.item_id: b for b in self.blocks}
        self.order: dict[int, int] = {b.item_id: i for i, b in enumerate(self.blocks)}
        self.wires_by_id, self.wire_ends = build_wire_index(self.blocks)
        self.current: dict[int, str] = {}
        self.removed: set[int] = set()
        self.new_ids: list[int] = []
        self.ids = IdAllocator(text)
        self.hulls: list[Rect] = []
        for match in _HULL_RE.finditer(text):
            x, y, w, h = (int(float(v)) for v in match.group(1).split(","))
            self.hulls.append((x, y, w, h))

    # -- lookup -----------------------------------------------------------
    def find(self, identifier: str, rect: Rect) -> int:
        """Return the ID of the one item with this identifier and rect."""
        block = find_one(
            self.blocks, identifier=identifier, rect=rect, label=f"{identifier}@{rect}"
        )
        return block.item_id

    def block_text(self, item_id: int) -> str:
        """Return an item's current text (edited or new)."""
        if item_id in self.removed:
            raise XmlEditError(f"item #{item_id} was removed")
        if item_id in self.current:
            return self.current[item_id]
        return self.by_id[item_id].text

    def elem(self, item_id: int) -> ET.Element:
        """Parse an item's current text."""
        return ET.fromstring(self.block_text(item_id))

    def rect(self, item_id: int) -> Rect:
        """Return an item's rect."""
        return _rect_of(self.block_text(item_id))

    def links(self, item_id: int, pin: str) -> list[int]:
        """Return the wire IDs on one pin, in saved order."""
        panel = self.elem(item_id).find("ConnectionPanel")
        if panel is None:
            return []
        for node in panel:
            if node.tag in ("input", "output") and node.get("name") == pin:
                return [int(link.get("w") or "0") for link in node.findall("link")]
        raise XmlEditError(f"item #{item_id} has no pin {pin!r}")

    def hull_index(self, rect: Rect) -> int | None:
        """Return the index of the hull holding a rect's centre, or `None`."""
        cx, cy = _center(rect)
        for index, (x, y, w, h) in enumerate(self.hulls):
            if x <= cx <= x + w and y - h <= cy <= y:
                return index
        return None

    # -- attributes -------------------------------------------------------
    def set_attr(
        self, item_id: int, tag: str, attr: str, new: str, *, old: str
    ) -> None:
        """Change one attribute, which must currently read `old`."""
        self.current[item_id] = set_attr_in_tag(
            self.block_text(item_id), tag, attr, new, expected_old=old
        )

    # -- wires ------------------------------------------------------------
    def wire_between(self, a: int, pin_a: str, b: int, pin_b: str) -> int:
        """Return the one base wire joining two pins."""
        found = [
            wid
            for wid, ends in self.wire_ends.items()
            if wid not in self.removed
            and len(ends) == 2
            and {(ends[0][0].item_id, ends[0][1]), (ends[1][0].item_id, ends[1][1])}
            == {(a, pin_a), (b, pin_b)}
        ]
        if len(found) != 1:
            raise XmlEditError(
                f"expected 1 wire #{a}.{pin_a} <-> #{b}.{pin_b}, found {len(found)}"
            )
        return found[0]

    def disconnect(self, a: int, pin_a: str, b: int, pin_b: str) -> None:
        """Remove the wire joining two pins and its links."""
        wid = self.wire_between(a, pin_a, b, pin_b)
        for item_id, pin in ((a, pin_a), (b, pin_b)):
            self.current[item_id] = remove_pin_link(self.block_text(item_id), pin, wid)
        self.removed.add(wid)

    def _template_wire(self, item_ids: tuple[int, ...]) -> str:
        """Pick a wire already linked to one of `item_ids`, hidden ones first."""
        for want_hidden in (True, False):
            for item_id in item_ids:
                if item_id not in self.by_id:
                    continue
                panel = self.by_id[item_id].elem.find("ConnectionPanel")
                if panel is None:
                    continue
                for link in panel.iter("link"):
                    wire = self.wires_by_id.get(int(link.get("w") or "0"))
                    if wire is None:
                        continue
                    hidden = wire.elem.get("HiddenInGame") == "True"
                    if hidden == want_hidden:
                        return wire.text
        raise XmlEditError(f"no template wire on items {item_ids}")

    def connect(
        self, a: int, pin_a: str, b: int, pin_b: str, *, like: int | None = None
    ) -> int:
        """Add a right-angle wire from `a.pin_a` to `b.pin_b`; return its ID.

        The wire copies the type and HiddenInGame of a wire already on `like`,
        `a` or `b`. Its first node sits at whichever end comes first in the
        file, so node 0 is at the wire's first connection.
        """
        template = self._template_wire(tuple(i for i in (like, a, b) if i is not None))
        wid = self.ids.next_id()
        ends = sorted(
            ((a, pin_a), (b, pin_b)),
            key=lambda end: self.order.get(end[0], len(self.order) + end[0]),
        )
        pos_first = _center(self.rect(ends[0][0]))
        pos_second = _center(self.rect(ends[1][0]))
        nodes = route_wire(pos_first, pos_second)
        self.current[wid] = clone_wire_block(
            template, new_id=wid, pos_a=pos_first, pos_b=pos_second, nodes=nodes
        )
        self.new_ids.append(wid)
        for item_id, pin in ends:
            self.current[item_id] = add_pin_link(
                self.block_text(item_id), pin, wid, self.newline
            )
        return wid

    # -- items ------------------------------------------------------------
    def remove_item(self, item_id: int) -> None:
        """Remove a base item and every base wire on its pins.

        Raises:
            XmlEditError: If this session added the item or a wire on it, since
                only the base wires' other ends are known here.
        """
        if item_id in self.new_ids:
            raise XmlEditError(f"item #{item_id} was added by this fix")
        elem = self.elem(item_id)
        panel = elem.find("ConnectionPanel")
        if panel is not None:
            for node in panel:
                if node.tag not in ("input", "output"):
                    continue
                for link in node.findall("link"):
                    wid = int(link.get("w") or "0")
                    if wid in self.new_ids:
                        raise XmlEditError(f"item #{item_id} has new wire #{wid}")
                    for other, pin, _tag in self.wire_ends.get(wid, []):
                        if (
                            other.item_id != item_id
                            and other.item_id not in self.removed
                        ):
                            self.current[other.item_id] = remove_pin_link(
                                self.block_text(other.item_id), pin, wid
                            )
                    self.removed.add(wid)
        self.removed.add(item_id)

    def _free_slot(self, size: tuple[int, int], anchor: int) -> Rect:
        """Nearest free spot by the anchor: same row first, same hull, no overlap."""
        ax, ay, _aw, _ah = self.rect(anchor)
        want_hull = self.hull_index(self.rect(anchor))
        taken = [
            _rect_of(self.block_text(i))
            for i in list(self.by_id) + self.new_ids
            if i not in self.removed
            and i not in self.wires_by_id
            and not (i in self.new_ids and "<Wire " in self.block_text(i))
        ]
        offsets = range(-SLOT_REACH, SLOT_REACH + 1, SLOT_STEP)
        candidates = sorted(
            ((dx, dy) for dx in offsets for dy in offsets),
            key=lambda d: (abs(d[1]), abs(d[0]), d[1], d[0]),
        )
        w, h = size
        for dx, dy in candidates:
            rect = (ax + dx, ay + dy, w, h)
            if self.hull_index(rect) != want_hull:
                continue
            if any(_overlaps(rect, other) for other in taken):
                continue
            return rect
        raise XmlEditError(f"no free slot near item #{anchor}")

    def add_part(
        self,
        identifier: str,
        anchor: int,
        component: Mapping[str, Mapping[str, str]] | None = None,
    ) -> int:
        """Clone the nearest existing `identifier` into a free slot by `anchor`."""
        cx, cy = _center(self.rect(anchor))
        templates = [
            b
            for b in self.blocks
            if b.identifier == identifier
            and b.item_id not in self.removed
            and b.elem.get("HiddenInGame") == "True"
        ]
        if not templates:
            raise XmlEditError(f"no {identifier} in the sub to clone")
        template = min(
            templates,
            key=lambda b: (math.dist(b.center, (cx, cy)), b.item_id),
        )
        _x, _y, w, h = template.rect
        x, y, w, h = self._free_slot((w, h), anchor)
        new_id = self.ids.next_id()
        self.current[new_id] = clone_item_block(
            template.text,
            new_id=new_id,
            new_rect=f"{x},{y},{w},{h}",
            component_attrs=component,
        )
        self.new_ids.append(new_id)
        return new_id

    # -- output -----------------------------------------------------------
    def commit(self) -> str:
        """Return the sub text with every edit, removal and new item applied."""
        replacements: list[tuple[int, int, str]] = []
        for item_id, block in self.by_id.items():
            if item_id in self.removed:
                replacements.append(remove_block_span(self.text, block))
            elif item_id in self.current and self.current[item_id] != block.text:
                replacements.append((block.start, block.end, self.current[item_id]))
        text = apply_replacements(self.text, replacements)
        new_blocks = [self.current[i] for i in self.new_ids if i not in self.removed]
        return insert_items_before_closing(text, new_blocks)


def already_applied(name: str) -> XmlEditError:
    """Return the error a fix raises when it finds its own output."""
    return XmlEditError(f"{name} already applied")
