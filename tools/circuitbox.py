"""CircuitBox XML parsing and signal-graph flattening for Barotrauma submarines.

Format verified against game-saved circuit boxes (a sub saved by the game) and
Barotrauma shared source (`CircuitBox.cs`, `ItemContainer.cs`, `Connection.cs`).
"""

from __future__ import annotations

import collections
from dataclasses import dataclass
import xml.etree.ElementTree as ET

POWER_PINS = frozenset({"power", "power_in", "power_out"})


@dataclass(frozen=True)
class BoxComponent:
    """One `<Component>` entry inside a `<CircuitBox>`."""

    cb_id: str
    position: str
    backing_raw: str
    backing_slot: int | None
    backing_index: int | None
    item_id: int | None
    used_resource: str


@dataclass(frozen=True)
class BoxWire:
    """One `<Wire>` entry inside a `<CircuitBox>`."""

    wire_id: str
    backing_raw: str
    backing_slot: int | None
    backing_index: int | None
    item_id: int | None
    prefab: str
    from_name: str
    from_target: str
    to_name: str
    to_target: str


@dataclass(frozen=True)
class ParsedCircuitBox:
    """Parsed structure of a single `<Item identifier="circuitbox">`."""

    box_id: int
    key: str
    rect: str
    name: str
    comp_slots: tuple[tuple[int, ...], ...]
    wire_slots: tuple[tuple[int, ...], ...]
    contained_comp_ids: frozenset[int]
    contained_wire_ids: frozenset[int]
    input_labels: tuple[tuple[str, str], ...]
    output_labels: tuple[tuple[str, str], ...]
    components: tuple[BoxComponent, ...]
    wires: tuple[BoxWire, ...]
    child_tags: tuple[str, ...]

    def component_by_cb_id(self) -> dict[str, BoxComponent]:
        """Return mapping from circuit-box-local component id to `BoxComponent`."""
        return {comp.cb_id: comp for comp in self.components}


@dataclass(frozen=True)
class FlattenedGraph:
    """Flattened connection graph with all circuit boxes transparently expanded.

    Attributes:
        directed_edges: Set of `(src_id, src_pin, dst_id, dst_pin)` directed
            connections over all non-wire, non-box items (same-kind loose edges
            such as junctionbox bus links are stored in both directions).
        undirected_edges: Sorted unique undirected pairs
            `((id_a, pin_a), (id_b, pin_b))` across all non-wire, non-box items
            (including both signal and power connections).
        signal_edges: Sorted unique directed `(src_id, src_pin, dst_id, dst_pin)`
            signal connections (excluding power pins).
        power_edges: Sorted unique undirected `((id_a, pin_a), (id_b, pin_b))`
            power connections.
        boxes: Parsed circuit boxes in XML document order.
    """

    directed_edges: frozenset[tuple[int, str, int, str]]
    undirected_edges: tuple[tuple[tuple[int, str], tuple[int, str]], ...]
    signal_edges: tuple[tuple[int, str, int, str], ...]
    power_edges: tuple[tuple[tuple[int, str], tuple[int, str]], ...]
    boxes: tuple[ParsedCircuitBox, ...]


def is_wire_item(elem: ET.Element) -> bool:
    """Return True if an `<Item>` is a standalone wire (not a docking port)."""
    return elem.find("Wire") is not None and elem.find("DockingPort") is None


def item_key(elem: ET.Element) -> str:
    """Return canonical content label `identifier@x,y` for an XML `<Item>`."""
    idf = elem.get("identifier") or elem.tag
    raw_rect = elem.get("rect")
    if raw_rect:
        parts = [int(float(v)) for v in raw_rect.split(",")]
        return f"{idf}@{parts[0]},{parts[1]}"
    return f"{idf}#{elem.get('ID') or ''}"


def parse_backing_item_id(raw: str) -> tuple[int, int] | None:
    """Parse a `backingitemid="slot,index"` attribute into `(slot, index)`.

    Args:
        raw: Attribute string (empty string means unbacked external wire).

    Returns:
        `(slot, index)` pair of non-negative ints, or `None` if empty/invalid.
    """
    if not raw:
        return None
    parts = raw.split(",")
    if len(parts) != 2:
        return None
    try:
        slot = int(parts[0])
        index = int(parts[1])
    except ValueError:
        return None
    if slot < 0 or index < 0:
        return None
    return (slot, index)


def parse_container_slots(contained_attr: str) -> tuple[tuple[int, ...], ...]:
    """Parse an `<ItemContainer contained="...">` string into slot stacks.

    Barotrauma serializes container slots separated by `,` and stacked items
    within a slot separated by `;` (`ItemContainer.cs:1341-1352, 1367-1373`).

    Args:
        contained_attr: Raw `contained` attribute string.

    Returns:
        Tuple of slots, each a tuple of integer item IDs in stack order.
    """
    if not contained_attr:
        return ()
    slots: list[tuple[int, ...]] = []
    for raw_slot in contained_attr.split(","):
        if not raw_slot:
            slots.append(())
            continue
        stack: list[int] = []
        for raw_id in raw_slot.split(";"):
            if not raw_id:
                continue
            try:
                stack.append(int(raw_id))
            except ValueError:
                continue
        slots.append(tuple(stack))
    return tuple(slots)


def resolve_slot_item(
    slots: tuple[tuple[int, ...], ...],
    slot: int | None,
    index: int | None,
) -> int | None:
    """Resolve `(slot, index)` against parsed container slots.

    Args:
        slots: Parsed container slot stacks.
        slot: Zero-based slot index.
        index: Zero-based index within the slot's stack.

    Returns:
        Integer item ID if present, otherwise `None`.
    """
    if slot is None or index is None:
        return None
    if slot < 0 or slot >= len(slots):
        return None
    stack = slots[slot]
    if index < 0 or index >= len(stack):
        return None
    return stack[index]


def parse_circuit_boxes(root: ET.Element) -> list[ParsedCircuitBox]:
    """Parse every `<Item identifier="circuitbox">` in a submarine XML tree.

    Args:
        root: Parsed `<Submarine>` root element.

    Returns:
        List of `ParsedCircuitBox` objects in XML document order.
    """
    boxes: list[ParsedCircuitBox] = []
    for elem in root:
        if elem.tag != "Item":
            continue
        if (elem.get("identifier") or "").lower() != "circuitbox":
            continue
        raw_id = elem.get("ID")
        if raw_id is None:
            continue
        box_id = int(raw_id)
        key = item_key(elem)
        rect = elem.get("rect") or ""

        containers = elem.findall("ItemContainer")
        comp_slots = (
            parse_container_slots(containers[0].get("contained") or "")
            if len(containers) >= 1
            else ()
        )
        wire_slots = (
            parse_container_slots(containers[1].get("contained") or "")
            if len(containers) >= 2
            else ()
        )
        contained_comp_ids = frozenset(iid for stack in comp_slots for iid in stack)
        contained_wire_ids = frozenset(iid for stack in wire_slots for iid in stack)

        cb = elem.find("CircuitBox")
        child_tags: list[str] = []
        input_labels: list[tuple[str, str]] = []
        output_labels: list[tuple[str, str]] = []
        components: list[BoxComponent] = []
        wires: list[BoxWire] = []
        box_name = key

        if cb is not None:
            for child in cb:
                child_tags.append(child.tag)
                tag_lower = child.tag.lower()
                if tag_lower == "inputnode":
                    for ov in child.findall("ConnectionLabelOverride"):
                        pin_n = ov.get("name") or ""
                        val = ov.get("value") or ""
                        if pin_n:
                            input_labels.append((pin_n, val))
                elif tag_lower == "outputnode":
                    for ov in child.findall("ConnectionLabelOverride"):
                        pin_n = ov.get("name") or ""
                        val = ov.get("value") or ""
                        if pin_n:
                            output_labels.append((pin_n, val))
                elif tag_lower == "component":
                    backing_raw = child.get("backingitemid") or ""
                    parsed_back = parse_backing_item_id(backing_raw)
                    slot = parsed_back[0] if parsed_back is not None else None
                    idx = parsed_back[1] if parsed_back is not None else None
                    comp_item_id = resolve_slot_item(comp_slots, slot, idx)
                    components.append(
                        BoxComponent(
                            cb_id=child.get("id") or "",
                            position=child.get("position") or "",
                            backing_raw=backing_raw,
                            backing_slot=slot,
                            backing_index=idx,
                            item_id=comp_item_id,
                            used_resource=child.get("usedresource") or "",
                        )
                    )
                elif tag_lower == "wire":
                    backing_raw = child.get("backingitemid") or ""
                    parsed_back = parse_backing_item_id(backing_raw)
                    slot = parsed_back[0] if parsed_back is not None else None
                    idx = parsed_back[1] if parsed_back is not None else None
                    wire_item_id = resolve_slot_item(wire_slots, slot, idx)
                    fr = child.find("From")
                    to = child.find("To")
                    wires.append(
                        BoxWire(
                            wire_id=child.get("id") or "",
                            backing_raw=backing_raw,
                            backing_slot=slot,
                            backing_index=idx,
                            item_id=wire_item_id,
                            prefab=child.get("prefab") or "",
                            from_name=(fr.get("name") or "") if fr is not None else "",
                            from_target=(fr.get("target") or "")
                            if fr is not None
                            else "",
                            to_name=(to.get("name") or "") if to is not None else "",
                            to_target=(to.get("target") or "")
                            if to is not None
                            else "",
                        )
                    )
                elif tag_lower == "label" and box_name == key:
                    header = (child.get("header") or "").strip()
                    if header:
                        box_name = header

        boxes.append(
            ParsedCircuitBox(
                box_id=box_id,
                key=key,
                rect=rect,
                name=box_name,
                comp_slots=comp_slots,
                wire_slots=wire_slots,
                contained_comp_ids=contained_comp_ids,
                contained_wire_ids=contained_wire_ids,
                input_labels=tuple(input_labels),
                output_labels=tuple(output_labels),
                components=tuple(components),
                wires=tuple(wires),
                child_tags=tuple(child_tags),
            )
        )
    return boxes


def _canonical_pair(
    a: tuple[int, str],
    b: tuple[int, str],
) -> tuple[tuple[int, str], tuple[int, str]]:
    """Return deterministic sorted pair of `(item_id, pin_name)` endpoints."""
    return (a, b) if a <= b else (b, a)


def flatten_graph(root: ET.Element) -> FlattenedGraph:
    """Flatten all circuit boxes in a submarine XML tree into direct connections.

    Joins every box input pin's outside wires to its inside `<Wire>`s, joins
    every box output pin's inside `<Wire>`s to its outside wires, and resolves
    component-to-component `<Wire>`s inside boxes as well as box-to-box paths.

    Args:
        root: Parsed `<Submarine>` root element.

    Returns:
        `FlattenedGraph` containing flattened signal and power edges across
        non-wire, non-box items.
    """
    boxes = parse_circuit_boxes(root)
    box_ids = {b.box_id for b in boxes}
    box_wire_ids: set[int] = set()
    for box in boxes:
        box_wire_ids.update(box.contained_wire_ids)

    # Collect loose-wire endpoints (ignoring wires contained inside circuit boxes,
    # whose internal connectivity is defined by `<CircuitBox><Wire>`).
    loose_wire_ends: dict[int, list[tuple[int, str, str]]] = collections.defaultdict(
        list
    )
    for elem in root:
        if elem.tag != "Item":
            continue
        raw_id = elem.get("ID")
        if raw_id is None:
            continue
        iid = int(raw_id)
        cp = elem.find("ConnectionPanel")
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
                wid = int(raw_w)
                if wid in box_wire_ids:
                    continue
                loose_wire_ends[wid].append((iid, pin_name, pin.tag))

    # Build directed hop map through circuit-box boundary pins and collect direct edges.
    box_pin_out: dict[tuple[int, str], list[tuple[int, str]]] = collections.defaultdict(
        list
    )
    nonbox_to_box: list[tuple[int, str, int, str]] = []
    directed_edges: set[tuple[int, str, int, str]] = set()
    undirected_edges: set[tuple[tuple[int, str], tuple[int, str]]] = set()
    signal_edges: set[tuple[int, str, int, str]] = set()
    power_edges: set[tuple[tuple[int, str], tuple[int, str]]] = set()

    for ends in loose_wire_ends.values():
        if len(ends) != 2:
            continue
        (id_a, pin_a, kind_a), (id_b, pin_b, kind_b) = ends
        is_power = pin_a in POWER_PINS or pin_b in POWER_PINS
        if is_power:
            pair = _canonical_pair((id_a, pin_a), (id_b, pin_b))
            power_edges.add(pair)
            undirected_edges.add(pair)
            if kind_a == "output" and kind_b == "input":
                directed_edges.add((id_a, pin_a, id_b, pin_b))
            elif kind_b == "output" and kind_a == "input":
                directed_edges.add((id_b, pin_b, id_a, pin_a))
            else:
                directed_edges.add((id_a, pin_a, id_b, pin_b))
                directed_edges.add((id_b, pin_b, id_a, pin_a))
            continue

        a_is_box = id_a in box_ids
        b_is_box = id_b in box_ids
        if not a_is_box and not b_is_box:
            pair = _canonical_pair((id_a, pin_a), (id_b, pin_b))
            undirected_edges.add(pair)
            if kind_a == "output" and kind_b == "input":
                directed_edges.add((id_a, pin_a, id_b, pin_b))
                signal_edges.add((id_a, pin_a, id_b, pin_b))
            elif kind_b == "output" and kind_a == "input":
                directed_edges.add((id_b, pin_b, id_a, pin_a))
                signal_edges.add((id_b, pin_b, id_a, pin_a))
            else:
                directed_edges.add((id_a, pin_a, id_b, pin_b))
                directed_edges.add((id_b, pin_b, id_a, pin_a))
                signal_edges.add((id_a, pin_a, id_b, pin_b))
                signal_edges.add((id_b, pin_b, id_a, pin_a))
            continue

        # At least one end is a circuit box pin.
        if kind_a == "output" and kind_b == "input":
            src, dst = (id_a, pin_a), (id_b, pin_b)
        elif kind_b == "output" and kind_a == "input":
            src, dst = (id_b, pin_b), (id_a, pin_a)
        else:
            continue

        if src[0] in box_ids:
            box_pin_out[src].append(dst)
        else:
            nonbox_to_box.append((src[0], src[1], dst[0], dst[1]))

    # Add internal box wiring edges.
    for box in boxes:
        comp_map = box.component_by_cb_id()
        for bw in box.wires:
            if bw.from_target == "":
                src_ep = (box.box_id, bw.from_name)
                src_is_box = True
            else:
                comp = comp_map.get(bw.from_target)
                if comp is None or comp.item_id is None:
                    continue
                src_ep = (comp.item_id, bw.from_name)
                src_is_box = False

            if bw.to_target == "":
                dst_ep = (box.box_id, bw.to_name)
                dst_is_box = True
            else:
                comp = comp_map.get(bw.to_target)
                if comp is None or comp.item_id is None:
                    continue
                dst_ep = (comp.item_id, bw.to_name)
                dst_is_box = False

            if not src_is_box and not dst_is_box:
                directed_edges.add((src_ep[0], src_ep[1], dst_ep[0], dst_ep[1]))
                signal_edges.add((src_ep[0], src_ep[1], dst_ep[0], dst_ep[1]))
                undirected_edges.add(_canonical_pair(src_ep, dst_ep))
            elif src_is_box:
                box_pin_out[src_ep].append(dst_ep)
            else:
                nonbox_to_box.append((src_ep[0], src_ep[1], dst_ep[0], dst_ep[1]))

    # Expand every path that enters a circuit box pin until it reaches non-box targets.
    for src_id, src_pin, first_box_id, first_box_pin in nonbox_to_box:
        queue: collections.deque[tuple[int, str]] = collections.deque(
            [(first_box_id, first_box_pin)]
        )
        visited: set[tuple[int, str]] = {(first_box_id, first_box_pin)}
        while queue:
            cur = queue.popleft()
            for nxt in box_pin_out.get(cur, ()):
                if nxt[0] in box_ids:
                    if nxt not in visited:
                        visited.add(nxt)
                        queue.append(nxt)
                else:
                    directed_edges.add((src_id, src_pin, nxt[0], nxt[1]))
                    signal_edges.add((src_id, src_pin, nxt[0], nxt[1]))
                    undirected_edges.add(_canonical_pair((src_id, src_pin), nxt))

    return FlattenedGraph(
        directed_edges=frozenset(directed_edges),
        undirected_edges=tuple(sorted(undirected_edges)),
        signal_edges=tuple(sorted(signal_edges)),
        power_edges=tuple(sorted(power_edges)),
        boxes=tuple(boxes),
    )


def flatten_xml(xml_text: str) -> FlattenedGraph:
    """Parse submarine XML text and return its flattened connection graph.

    Args:
        xml_text: Decompressed submarine XML text.

    Returns:
        `FlattenedGraph` for the submarine.
    """
    root = ET.fromstring(xml_text.lstrip("\ufeff"))
    return flatten_graph(root)
