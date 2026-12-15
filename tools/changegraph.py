"""Compare two Barotrauma submarine files and print their connection and attribute diff."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import build, circuitbox, subfile

BASE_SUB_PATH = build.BASE_SUB_PATH
BUILT_SUB_PATH = build.OUTPUT_SUB_PATH


@dataclass(frozen=True)
class AttrChange:
    """A changed attribute on a non-new item or on the root Submarine element."""

    subject: str
    attr: str
    old: str
    new: str


@dataclass(frozen=True)
class CircuitBoxSummary:
    """Summary of one circuit box in the submarine diff."""

    name: str
    position: str
    parts: tuple[str, ...]
    inputs: tuple[tuple[str, str], ...]
    outputs: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class ChangeGraph:
    """Structured diff between before and after submarine states."""

    root_attr_changes: tuple[AttrChange, ...]
    added_items: tuple[str, ...]
    removed_items: tuple[str, ...]
    item_attr_changes: tuple[AttrChange, ...]
    added_connections: tuple[tuple[str, str], ...]
    removed_connections: tuple[tuple[str, str], ...]
    added_links: tuple[tuple[str, str], ...] = ()
    removed_links: tuple[tuple[str, str], ...] = ()
    circuit_boxes: tuple[CircuitBoxSummary, ...] = ()


def _is_circuitbox(elem: ET.Element) -> bool:
    """Return True if an `<Item>` is a circuit box."""
    return (elem.get("identifier") or "").lower() == "circuitbox"


def _box_position(rect: str) -> str:
    """Return `"x,y"` position string from a box `rect` attribute."""
    if not rect:
        return ""
    parts = [int(float(v)) for v in rect.split(",")]
    return f"{parts[0]},{parts[1]}"


def _extract_state(
    xml_text: str,
) -> tuple[
    dict[str, str],
    dict[str, ET.Element],
    set[tuple[str, str]],
    set[tuple[str, str]],
    tuple[CircuitBoxSummary, ...],
]:
    """Extract root attrs, non-wire non-box items, flattened connections, links, and boxes."""
    root = ET.fromstring(xml_text.lstrip("\ufeff"))
    root_attrs = dict(root.attrib)
    all_by_id: dict[str, ET.Element] = {}
    items_by_id: dict[str, ET.Element] = {}

    for elem in root:
        eid = elem.get("ID")
        if eid is not None:
            all_by_id[eid] = elem
        if elem.tag != "Item":
            continue
        item_id = eid or ""
        if not circuitbox.is_wire_item(elem) and not _is_circuitbox(elem):
            items_by_id[item_id] = elem

    flat = circuitbox.flatten_graph(root)
    connections: set[tuple[str, str]] = set()
    for (id_a, pin_a), (id_b, pin_b) in flat.undirected_edges:
        elem_a = all_by_id.get(str(id_a))
        elem_b = all_by_id.get(str(id_b))
        if elem_a is None or elem_b is None:
            continue
        a = f"{circuitbox.item_key(elem_a)}.{pin_a}"
        b = f"{circuitbox.item_key(elem_b)}.{pin_b}"
        pair = (a, b) if a <= b else (b, a)
        connections.add(pair)

    linked_edges: set[tuple[str, str]] = set()
    for elem in items_by_id.values():
        raw_linked = elem.get("linked") or ""
        if not raw_linked:
            continue
        src_key = circuitbox.item_key(elem)
        for ref in raw_linked.split(","):
            if not ref:
                continue
            target = all_by_id.get(ref)
            dst_key = circuitbox.item_key(target) if target is not None else f"#{ref}"
            linked_edges.add((src_key, dst_key))

    box_summaries: list[CircuitBoxSummary] = []
    for box in flat.boxes:
        part_keys = tuple(
            sorted(
                circuitbox.item_key(all_by_id[str(cid)])
                for cid in box.contained_comp_ids
                if str(cid) in all_by_id
            )
        )
        in_map = dict(box.input_labels)
        out_map = dict(box.output_labels)
        in_pins = sorted({w.from_name for w in box.wires if w.from_target == ""})
        out_pins = sorted({w.to_name for w in box.wires if w.to_target == ""})
        inputs = tuple((p, in_map.get(p, "")) for p in in_pins)
        outputs = tuple((p, out_map.get(p, "")) for p in out_pins)
        box_summaries.append(
            CircuitBoxSummary(
                name=box.name,
                position=_box_position(box.rect),
                parts=part_keys,
                inputs=inputs,
                outputs=outputs,
            )
        )
    box_summaries.sort(key=lambda b: (b.name, b.position))

    return root_attrs, items_by_id, connections, linked_edges, tuple(box_summaries)


def _collect_item_attrs(elem: ET.Element) -> dict[str, str]:
    """Flatten `<Item>` and child component attributes into `{scope.attr: val}`."""
    attrs: dict[str, str] = {}
    for k, v in elem.attrib.items():
        if k == "ID":
            continue
        attrs[k] = v
    comp_counts: dict[str, int] = {}
    for child in elem:
        if child.tag in ("ConnectionPanel", "Holdable"):
            continue
        idx = comp_counts.get(child.tag, 0)
        comp_counts[child.tag] = idx + 1
        prefix = child.tag if idx == 0 else f"{child.tag}[{idx}]"
        for k, v in child.attrib.items():
            attrs[f"{prefix}.{k}"] = v
    return attrs


def compute_changegraph(before_xml: str, after_xml: str) -> ChangeGraph:
    """Compute connections added/removed and attribute changes on non-new items.

    Args:
        before_xml: Baseline submarine XML text.
        after_xml: Modified submarine XML text.

    Returns:
        `ChangeGraph` describing every structural and attribute delta.
    """
    before_root, before_items, before_conns, before_links, before_boxes = (
        _extract_state(before_xml)
    )
    after_root, after_items, after_conns, after_links, after_boxes = _extract_state(
        after_xml
    )

    root_changes: list[AttrChange] = []
    for k in sorted(set(before_root) | set(after_root)):
        old = before_root.get(k, "")
        new = after_root.get(k, "")
        if old != new:
            root_changes.append(
                AttrChange(subject="Submarine", attr=k, old=old, new=new)
            )

    before_ids = set(before_items)
    after_ids = set(after_items)

    added_items = sorted(
        circuitbox.item_key(after_items[i]) for i in (after_ids - before_ids)
    )
    removed_items = sorted(
        circuitbox.item_key(before_items[i]) for i in (before_ids - after_ids)
    )

    item_changes: list[AttrChange] = []
    for item_id in sorted(
        before_ids & after_ids, key=lambda x: circuitbox.item_key(before_items[x])
    ):
        b_elem = before_items[item_id]
        a_elem = after_items[item_id]
        b_attrs = _collect_item_attrs(b_elem)
        a_attrs = _collect_item_attrs(a_elem)
        subj = circuitbox.item_key(b_elem)
        for k in sorted(set(b_attrs) | set(a_attrs)):
            old = b_attrs.get(k, "")
            new = a_attrs.get(k, "")
            if old != new:
                item_changes.append(AttrChange(subject=subj, attr=k, old=old, new=new))

    item_changes.sort(key=lambda c: (c.subject, c.attr))
    added_conns = tuple(sorted(after_conns - before_conns))
    removed_conns = tuple(sorted(before_conns - after_conns))
    added_links = tuple(sorted(after_links - before_links))
    removed_links = tuple(sorted(before_links - after_links))

    added_boxes = tuple(b for b in after_boxes if b not in set(before_boxes))

    return ChangeGraph(
        root_attr_changes=tuple(root_changes),
        added_items=tuple(added_items),
        removed_items=tuple(removed_items),
        item_attr_changes=tuple(item_changes),
        added_connections=added_conns,
        removed_connections=removed_conns,
        added_links=added_links,
        removed_links=removed_links,
        circuit_boxes=added_boxes,
    )


def format_changegraph(cg: ChangeGraph) -> str:
    """Render a `ChangeGraph` as deterministic human-readable text.

    Args:
        cg: Computed `ChangeGraph`.

    Returns:
        Formatted multi-line string.
    """
    lines: list[str] = []
    lines.append("== Submarine attributes changed ==")
    for ch in cg.root_attr_changes:
        lines.append(f"  ~ {ch.subject}.{ch.attr}: {ch.old!r} -> {ch.new!r}")
    lines.append("== Items added ==")
    for item in cg.added_items:
        lines.append(f"  + {item}")
    lines.append("== Items removed ==")
    for item in cg.removed_items:
        lines.append(f"  - {item}")
    lines.append("== Non-new item attributes changed ==")
    for ch in cg.item_attr_changes:
        lines.append(f"  ~ {ch.subject} {ch.attr}: {ch.old!r} -> {ch.new!r}")
    lines.append("== Connections removed ==")
    for a, b in cg.removed_connections:
        lines.append(f"  - {a} <-> {b}")
    lines.append("== Connections added ==")
    for a, b in cg.added_connections:
        lines.append(f"  + {a} <-> {b}")
    lines.append("== Linked entities removed ==")
    for src, dst in cg.removed_links:
        lines.append(f"  - {src} -> {dst}")
    lines.append("== Linked entities added ==")
    for src, dst in cg.added_links:
        lines.append(f"  + {src} -> {dst}")
    lines.append("== Circuit boxes ==")
    for box in cg.circuit_boxes:
        lines.append(f"  * {box.name} @{box.position} ({len(box.parts)} parts)")
        lines.append(f"    parts: {', '.join(box.parts)}")
        in_desc = ", ".join(f"{p}={lbl!r}" if lbl else p for p, lbl in box.inputs)
        out_desc = ", ".join(f"{p}={lbl!r}" if lbl else p for p, lbl in box.outputs)
        lines.append(f"    inputs ({len(box.inputs)}): {in_desc}")
        lines.append(f"    outputs ({len(box.outputs)}): {out_desc}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for `tools/changegraph.py [<before> <after>]`.

    With no arguments, compares the tracked `base/` unmodified sub against the built sub.

    Args:
        argv: Optional CLI argument list.

    Returns:
        0 on success, 1 on usage or read error.
    """
    args = sys.argv[1:] if argv is None else argv
    try:
        if len(args) == 0:
            before_xml = subfile.read_sub_or_xml(BASE_SUB_PATH)
            after_xml = subfile.read_sub_or_xml(BUILT_SUB_PATH)
        elif len(args) == 2:
            before_xml = subfile.read_sub_or_xml(args[0])
            after_xml = subfile.read_sub_or_xml(args[1])
        else:
            print(
                "FAIL usage: python -I tools/changegraph.py [<before> <after>]",
                file=sys.stderr,
            )
            return 1
    except subfile.SubfileError as err:
        print(f"FAIL {err}", file=sys.stderr)
        return 1

    cg = compute_changegraph(before_xml, after_xml)
    print(format_changegraph(cg))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
