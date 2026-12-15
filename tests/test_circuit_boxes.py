"""The circuit boxes on the real build: same behaviour as the build without
them, placed in reach, labelled, and mutants that must fail."""

from __future__ import annotations

import collections
import dataclasses
from pathlib import Path
import re
from unittest import mock
import xml.etree.ElementTree as ET

import pytest

from tools import check, circuitbox, sim
from tools.circuitbox import POWER_PINS
from tools.fixes import circuit_boxes
from tools.xmltext import XmlEditError, find_one, iter_item_blocks

Edge = tuple[int, str, int, str]

# Source pins whose targets the game reaches in another order once boxed: a
# part pin sends on its own wires before its wires to the box output node, and
# one box pin stands for several wires. In each case the reordered targets
# latch the value for their next update (OR, NOT, equals, signal check, delay,
# pump) or are relays whose pass-through reaches none of the other targets, so
# the order within the frame changes nothing.
REORDERED_SOURCES = {
    (1805, "signal_out"),  # signalcheck -> or1807 / equals2544
    (2101, "signal_out"),  # not -> pump2030.set_active / relay1998 -> 2025
    (2660, "signal_out"),  # or -> not1997 / relay1998.set_state / equals1992
    (2743, "signal_out"),  # signalcheck -> sigchk2746 / delay2909 / relay2749
}


def _root(xml_text: str) -> ET.Element:
    return ET.fromstring(xml_text.lstrip("﻿"))


def path_counts(xml_text: str) -> collections.Counter[Edge]:
    """Count the wire paths from each source pin to each part pin it reaches.

    The flattened graph is a set; this counts how often a signal arrives, so a
    second wire into a box pin (every signal delivered twice) shows up.
    """
    root = _root(xml_text)
    flat = circuitbox.flatten_graph(root)
    box_ids = {box.box_id for box in flat.boxes}
    ends: dict[str, list[tuple[int, str, str]]] = collections.defaultdict(list)
    for elem in root:
        panel = elem.find("ConnectionPanel") if elem.tag == "Item" else None
        if panel is None:
            continue
        for pin in panel:
            if pin.tag in ("input", "output"):
                for link in pin.findall("link"):
                    ends[link.get("w") or ""].append(
                        (int(elem.get("ID") or "0"), pin.get("name") or "", pin.tag)
                    )
    hops: dict[tuple[int, str], list[tuple[int, str]]] = collections.defaultdict(list)
    for pair in ends.values():
        if len(pair) != 2 or {pair[0][1], pair[1][1]} & POWER_PINS:
            continue
        (a, pa, ka), (b, pb, kb) = pair
        if (ka, kb) == ("output", "input"):
            hops[(a, pa)].append((b, pb))
        elif (kb, ka) == ("output", "input"):
            hops[(b, pb)].append((a, pa))
    for box in flat.boxes:
        comps = box.component_by_cb_id()

        def _end(target: str, name: str, box_id: int = box.box_id) -> tuple[int, str]:
            if target == "":
                return (box_id, name)
            item_id = comps[target].item_id
            assert item_id is not None
            return (item_id, name)

        for bw in box.wires:
            if bw.backing_raw == "":  # a backed wire counts through its links
                src = _end(bw.from_target, bw.from_name)
                hops[src].append(_end(bw.to_target, bw.to_name))
    counts: collections.Counter[Edge] = collections.Counter()
    for start in [k for k in hops if k[0] not in box_ids]:
        stack = [(start, 0)]
        while stack:
            cur, depth = stack.pop()
            assert depth < len(box_ids) * 2 + 2, f"box loop from {start}"
            for nxt in hops.get(cur, ()):
                if nxt[0] in box_ids:
                    stack.append((nxt, depth + 1))
                else:
                    counts[(start[0], start[1], nxt[0], nxt[1])] += 1
    return counts


def assert_same_behaviour(xml_text: str, unboxed_xml: str) -> None:
    """The boxed sub has the unboxed sub's flattened graph and path counts."""
    flat = circuitbox.flatten_graph(_root(xml_text))
    want = circuitbox.flatten_graph(_root(unboxed_xml))
    assert flat.directed_edges == want.directed_edges, "flattened graph drifted"
    assert flat.signal_edges == want.signal_edges, "flattened graph drifted"
    assert flat.power_edges == want.power_edges, "power graph drifted"
    assert path_counts(xml_text) == path_counts(unboxed_xml), "path counts drifted"


def test_boxed_build_behaves_as_the_unboxed_build(
    built_xml: str, unboxed_xml: str
) -> None:
    """Flattened through the boxes, every signal and power edge is unchanged,
    and each arrives as often as before."""
    assert_same_behaviour(built_xml, unboxed_xml)
    assert len(circuitbox.flatten_graph(_root(built_xml)).boxes) == 19


def test_netlist_matches_the_unboxed_build(built_xml: str, unboxed_xml: str) -> None:
    """The simulator sees the same parts and connections; only the four source
    pins in `REORDERED_SOURCES` reach their targets in another order."""
    boxed = sim.extract_netlist(built_xml)
    unboxed = sim.extract_netlist(unboxed_xml)
    assert boxed.specs == unboxed.specs
    assert boxed.hulls == unboxed.hulls
    assert boxed.connections.keys() == unboxed.connections.keys()
    reordered = {
        key
        for key, targets in boxed.connections.items()
        if targets != unboxed.connections[key]
    }
    assert reordered == REORDERED_SOURCES
    for key in reordered:
        assert sorted(boxed.connections[key]) == sorted(unboxed.connections[key])


_SYNTH_BOX = """<Submarine>
<Item identifier="orcomponent" ID="1"><ConnectionPanel><output name="signal_out">
<link w="10" i="0" /><link w="11" i="0" /></output></ConnectionPanel></Item>
<Item identifier="notcomponent" ID="2"><ConnectionPanel><input name="signal_in">
<link w="10" i="1" /></input></ConnectionPanel></Item>
<Item identifier="notcomponent" ID="3"><ConnectionPanel><input name="signal_in">
<link w="11" i="1" /></input></ConnectionPanel></Item>
<Item identifier="notcomponent" ID="5"><ConnectionPanel><input name="signal_in">
<link w="20" /></input></ConnectionPanel></Item>
<Item identifier="circuitbox" ID="100"><ConnectionPanel><output name="signal_out1">
<link w="20" /></output></ConnectionPanel>
<ItemContainer contained="1,2,3" /><ItemContainer contained="10;11" />
<CircuitBox><Component id="0" backingitemid="0,0" />
<Component id="1" backingitemid="1,0" /><Component id="2" backingitemid="2,0" />
<Wire id="0" backingitemid="" prefab="wire"><From name="signal_out" target="0" />
<To name="signal_out1" target="" /></Wire>
<Wire id="1" backingitemid="0,0" prefab="wire"><From name="signal_out" target="0" />
<To name="signal_in" target="1" /></Wire>
<Wire id="2" backingitemid="0,1" prefab="wire"><From name="signal_out" target="0" />
<To name="signal_in" target="2" /></Wire>
</CircuitBox></Item>
</Submarine>"""


def test_signal_order_sends_on_own_wires_before_the_box_output() -> None:
    """A boxed part sends on its backing wires (in link order) before its wire
    to the box output node, even when that wire is saved first in the box."""
    root = _root(_SYNTH_BOX)
    order = sim._signal_order(root, circuitbox.parse_circuit_boxes(root))
    ranked = sorted((rank, dst) for (src, _, dst, _), rank in order.items() if src == 1)
    assert ranked == [((0,), 2), ((1,), 3), ((2, 0), 5)]


def test_signal_order_without_boxes_is_the_link_index(unboxed_xml: str) -> None:
    """With no box, a wire ranks by its index among its source pin's links."""
    order = sim._signal_order(_root(unboxed_xml))
    assert order
    assert {len(rank) for rank in order.values()} == {1}
    relay = find_one(
        iter_item_blocks(unboxed_xml), identifier="relaycomponent", xy=(-448, 136)
    )
    out1 = [
        (v, k[2]) for k, v in order.items() if k[:2] == (relay.item_id, "signal_out1")
    ]
    assert [rank for rank, _ in sorted(out1)] == [(n,) for n in range(len(out1))]


def _box_blocks(xml_text: str) -> dict[str, tuple[ET.Element, int]]:
    """Map each box's label header to its element and ID."""
    found: dict[str, tuple[ET.Element, int]] = {}
    for block in iter_item_blocks(xml_text):
        if block.identifier == "circuitbox":
            label = block.elem.find("CircuitBox/Label")
            assert label is not None
            found[label.get("header") or ""] = (block.elem, block.item_id)
    return found


def test_boxes_are_placed_unlocked_and_labelled(built_xml: str) -> None:
    """Each box sits at its spec rect, in reach and clear of items, attached,
    unlocked, visible, named, with every used pin labelled and every part
    loaded before any wire."""
    boxes = _box_blocks(built_xml)
    assert set(boxes) == {spec.name for spec in circuit_boxes.BOX_SPECS}
    blocks = iter_item_blocks(built_xml)
    hull_list = circuit_boxes.hulls(built_xml)
    solids = circuit_boxes.solid_structures(built_xml)
    waypoints = circuit_boxes.path_waypoints(built_xml)
    flat = {b.box_id: b for b in circuitbox.flatten_graph(_root(built_xml)).boxes}
    for spec in circuit_boxes.BOX_SPECS:
        elem, box_id = boxes[spec.name]
        assert elem.get("rect") == ",".join(map(str, spec.rect))
        assert elem.get("HiddenInGame") == "False"
        holdable, panel = elem.find("Holdable"), elem.find("ConnectionPanel")
        cb = elem.find("CircuitBox")
        assert holdable is not None and holdable.get("Attached") == "True"
        assert panel is not None and panel.get("Locked") == "False"
        assert cb is not None and cb.get("Locked") == "False"
        label = cb.find("Label")
        assert label is not None and label.get("body") == spec.summary
        assert spec.summary and "\n" not in spec.summary
        obstacles = circuit_boxes.placement_obstacles(blocks, {box_id})
        circuit_boxes.check_placement(spec, hull_list, obstacles, solids, waypoints)

        parsed = flat[box_id]
        used = {bw.from_name for bw in parsed.wires if bw.from_target == ""} | {
            bw.to_name for bw in parsed.wires if bw.to_target == ""
        }
        for pin in panel:
            links = pin.findall("link")
            assert len(links) <= circuit_boxes.MAX_OUTSIDE_WIRES_PER_PIN
            if links:
                assert pin.get("name") in used, (spec.name, pin.get("name"))
        labels = dict(parsed.input_labels) | dict(parsed.output_labels)
        assert used == set(labels), spec.name
        assert all(0 < len(v) <= 32 for v in labels.values()), labels
        assert sum(p.startswith("signal_in") for p in used) <= 8
        assert sum(p.startswith("signal_out") for p in used) <= 8
        tags = [t for t in parsed.child_tags if t in ("Component", "Wire")]
        assert tags == sorted(tags), f"{spec.name}: a <Wire> precedes a <Component>"


def test_boxed_parts_keep_their_ids_and_settings(
    built_xml: str, unboxed_xml: str
) -> None:
    """Every boxed part keeps its ID and every saved setting; it carries no
    power wire and no wire that leaves its box."""
    before = {int(e.get("ID") or "0"): e for e in _root(unboxed_xml) if e.tag == "Item"}
    after = {int(e.get("ID") or "0"): e for e in _root(built_xml) if e.tag == "Item"}
    boxes = circuitbox.flatten_graph(_root(built_xml)).boxes
    assert sum(len(b.contained_comp_ids) for b in boxes) == 332
    for box in boxes:
        assert {c.item_id for c in box.components} == set(box.contained_comp_ids)
        for part_id in box.contained_comp_ids:
            old, new = before[part_id], after[part_id]
            assert new.attrib == old.attrib
            skip = ("Holdable", "ConnectionPanel")
            assert [(c.tag, c.attrib) for c in new if c.tag not in skip] == [
                (c.tag, c.attrib) for c in old if c.tag not in skip
            ]
            for pin in old.iter():
                if pin.get("name") in POWER_PINS:
                    assert pin.find("link") is None, (part_id, pin.get("name"))
            for link in new.iter("link"):
                assert int(link.get("w") or "0") in box.contained_wire_ids


def test_wires_touching_a_box_are_hidden_right_angle_paths(
    built_xml: str, unboxed_xml: str
) -> None:
    """A wire to a box pin is hidden and runs along the axes; a wire inside a
    box has no nodes; every other wire is exactly as before."""
    root = _root(built_xml)
    flat = circuitbox.flatten_graph(root)
    box_ids = {b.box_id for b in flat.boxes}
    inside = set().union(*(b.contained_wire_ids for b in flat.boxes))
    to_box = {
        int(link.get("w") or "0")
        for elem in root
        if int(elem.get("ID") or "0") in box_ids
        for link in elem.iter("link")
    }
    before = {b.item_id: b.text for b in iter_item_blocks(unboxed_xml)}
    moved = 0
    for block in iter_item_blocks(built_xml):
        wire = block.elem.find("Wire")
        if wire is None or not circuitbox.is_wire_item(block.elem):
            continue
        if block.item_id in inside:
            assert wire.get("nodes") is None, block.item_id
        elif block.item_id in to_box:
            moved += 1
            assert block.elem.get("HiddenInGame") == "True", block.item_id
            values = [float(v) for v in (wire.get("nodes") or "").split(";")]
            points = list(zip(values[::2], values[1::2], strict=True))
            assert len(points) >= 2
            for (x0, y0), (x1, y1) in zip(points, points[1:], strict=False):
                assert x0 == x1 or y0 == y1, (block.item_id, points)
        else:
            assert block.text == before[block.item_id], block.item_id
    assert moved > 0


def test_loose_parts_stay_loose(built_xml: str) -> None:
    """The OR on the power-relay toggles, the 16 wifi parts beside the devices they
    serve and every power relay stay out of the boxes."""
    blocks = iter_item_blocks(built_xml)
    boxed = set().union(
        *(
            b.contained_comp_ids
            for b in circuitbox.flatten_graph(_root(built_xml)).boxes
        )
    )
    loose_or = find_one(blocks, identifier="orcomponent", xy=(-816, -120))
    assert loose_or.item_id not in boxed
    wifi = [b.item_id in boxed for b in blocks if b.identifier == "wificomponent"]
    assert (wifi.count(False), wifi.count(True)) == (16, 24)
    for block in blocks:
        if block.item_id in boxed:
            assert block.identifier != "relaycomponent" or not any(
                pin.get("name") in POWER_PINS and pin.find("link") is not None
                for pin in block.elem.iter()
            )


# --- Mutants: each must fail `assert_same_behaviour` or the fix's guards ---


def _edit_box(xml_text: str, name: str, edit: re.Pattern[str], new: str) -> str:
    for block in iter_item_blocks(xml_text):
        if block.identifier == "circuitbox" and f'header="{name}"' in block.text:
            changed = edit.sub(new, block.text, count=1)
            assert changed != block.text
            return xml_text[: block.start] + changed + xml_text[block.end :]
    raise AssertionError(name)


def test_mutant_drop_one_box_wire(built_xml: str, unboxed_xml: str) -> None:
    """Dropping one pin wire inside a box drifts the flattened graph."""
    drop = re.compile(r'\r\n      <Wire id="\d+" backingitemid="" .*?</Wire>', re.S)
    mutant = _edit_box(built_xml, "Reactor control", drop, "")
    with pytest.raises(AssertionError, match="flattened graph drifted"):
        assert_same_behaviour(mutant, unboxed_xml)


def test_mutant_swap_two_box_pins(built_xml: str, unboxed_xml: str) -> None:
    """Swapping two input pins inside a box crosses two signals."""
    mutant = built_xml
    for old, new in (
        ("signal_in1", "@@"),
        ("signal_in2", "signal_in1"),
        ("@@", "signal_in2"),
    ):
        pattern = re.compile(rf'<From name="{old}" target="" />')
        for block in iter_item_blocks(mutant):
            if (
                block.identifier == "circuitbox"
                and 'header="Reactor control"' in block.text
            ):
                changed = pattern.sub(f'<From name="{new}" target="" />', block.text)
                mutant = mutant[: block.start] + changed + mutant[block.end :]
                break
    assert mutant != built_xml
    with pytest.raises(AssertionError, match="flattened graph drifted"):
        assert_same_behaviour(mutant, unboxed_xml)


def test_mutant_second_wire_into_a_box_pin(built_xml: str, unboxed_xml: str) -> None:
    """A duplicate wire into a box pin keeps the graph but doubles a delivery."""
    boxes = _box_blocks(built_xml)
    elem, _ = boxes["Reactor control"]
    pin = next(p for p in elem.iter("input") if p.get("name") == "signal_in1")
    link = pin.find("link")
    assert link is not None
    wid = link.get("w") or ""
    wire = next(b for b in iter_item_blocks(built_xml) if b.item_id == int(wid))
    mutant = re.sub(
        rf'(\r\n *)<link w="{wid}"( i="\d")? />',
        lambda m: f'{m.group(0)}{m.group(1)}<link w="65000" />',
        built_xml,
    )
    copy = wire.text.replace(f'ID="{wid}"', 'ID="65000"', 1)
    mutant = mutant.replace("</Submarine>", copy + "\r\n</Submarine>", 1)
    flat = circuitbox.flatten_graph(_root(mutant))
    assert flat.signal_edges == circuitbox.flatten_graph(_root(built_xml)).signal_edges
    with pytest.raises(AssertionError, match="path counts drifted"):
        assert_same_behaviour(mutant, unboxed_xml)


@pytest.mark.usefixtures("game_dir")
def test_fix_refuses_a_second_run(built_xml: str) -> None:
    """The fix raises on a sub that already has circuit boxes."""
    with pytest.raises(XmlEditError, match="already applied"):
        circuit_boxes.apply(built_xml)


def _spec(index: int, **changes: object) -> tuple[circuit_boxes.BoxSpec, ...]:
    specs = list(circuit_boxes.BOX_SPECS)
    specs[index] = dataclasses.replace(specs[index], **changes)  # type: ignore[arg-type]
    return tuple(specs)


@pytest.mark.parametrize(
    ("index", "change", "message"),
    [
        (0, "drop_input", "wire from unlisted"),
        (0, "drop_output", "wire to the outside from unlisted"),
        (0, "share_input", "reaches other part pins"),
        (0, "nine_inputs", "needs 9 inputs"),
    ],
)
def test_pin_guards(unboxed_xml: str, index: int, change: str, message: str) -> None:
    """The fix refuses a spec that leaves a wire out, shares a pin between
    sources that reach different parts, or needs a ninth pin."""
    spec = circuit_boxes.BOX_SPECS[index]
    if change == "drop_input":
        specs = _spec(index, inputs=spec.inputs[1:])
    elif change == "drop_output":
        specs = _spec(index, outputs=spec.outputs[1:])
    elif change == "share_input":
        (label, first), (_, second) = spec.inputs[0], spec.inputs[1]
        specs = _spec(index, inputs=((label, first + second), *spec.inputs[2:]))
    else:
        specs = _spec(
            index, inputs=spec.inputs + spec.inputs[:1] * (9 - len(spec.inputs))
        )
    with mock.patch.object(circuit_boxes, "BOX_SPECS", specs):
        with pytest.raises(XmlEditError, match=message):
            circuit_boxes.apply(unboxed_xml)


@pytest.mark.parametrize("name", ["SHAREABLE_TARGETS", "SHAREABLE_TARGET_PINS"])
def test_shared_input_pin_needs_or_inputs(unboxed_xml: str, name: str) -> None:
    """Two detectors may share a box pin only because it feeds OR signal inputs."""
    with mock.patch.object(circuit_boxes, name, frozenset()):
        with pytest.raises(XmlEditError, match="may not be shared"):
            circuit_boxes.apply(unboxed_xml)


def test_boxes_are_drawn_in_front_of_the_decorations_over_them(built_xml: str) -> None:
    """Three boxes sit behind wall decorations at the default depth of 0.84."""
    depths = {
        item.get("rect"): item.get("SpriteDepth")
        for item in _root(built_xml)
        if item.get("identifier") == "circuitbox"
    }
    raised = {rect: depth for rect, depth in depths.items() if depth != "0.84"}
    assert raised == {
        "287,-312,32,32": "0.82",
        "-36,205,32,32": "0.65",
        "-1392,-176,32,32": "0.79",
    }


@pytest.mark.usefixtures("game_dir")
@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("ballast", "is not a crew hull"),
        ("airlock", "is not a crew hull"),
        ("size", "is not 32x32"),
        ("outside", "is not inside its hull"),
        ("next_box", "clearance against circuitbox 'Reactor control'"),
    ],
)
def test_placement_guards(unboxed_xml: str, change: str, message: str) -> None:
    """A box in a ballast tank or the airlock, of the wrong size, outside its
    hull or against another box is refused."""
    hull_list = circuit_boxes.hulls(unboxed_xml)
    spec = circuit_boxes.BOX_SPECS[1]
    if change in ("ballast", "airlock"):
        room = "roomname.frontballast" if change == "ballast" else "roomname.airlock"
        hull = next(h for h, r in hull_list if r == room)
        spec = dataclasses.replace(
            spec, hull=hull, rect=(hull[0] + 8, hull[1] - 8, 32, 32)
        )
    elif change == "size":
        spec = dataclasses.replace(spec, rect=(*spec.rect[:2], 32, 30))
    elif change == "outside":
        spec = dataclasses.replace(spec, rect=(spec.hull[0] - 40, *spec.rect[1:]))
    else:
        first = circuit_boxes.BOX_SPECS[0].rect
        spec = dataclasses.replace(spec, rect=(first[0] + 34, *first[1:]))
    others = [("circuitbox 'Reactor control'", circuit_boxes.BOX_SPECS[0].rect)]
    blocks = iter_item_blocks(unboxed_xml)
    with pytest.raises(XmlEditError, match=message):
        circuit_boxes.check_placement(
            spec,
            hull_list,
            [*others, *circuit_boxes.placement_obstacles(blocks, set())],
            circuit_boxes.solid_structures(unboxed_xml),
            circuit_boxes.path_waypoints(unboxed_xml),
        )


@pytest.mark.usefixtures("game_dir")
def test_check_rejects_a_locked_box(
    built_xml: str, prefabs: dict[str, dict[str, object]]
) -> None:
    """A box whose circuit is locked fails the checker."""
    locked = re.compile(r'(<CircuitBox\b[^>]*?) Locked="False"')
    mutant = _edit_box(built_xml, "Terminal", locked, r'\1 Locked="True"')
    failures, _ = check.check_xml(mutant, prefabs=prefabs)
    assert any("<CircuitBox> is locked" in f for f in failures), failures


def test_human_ragdoll_values_match_game(game_dir: Path) -> None:
    """The stand-point constants come from the installed human ragdoll."""
    path = (
        game_dir
        / "Content"
        / "Characters"
        / "Human"
        / "Ragdolls"
        / "HumanDefaultRagdoll.xml"
    )
    root = ET.fromstring(path.read_bytes().decode("utf-8-sig"))
    collider = root.find("collider")
    assert collider is not None
    actual = {
        "LimbScale": float(root.get("LimbScale") or "0"),
        "JointScale": float(root.get("JointScale") or "0"),
        "ColliderHeightFromFloor": float(root.get("ColliderHeightFromFloor") or "0"),
        "Radius": float(collider.get("Radius") or "0"),
        "Height": float(collider.get("Height") or "0"),
    }
    assert actual == circuit_boxes.HUMAN_RAGDOLL
    assert circuit_boxes.STAND_CENTRE_ABOVE_FLOOR == 112.5
    assert circuit_boxes.BODY_HEIGHT == 155
