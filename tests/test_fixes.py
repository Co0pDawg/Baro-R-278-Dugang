"""Static checks of the fixes on the built sub: placement, wiring and attributes."""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET

from tools.fixes.edit import SubEdit
from tools.xmltext import ItemBlock, iter_item_blocks

BASE_MAX_ID = 2945


def _blocks(xml_text: str) -> list[ItemBlock]:
    return iter_item_blocks(xml_text)


def _overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and bx < ax + aw and ay - ah < by and by - bh < ay


def test_new_parts_sit_in_the_hidden_strip_without_overlap(unboxed_xml: str) -> None:
    """Each new part is hidden, in the same hull (or none) as the nearest hidden
    base part, and overlaps no item (before the circuit boxes pack them)."""
    blocks = _blocks(unboxed_xml)
    edit = SubEdit(unboxed_xml)
    new_parts = [
        b for b in blocks if b.item_id > BASE_MAX_ID and b.elem.find("Wire") is None
    ]
    assert len(new_parts) == 21
    others = [b for b in blocks if b.elem.find("Wire") is None]
    for part in new_parts:
        assert part.elem.get("HiddenInGame") == "True", part.identifier
        nearest = min(
            (
                b
                for b in others
                if b.item_id <= BASE_MAX_ID and b.elem.get("HiddenInGame") == "True"
            ),
            key=lambda b: math.dist(b.center, part.center),
        )
        assert edit.hull_index(part.rect) == edit.hull_index(nearest.rect), (
            part.identifier
        )
        clashes = [
            o.identifier
            for o in others
            if o.item_id != part.item_id and _overlap(part.rect, o.rect)
        ]
        assert clashes == [], (part.identifier, part.rect, clashes)


def test_new_wires_are_hidden_right_angle_paths(unboxed_xml: str) -> None:
    """New wires use a logic-wire colour, are hidden and run only along the axes
    (before the circuit boxes; `test_circuit_boxes` checks the wires after)."""
    for block in _blocks(unboxed_xml):
        wire = block.elem.find("Wire")
        if block.item_id <= BASE_MAX_ID or wire is None:
            continue
        assert block.elem.get("HiddenInGame") == "True"
        assert block.identifier in {"wire", "bluewire", "greenwire", "orangewire"}
        values = [float(v) for v in (wire.get("nodes") or "").split(";")]
        points = list(zip(values[::2], values[1::2], strict=True))
        assert len(points) >= 2
        for (x0, y0), (x1, y1) in zip(points, points[1:], strict=False):
            assert x0 == x1 or y0 == y1, (block.item_id, points)


def test_every_motion_detector_ignores_the_dead(built_xml: str) -> None:
    """F9: all 13 motion detectors have IgnoreDead=True."""
    sensors = [b for b in _blocks(built_xml) if b.identifier == "motiondetector"]
    assert len(sensors) == 13
    for sensor in sensors:
        comp = sensor.elem.find("MotionSensor")
        assert comp is not None and comp.get("IgnoreDead") == "True"


def test_unused_parts_were_unwired_and_are_gone(base_xml: str, built_xml: str) -> None:
    """F10: the two removed parts had no wire in the base and are absent now."""
    parts = {
        ("equalscomponent", "-568,136,15,13"),
        ("memorycomponent", "-912,152,16,16"),
    }
    for xml_text, present in ((base_xml, True), (built_xml, False)):
        found = [
            b for b in _blocks(xml_text) if (b.identifier, b.elem.get("rect")) in parts
        ]
        assert len(found) == (2 if present else 0)
        assert all(not list(b.elem.iter("link")) for b in found)


def test_weapons_charge_default_and_reset_text(built_xml: str) -> None:
    """F3 and F4 text: the charge check sends 40, the reset message is short."""
    root = ET.fromstring(built_xml)
    checks = {
        item.get("rect"): item.find("SignalCheckComponent")
        for item in root
        if item.get("identifier") == "signalcheckcomponent"
    }
    charge, reset_text = checks["-560,-136,16,16"], checks["-432,120,16,16"]
    assert charge is not None and charge.get("Output") == "40"
    assert reset_text is not None
    assert reset_text.get("Output") == "The airlock settings have been reset."
    assert re.search(r"Weapons charge rate", built_xml)
