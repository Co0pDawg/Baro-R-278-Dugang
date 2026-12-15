"""Text-level XML inspection and targeted editing helpers for Barotrauma subs.

All edits operate directly on source text spans so untouched XML lines,
attribute order, and line endings remain byte-for-byte identical.
ElementTree is used read-only for parsing attributes and connection graphs.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import re
import xml.etree.ElementTree as ET

MAX_VALID_ID = 65530

_ITEM_OPEN_RE = re.compile(r'^  <Item\b(?:[^>"\']*|"[^"]*"|\'[^\']*\')*>', re.M)
_ENTITY_ID_RE = re.compile(r'^  <\w+\b[^>]*?\bID="(\d+)"', re.M)
_CLOSE_ITEM = "  </Item>"
_LINKED_SUB_OPEN_RE = re.compile(r"^  <LinkedSubmarine\b", re.M)


class XmlEditError(Exception):
    """Raised when a text-level XML match or edit precondition fails."""


@dataclass(frozen=True)
class ItemBlock:
    """A single top-level `<Item>` block in the submarine XML text."""

    start: int
    end: int
    text: str
    elem: ET.Element

    @property
    def item_id(self) -> int:
        """Return the integer ID of this item."""
        raw = self.elem.get("ID")
        if raw is None:
            raise XmlEditError("Item block missing ID attribute")
        return int(raw)

    @property
    def identifier(self) -> str:
        """Return the item identifier attribute."""
        return self.elem.get("identifier") or ""

    @property
    def rect(self) -> tuple[int, int, int, int]:
        """Return the parsed `(x, y, w, h)` integer rectangle."""
        raw = self.elem.get("rect")
        if raw is None:
            raise XmlEditError(f"Item {self.identifier} missing rect attribute")
        parts = [int(float(v)) for v in raw.split(",")]
        if len(parts) != 4:
            raise XmlEditError(f"Item {self.identifier} has malformed rect={raw!r}")
        return (parts[0], parts[1], parts[2], parts[3])

    @property
    def xy(self) -> tuple[int, int]:
        """Return the `(x, y)` origin from the item's `rect`."""
        x, y, _, _ = self.rect
        return (x, y)

    @property
    def center(self) -> tuple[float, float]:
        """Return the visual centre `(cx, cy)` in Barotrauma coordinates."""
        x, y, w, h = self.rect
        return (x + w / 2.0, y - h / 2.0)


def detect_newline(text: str) -> str:
    """Detect whether the XML text uses CRLF or LF line endings.

    Args:
        text: Submarine XML text.

    Returns:
        `"\\r\\n"` if CRLF is present, otherwise `"\\n"`.
    """
    return "\r\n" if "\r\n" in text else "\n"


def iter_item_blocks(text: str) -> list[ItemBlock]:
    """Locate every top-level `<Item>` block with exact character spans.

    Args:
        text: Submarine XML text.

    Returns:
        List of `ItemBlock` objects in document order.

    Raises:
        XmlEditError: If an `<Item>` tag is unclosed or malformed.
    """
    blocks: list[ItemBlock] = []
    pos = 0
    while True:
        match = _ITEM_OPEN_RE.search(text, pos)
        if match is None:
            break
        if match.group(0).endswith("/>"):
            end = match.end()
        else:
            close_idx = text.find(_CLOSE_ITEM, match.end())
            if close_idx == -1:
                raise XmlEditError(
                    f"Unclosed <Item> starting at offset {match.start()}"
                )
            end = close_idx + len(_CLOSE_ITEM)
        block_text = text[match.start() : end]
        try:
            elem = ET.fromstring(block_text)
        except ET.ParseError as err:
            raise XmlEditError(
                f"Malformed <Item> at offset {match.start()}: {err}"
            ) from err
        blocks.append(
            ItemBlock(start=match.start(), end=end, text=block_text, elem=elem)
        )
        pos = end
    return blocks


def max_entity_id(text: str) -> int:
    """Return the highest numeric `ID` attribute among top-level submarine entities.

    Args:
        text: Submarine XML text.

    Returns:
        Maximum entity ID found (or 0 if none).
    """
    ids = [int(m.group(1)) for m in _ENTITY_ID_RE.finditer(text)]
    return max(ids) if ids else 0


class IdAllocator:
    """Sequential entity ID allocator starting above the current max ID."""

    def __init__(self, text: str) -> None:
        """Initialise the allocator from existing submarine XML text.

        Args:
            text: Current submarine XML text.
        """
        self._next_id = max_entity_id(text) + 1

    def next_id(self) -> int:
        """Allocate and return the next valid entity ID.

        Returns:
            Unique integer ID strictly below 65531.

        Raises:
            XmlEditError: If the allocated ID reaches 65531.
        """
        allocated = self._next_id
        if allocated > MAX_VALID_ID:
            raise XmlEditError(f"Entity ID {allocated} exceeds limit {MAX_VALID_ID}")
        self._next_id += 1
        return allocated


def find_items(
    blocks: Sequence[ItemBlock],
    *,
    identifier: str | None = None,
    xy: tuple[int, int] | None = None,
    rect: tuple[int, int, int, int] | None = None,
    predicate: Callable[[ItemBlock], bool] | None = None,
    expected: int | None = None,
    label: str = "item",
) -> list[ItemBlock]:
    """Find item blocks by content criteria and assert the expected count.

    Args:
        blocks: Sequence of parsed `ItemBlock` instances.
        identifier: Optional exact item `identifier` to match.
        xy: Optional `(x, y)` origin from `rect` to match.
        rect: Optional full `(x, y, w, h)` rect to match.
        predicate: Optional additional filter callback.
        expected: If provided, assert exact match count.
        label: Descriptive label used in error messages.

    Returns:
        List of matching `ItemBlock` instances.

    Raises:
        XmlEditError: If `expected` is provided and the match count differs.
    """
    matches: list[ItemBlock] = []
    for block in blocks:
        if identifier is not None and block.identifier != identifier:
            continue
        if xy is not None and block.xy != xy:
            continue
        if rect is not None and block.rect != rect:
            continue
        if predicate is not None and not predicate(block):
            continue
        matches.append(block)
    if expected is not None and len(matches) != expected:
        raise XmlEditError(
            f"Expected {expected} match(es) for {label}, found {len(matches)}"
        )
    return matches


def find_one(
    blocks: Sequence[ItemBlock],
    *,
    identifier: str | None = None,
    xy: tuple[int, int] | None = None,
    rect: tuple[int, int, int, int] | None = None,
    predicate: Callable[[ItemBlock], bool] | None = None,
    label: str = "item",
) -> ItemBlock:
    """Find exactly one item block matching the given content criteria.

    Args:
        blocks: Sequence of parsed `ItemBlock` instances.
        identifier: Optional exact item `identifier` to match.
        xy: Optional `(x, y)` origin from `rect` to match.
        rect: Optional full `(x, y, w, h)` rect to match.
        predicate: Optional additional filter callback.
        label: Descriptive label used in error messages.

    Returns:
        The unique matching `ItemBlock`.

    Raises:
        XmlEditError: If zero or multiple items match.
    """
    return find_items(
        blocks,
        identifier=identifier,
        xy=xy,
        rect=rect,
        predicate=predicate,
        expected=1,
        label=label,
    )[0]


def build_wire_index(
    blocks: Sequence[ItemBlock],
) -> tuple[dict[int, ItemBlock], dict[int, list[tuple[ItemBlock, str, str]]]]:
    """Build read-only lookup maps for wires and pin endpoints.

    Args:
        blocks: Sequence of all `ItemBlock` objects in the sub.

    Returns:
        Tuple of `(wires_by_id, wire_endpoints)` where `wire_endpoints[wire_id]`
        lists `(item_block, pin_name, pin_tag)` tuples.
    """
    wires_by_id: dict[int, ItemBlock] = {}
    wire_endpoints: dict[int, list[tuple[ItemBlock, str, str]]] = {}
    for block in blocks:
        if block.elem.find("Wire") is not None:
            wires_by_id[block.item_id] = block
        cp = block.elem.find("ConnectionPanel")
        if cp is None:
            continue
        for pin in cp:
            if pin.tag not in ("input", "output"):
                continue
            pin_name = pin.get("name") or ""
            for link in pin.findall("link"):
                raw_w = link.get("w")
                if raw_w is None:
                    continue
                wire_endpoints.setdefault(int(raw_w), []).append(
                    (block, pin_name, pin.tag)
                )
    return wires_by_id, wire_endpoints


def find_wire_between(
    blocks: Sequence[ItemBlock],
    item_a: ItemBlock,
    pin_a: str,
    item_b: ItemBlock,
    pin_b: str,
    *,
    label: str = "wire",
) -> ItemBlock:
    """Find the unique wire connecting `(item_a, pin_a)` and `(item_b, pin_b)`.

    Args:
        blocks: Sequence of all `ItemBlock` objects.
        item_a: First endpoint item.
        pin_a: Pin name on `item_a`.
        item_b: Second endpoint item.
        pin_b: Pin name on `item_b`.
        label: Descriptive label for error messages.

    Returns:
        The unique `ItemBlock` for the connecting wire.

    Raises:
        XmlEditError: If zero or multiple wires connect those two pins.
    """
    wires_by_id, wire_endpoints = build_wire_index(blocks)
    matches: list[ItemBlock] = []
    target_a = (item_a.item_id, pin_a)
    target_b = (item_b.item_id, pin_b)
    for wid, ends in wire_endpoints.items():
        if len(ends) != 2:
            continue
        pair = {(ends[0][0].item_id, ends[0][1]), (ends[1][0].item_id, ends[1][1])}
        if pair == {target_a, target_b} and wid in wires_by_id:
            matches.append(wires_by_id[wid])
    if len(matches) != 1:
        raise XmlEditError(
            f"Expected 1 wire for {label} ({item_a.identifier}@{item_a.xy}.{pin_a} <-> "
            f"{item_b.identifier}@{item_b.xy}.{pin_b}), found {len(matches)}"
        )
    return matches[0]


def set_attr_in_tag(
    block_text: str,
    tag_name: str,
    attr_name: str,
    new_value: str,
    *,
    expected_old: str | None = None,
) -> str:
    """Replace an attribute value inside the first matching `<tag_name ...>` tag.

    Args:
        block_text: XML text containing the tag.
        tag_name: Exact XML element tag name (e.g. `"Item"`, `"XorComponent"`).
        attr_name: Exact attribute name to modify.
        new_value: Replacement attribute value (already XML-escaped if needed).
        expected_old: If given, require the existing value to equal this string.

    Returns:
        Updated XML text with only that attribute changed.

    Raises:
        XmlEditError: If the tag or attribute is missing, ambiguous, or does not
            match `expected_old`.
    """
    tag_re = re.compile(rf"<{re.escape(tag_name)}\b(?:[^>\"']|\"[^\"]*\"|'[^']*')*>")
    tag_matches = list(tag_re.finditer(block_text))
    if len(tag_matches) != 1:
        raise XmlEditError(f"Expected 1 <{tag_name}> tag, found {len(tag_matches)}")
    tag_match = tag_matches[0]
    tag_str = tag_match.group(0)

    attr_re = re.compile(rf'(\s{re.escape(attr_name)}=")([^"]*)(")')
    attr_matches = list(attr_re.finditer(tag_str))
    if len(attr_matches) != 1:
        raise XmlEditError(
            f"Expected 1 {attr_name} attribute on <{tag_name}>, found {len(attr_matches)}"
        )
    attr_match = attr_matches[0]
    old_value = attr_match.group(2)
    if expected_old is not None and old_value != expected_old:
        raise XmlEditError(
            f"Attribute {tag_name}.{attr_name} expected {expected_old!r}, found {old_value!r}"
        )
    new_tag = tag_str[: attr_match.start(2)] + new_value + tag_str[attr_match.end(2) :]
    return block_text[: tag_match.start()] + new_tag + block_text[tag_match.end() :]


def _empty_connection_panel_pins(block_text: str) -> str:
    """Clear all `<link ... />` children from every pin in a cloned item block."""
    pin_re = re.compile(
        r'(<(input|output)\s+name="[^"]+">)(.*?)(</\2>)',
        re.S,
    )

    def _collapse(match: re.Match[str]) -> str:
        open_tag = match.group(1)
        return open_tag[:-1] + " />"

    return pin_re.sub(_collapse, block_text)


def clone_item_block(
    template_text: str,
    *,
    new_id: int,
    new_rect: str,
    item_attrs: Mapping[str, str] | None = None,
    component_attrs: Mapping[str, Mapping[str, str]] | None = None,
) -> str:
    """Clone an existing `<Item>` XML block with a new ID, rect, and empty pins.

    Args:
        template_text: Raw XML text of an existing item of the same identifier.
        new_id: Unique entity ID for the clone.
        new_rect: New `rect` string `"x,y,w,h"`.
        item_attrs: Optional attributes to update on the outer `<Item>` tag.
        component_attrs: Optional mapping of `{ComponentTag: {attr: value}}`.

    Returns:
        Text of the new `<Item>` block.
    """
    cloned = set_attr_in_tag(template_text, "Item", "ID", str(new_id))
    cloned = set_attr_in_tag(cloned, "Item", "rect", new_rect)
    if item_attrs:
        for attr, val in item_attrs.items():
            cloned = set_attr_in_tag(cloned, "Item", attr, val)
    if component_attrs:
        for comp_tag, attrs in component_attrs.items():
            for attr, val in attrs.items():
                cloned = set_attr_in_tag(cloned, comp_tag, attr, val)
    return _empty_connection_panel_pins(cloned)


def format_nodes(nodes: Sequence[tuple[float, float]]) -> str:
    """Format wire coordinate pairs into Barotrauma's semicolon-separated `nodes`.

    Args:
        nodes: Sequence of `(x, y)` points (two or more).

    Returns:
        Semicolon-separated coordinate string.
    """
    parts: list[str] = []
    for x, y in nodes:
        for coord in (x, y):
            if float(coord).is_integer():
                parts.append(str(int(coord)))
            else:
                parts.append(f"{coord:g}")
    return ";".join(parts)


def route_wire(
    pos_a: tuple[float, float],
    pos_b: tuple[float, float],
) -> list[tuple[float, float]]:
    """Create a simple 2-to-3 point orthogonal path between two item centres.

    Args:
        pos_a: Start `(x, y)` coordinates.
        pos_b: End `(x, y)` coordinates.

    Returns:
        List of 2 or 3 `(x, y)` path points.
    """
    ax, ay = round(pos_a[0], 1), round(pos_a[1], 1)
    bx, by = round(pos_b[0], 1), round(pos_b[1], 1)
    if ax == bx or ay == by:
        return [(ax, ay), (bx, by)]
    return [(ax, ay), (bx, ay), (bx, by)]


def clone_wire_block(
    template_text: str,
    *,
    new_id: int,
    pos_a: tuple[float, float],
    pos_b: tuple[float, float],
    hidden: bool | None = None,
    nodes: Sequence[tuple[float, float]] | None = None,
) -> str:
    """Clone an existing wire item block with a new ID and routed `nodes`.

    Args:
        template_text: Raw XML text of an existing wire of the desired colour.
        new_id: Unique entity ID for the new wire.
        pos_a: Start endpoint position.
        pos_b: End endpoint position.
        hidden: Optional `HiddenInGame` override (`True`/`False`).
        nodes: Optional explicit node sequence; defaults to `route_wire(pos_a, pos_b)`.

    Returns:
        Text of the new wire `<Item>` block.
    """
    wire_nodes = list(nodes) if nodes is not None else route_wire(pos_a, pos_b)
    rect_x = int(round(pos_a[0]))
    rect_y = int(round(pos_a[1]))
    cloned = set_attr_in_tag(template_text, "Item", "ID", str(new_id))
    cloned = set_attr_in_tag(cloned, "Item", "rect", f"{rect_x},{rect_y},42,16")
    if hidden is not None:
        cloned = set_attr_in_tag(
            cloned,
            "Item",
            "HiddenInGame",
            "True" if hidden else "False",
        )
    cloned = set_attr_in_tag(cloned, "Wire", "nodes", format_nodes(wire_nodes))
    return cloned


def set_wire_nodes(block_text: str, nodes: Sequence[tuple[float, float]]) -> str:
    """Update the `nodes` attribute on an existing wire `<Item>` block.

    Args:
        block_text: Existing wire `<Item>` XML text.
        nodes: New sequence of `(x, y)` points.

    Returns:
        Updated wire XML text.
    """
    return set_attr_in_tag(block_text, "Wire", "nodes", format_nodes(nodes))


def add_pin_link(block_text: str, pin_name: str, wire_id: int, newline: str) -> str:
    """Add `<link w="wire_id" />` to a named pin inside `<ConnectionPanel>`.

    Args:
        block_text: Item XML text containing a `<ConnectionPanel>`.
        pin_name: Exact pin `name` attribute.
        wire_id: Wire entity ID to link.
        newline: Line ending sequence (`"\\r\\n"` or `"\\n"`).

    Returns:
        Updated item XML text.

    Raises:
        XmlEditError: If the pin is not found, ambiguous, or already links `wire_id`.
    """
    self_closing_re = re.compile(
        rf'^(?P<indent>[ \t]*)<(?P<tag>input|output)\s+name="{re.escape(pin_name)}"\s*/>',
        re.M,
    )
    open_re = re.compile(
        rf'^(?P<indent>[ \t]*)<(?P<tag>input|output)\s+name="{re.escape(pin_name)}">(?P<body>.*?)</(?P=tag)>',
        re.M | re.S,
    )
    sc_matches = list(self_closing_re.finditer(block_text))
    op_matches = list(open_re.finditer(block_text))
    if len(sc_matches) + len(op_matches) != 1:
        raise XmlEditError(
            f"Expected 1 pin named {pin_name!r}, found {len(sc_matches) + len(op_matches)}"
        )
    if sc_matches:
        m = sc_matches[0]
        indent = m.group("indent")
        tag = m.group("tag")
        replacement = (
            f'{indent}<{tag} name="{pin_name}">{newline}'
            f'{indent}  <link w="{wire_id}" />{newline}'
            f"{indent}</{tag}>"
        )
        return block_text[: m.start()] + replacement + block_text[m.end() :]

    m = op_matches[0]
    body = m.group("body")
    if re.search(rf'<link\s+w="{wire_id}"\b', body):
        raise XmlEditError(f"Pin {pin_name!r} already links wire {wire_id}")
    indent = m.group("indent")
    tag = m.group("tag")
    close_token = f"{indent}</{tag}>"
    insert_line = f'{indent}  <link w="{wire_id}" />{newline}'
    full = m.group(0)
    if not full.endswith(close_token):
        raise XmlEditError(f"Unexpected closing format for pin {pin_name!r}")
    updated_pin = full[: -len(close_token)] + insert_line + close_token
    return block_text[: m.start()] + updated_pin + block_text[m.end() :]


def remove_pin_link(block_text: str, pin_name: str, wire_id: int) -> str:
    """Remove `<link w="wire_id" />` from a named pin inside `<ConnectionPanel>`.

    Collapses the pin back to self-closing form if no links remain.

    Args:
        block_text: Item XML text containing the pin.
        pin_name: Exact pin `name` attribute.
        wire_id: Wire entity ID to unlink.

    Returns:
        Updated item XML text.

    Raises:
        XmlEditError: If the pin or link is missing or ambiguous.
    """
    open_re = re.compile(
        rf'^(?P<indent>[ \t]*)<(?P<tag>input|output)\s+name="{re.escape(pin_name)}">(?P<body>.*?)</(?P=tag)>',
        re.M | re.S,
    )
    matches = list(open_re.finditer(block_text))
    if len(matches) != 1:
        raise XmlEditError(
            f"Expected 1 open pin named {pin_name!r} to unlink wire {wire_id}, found {len(matches)}"
        )
    m = matches[0]
    body = m.group("body")
    link_re = re.compile(rf'[ \t]*<link\s+w="{wire_id}"(?:\s+i="\d+")?\s*/>\r?\n')
    link_matches = list(link_re.finditer(body))
    if len(link_matches) != 1:
        raise XmlEditError(
            f"Expected 1 link to wire {wire_id} on pin {pin_name!r}, found {len(link_matches)}"
        )
    lm = link_matches[0]
    new_body = body[: lm.start()] + body[lm.end() :]
    indent = m.group("indent")
    tag = m.group("tag")
    if "<link" not in new_body:
        updated_pin = f'{indent}<{tag} name="{pin_name}" />'
    else:
        updated_pin = f'{indent}<{tag} name="{pin_name}">{new_body}</{tag}>'
    return block_text[: m.start()] + updated_pin + block_text[m.end() :]


def apply_replacements(
    text: str,
    replacements: Sequence[tuple[int, int, str]],
) -> str:
    """Apply non-overlapping `(start, end, new_text)` span replacements.

    Args:
        text: Original XML text.
        replacements: Sequence of `(start, end, replacement)` tuples.

    Returns:
        Text with all replacements applied.

    Raises:
        XmlEditError: If any two spans overlap.
    """
    ordered = sorted(replacements, key=lambda item: item[0])
    for idx in range(1, len(ordered)):
        if ordered[idx][0] < ordered[idx - 1][1]:
            raise XmlEditError(
                f"Overlapping replacement spans: {ordered[idx - 1][:2]} and {ordered[idx][:2]}"
            )
    result = text
    for start, end, repl in reversed(ordered):
        result = result[:start] + repl + result[end:]
    return result


def remove_block_span(text: str, block: ItemBlock) -> tuple[int, int, str]:
    """Return a replacement tuple that removes `block` and its trailing newline.

    Args:
        text: Submarine XML text.
        block: `ItemBlock` to remove.

    Returns:
        `(start, end, "")` span tuple covering the block and one trailing line break.
    """
    end = block.end
    if text[end : end + 2] == "\r\n":
        end += 2
    elif text[end : end + 1] == "\n":
        end += 1
    return (block.start, end, "")


def insert_items_before_closing(text: str, new_blocks: Sequence[str]) -> str:
    """Insert new `<Item>` blocks after the main sub's own entities.

    The blocks go immediately before the first top-level `<LinkedSubmarine>`
    element when there is one, so an embedded sub's text stays unchanged and
    in place, otherwise immediately before `</Submarine>`.

    Args:
        text: Submarine XML text.
        new_blocks: Ordered sequence of `<Item>` block strings.

    Returns:
        Updated XML text with all new blocks inserted.

    Raises:
        XmlEditError: If `</Submarine>` is not found.
    """
    if not new_blocks:
        return text
    closing = "</Submarine>"
    idx = text.rfind(closing)
    if idx == -1:
        raise XmlEditError("Closing </Submarine> tag not found")
    linked = _LINKED_SUB_OPEN_RE.search(text)
    if linked is not None:
        idx = linked.start()
    nl = detect_newline(text)
    payload = nl.join(new_blocks) + nl
    return text[:idx] + payload + text[idx:]


def rect_center(rect_str: str) -> tuple[float, float]:
    """Compute `(cx, cy)` from a `"x,y,w,h"` rect string.

    Args:
        rect_str: Comma-separated `x,y,w,h` string.

    Returns:
        Centre `(cx, cy)` in Barotrauma coordinates.
    """
    x, y, w, h = (int(float(v)) for v in rect_str.split(","))
    return (x + w / 2.0, y - h / 2.0)
