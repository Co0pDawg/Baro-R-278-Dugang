"""`check.py` rules: the embedded drone, mod items, valve links and each rule family."""

from __future__ import annotations

import contextlib
import io
from pathlib import Path
import re
from unittest import mock

import pytest

from tools import build, check
from tools.xmltext import iter_item_blocks

_DRONE_ITEM_RE = re.compile(
    r'(<LinkedSubmarine\b.*?\n    <Item [^>]*?\bID=")(\d+)(")', re.S
)


def test_check_runs_on_embedded_drone(
    built_xml: str, prefabs: dict[str, dict[str, object]]
) -> None:
    """A defect inside the drone fails with a `LinkedSubmarine` prefix."""
    match = _DRONE_ITEM_RE.search(built_xml)
    assert match is not None
    mutant = built_xml[: match.start(2)] + "2" + built_xml[match.end(2) :]
    failures, _ = check.check_xml(mutant, prefabs=prefabs)
    prefix = "LinkedSubmarine 'Sentry Drone type 3-1': "
    assert prefix + "duplicate ID 2" in failures
    assert all(f.startswith(prefix) for f in failures)


def test_drone_ids_are_a_separate_id_space(
    built_xml: str, prefabs: dict[str, dict[str, object]]
) -> None:
    """The drone reuses IDs 1..179 of the main sub without a duplicate-ID failure."""
    failures, stats = check.check_xml(built_xml, prefabs=prefabs)
    assert failures == []
    assert stats["linked_entities"] == 179


def _mod_sub(required: str) -> str:
    return (
        f'<Submarine name="Test" requiredcontentpackages="{required}">'
        '<Item identifier="redwire" ID="1" rect="0,0,16,16"><Wire /></Item>'
        '<Item identifier="EXOdivingsuitlocker" ID="2" rect="16,0,16,16">'
        '<ConnectionPanel><input name="power_in"><link w="1" /></input></ConnectionPanel>'
        "</Item>"
        '<Item identifier="relaycomponent" ID="3" rect="32,0,16,16">'
        '<ConnectionPanel><output name="power_out"><link w="1" /></output></ConnectionPanel>'
        "</Item>"
        "</Submarine>"
    )


def test_mod_item_accepted_only_with_its_package(
    prefabs: dict[str, dict[str, object]],
) -> None:
    """The exosuit locker passes only when its package is required (trimmed, any case)."""
    for required in (
        "Vanilla, Exosuit Platform - H&amp;H Updated",
        "Vanilla,exosuit platform - h&amp;h updated ",
    ):
        failures, stats = check.check_xml(_mod_sub(required), prefabs=prefabs)
        assert failures == [], required
        assert stats["mod_items"] == 1
    for required in ("", "Vanilla", "Vanilla, Exosuit Platform"):
        failures, _ = check.check_xml(_mod_sub(required), prefabs=prefabs)
        assert failures == [
            "mod item #2 EXOdivingsuitlocker needs content package "
            "'Exosuit Platform - H&H Updated' in requiredcontentpackages"
        ], required


def test_unknown_wired_item_still_fails(prefabs: dict[str, dict[str, object]]) -> None:
    """A wired item with an unknown identifier that no mod names still fails."""
    xml = _mod_sub("Vanilla, Exosuit Platform - H&amp;H Updated").replace(
        "EXOdivingsuitlocker", "nonexistent_device"
    )
    failures, _ = check.check_xml(xml, prefabs=prefabs)
    assert failures == ["unknown prefab for wired item #2 nonexistent_device"]


def test_valve_pump_link_rules(prefabs: dict[str, dict[str, object]]) -> None:
    """A valve must link a pump, and the valve<->pump link must exist on both ends."""
    valid = (
        '<Submarine name="Test">'
        '<Item identifier="pump" ID="1" rect="0,0,200,96" linked="2"><Pump /></Item>'
        '<Item identifier="valve" ID="2" rect="0,100,64,32" linked="1" />'
        "</Submarine>"
    )
    assert check.check_xml(valid, prefabs=prefabs)[0] == []

    no_pump = valid.replace('rect="0,100,64,32" linked="1"', 'rect="0,100,64,32"')
    failures, _ = check.check_xml(no_pump, prefabs=prefabs)
    assert any("does not link to any pump" in f for f in failures)
    assert any("pump #1 links to valve #2" in f for f in failures)

    no_pump_back = valid.replace('rect="0,0,200,96" linked="2"', 'rect="0,0,200,96"')
    failures, _ = check.check_xml(no_pump_back, prefabs=prefabs)
    assert any("pump #1 does not link back" in f for f in failures)


def _edit_item(xml_text: str, item_id: int | None, old: str, new: str) -> str:
    """Replace `old`, which must occur once in top-level item `item_id`, with `new`.

    With `item_id` None, replace the first `old` in the whole document.
    """
    if item_id is None:
        assert old in xml_text
        return xml_text.replace(old, new, 1)
    block = next(b for b in iter_item_blocks(xml_text) if b.item_id == item_id)
    assert block.text.count(old) == 1, (item_id, old)
    return (
        xml_text[: block.start] + block.text.replace(old, new) + xml_text[block.end :]
    )


_DRONE_END = "\r\n  </LinkedSubmarine>"


def test_linked_sub_unknown_and_mod_items_are_counted(
    built_xml: str, prefabs: dict[str, dict[str, object]]
) -> None:
    """An unwired unknown item and a mod item inside the drone reach the stats."""
    assert built_xml.count(_DRONE_END) == 1
    assert built_xml.count('requiredcontentpackages=""') == 1  # the drone's header
    mutant = built_xml.replace(
        _DRONE_END,
        '\r\n    <Item identifier="nosuch_device" ID="500" rect="0,0,16,16" />'
        '\r\n    <Item identifier="EXOdivingsuitlocker" ID="501" rect="20,0,16,16" />'
        + _DRONE_END,
    ).replace(
        'requiredcontentpackages=""',
        'requiredcontentpackages="Exosuit Platform - H&amp;H Updated"',
    )
    failures, stats = check.check_xml(mutant, prefabs=prefabs)
    assert failures == []
    assert stats["unknown_prefab_items"] == 0
    assert stats["mod_items"] == 1
    assert stats["linked_unknown_prefab_items"] == 1
    assert stats["linked_mod_items"] == 1


_LOCKER_PIN = '<input name="power_in">\r\n        <link w="1423" i="1" />'


@pytest.mark.parametrize(
    ("new", "message"),
    [
        (
            _LOCKER_PIN.replace("power_in", "signal_in") + "\r\n      </input>",
            "pin 'signal_in' not in prefab for #1421 EXOdivingsuitlocker (1 wires)",
        ),
        (
            _LOCKER_PIN.replace("input", "output") + "\r\n      </output>",
            "pin kind mismatch on #1421 EXOdivingsuitlocker.power_in: "
            "expected input, got output",
        ),
        (
            _LOCKER_PIN
            + "".join(f'\r\n        <link w="{w}" i="0" />' for w in range(1, 6))
            + "\r\n      </input>",
            "pin #1421 EXOdivingsuitlocker.power_in has 6 wires > maxwires 5",
        ),
    ],
)
def test_mod_item_wired_on_a_bad_pin_fails(
    built_xml: str, prefabs: dict[str, dict[str, object]], new: str, message: str
) -> None:
    """The exosuit locker's pins get the name, kind and wire-limit checks."""
    mutant = _edit_item(built_xml, 1421, _LOCKER_PIN + "\r\n      </input>", new)
    failures, stats = check.check_xml(mutant, prefabs=prefabs)
    assert message in failures, failures
    assert stats["mod_items"] == 1


def test_box_slot_naming_a_missing_id_fails_without_crashing(
    built_xml: str, prefabs: dict[str, dict[str, object]]
) -> None:
    """A component slot naming no entity gives FAIL lines, not a KeyError."""
    mutant = _edit_item(built_xml, 1425, 'contained="732,', 'contained="9999,')
    failures, _ = check.check_xml(mutant, prefabs=prefabs)
    assert (
        "circuitbox #1425 (Battery charge rate): <Wire id='3'> backing wire #733 "
        "ends on missing entity #9999"
    ) in failures, failures


def test_backing_wire_link_without_index_fails(
    built_xml: str, prefabs: dict[str, dict[str, object]]
) -> None:
    """A backing wire's `<link>` with no `i` fails."""
    mutant = _edit_item(built_xml, 732, '<link w="733" i="0" />', '<link w="733" />')
    failures, _ = check.check_xml(mutant, prefabs=prefabs)
    assert failures == [
        "circuitbox #1425 (Battery charge rate): <Wire id='3'> backing wire #733 "
        "has a link with no i on #732.signal_out, expected 0"
    ]


_BOX = 1425
_RELAY_OUT_LINK = '<link w="1423" i="0" />'


@pytest.mark.parametrize(
    ("item_id", "old", "new", "message"),
    [
        (
            None,
            "\r\n  <Item ",
            '\r\n  <Structure ID="70000" />\r\n  <Item ',
            "ID 70000 out of valid range 1..65530",
        ),
        (
            None,
            "\r\n  <Item ",
            '\r\n  <Structure ID="x1" />\r\n  <Item ',
            "non-integer ID 'x1' on <Structure>",
        ),
        (1424, 'linked="', 'linked="9999,', "bad linked ref 9999 on #1424 valve"),
        (
            1421,
            'contained=""',
            'contained="9999"',
            "bad contained ref 9999 on #1421 EXOdivingsuitlocker",
        ),
        (
            1421,
            'contained=""',
            'contained="732"',
            "item #732 contained in 2 containers",
        ),
        (
            1421,
            '\r\n        <link w="1423" i="1" />',
            "",
            "wire #1423 (redwire) has 1 end(s) (loose)",
        ),
        (
            597,
            '<input name="power_in">',
            '<input name="bogus_in">',
            "pin 'bogus_in' not in prefab for #597 relaycomponent (1 wires)",
        ),
        (
            597,
            '<input name="power_in">\r\n        <link w="601" i="1" />\r\n'
            "      </input>",
            '<output name="power_in">\r\n        <link w="601" i="1" />\r\n'
            "      </output>",
            "pin kind mismatch on #597 relaycomponent.power_in: "
            "expected input, got output",
        ),
        (
            597,
            _RELAY_OUT_LINK,
            _RELAY_OUT_LINK + '\r\n        <link w="1422" i="0" />',
            "pin #597 relaycomponent.power_out has 6 wires > maxwires 5",
        ),
        (
            1421,
            '<input name="power_in">',
            '<input name="signal_in">',
            "power<->signal wire #1423: #597 relaycomponent.power_out <-> "
            "#1421 EXOdivingsuitlocker.signal_in",
        ),
        (
            1421,
            _LOCKER_PIN + "\r\n      </input>",
            _LOCKER_PIN.replace("input", "output") + "\r\n      </output>",
            "invalid power link wire #1423: #597 relaycomponent.power_out(output) <-> "
            "#1421 EXOdivingsuitlocker.power_in(output)",
        ),
        (
            _BOX,
            'contained="733;736;739,',
            'contained="733;736;739,,',
            "circuitbox #1425 (Battery charge rate): wire container has 11 slots > 10",
        ),
        (
            _BOX,
            'contained="732,',
            'contained="732;9999,',
            "circuitbox #1425 (Battery charge rate): component container slot 0 "
            "has stack size 2 > 1",
        ),
        (
            _BOX,
            'contained="733;',
            'contained="1423;733;',
            "circuitbox #1425 (Battery charge rate): wire container slot 0 mixes "
            "wire prefabs ['redwire', 'wire']",
        ),
        (
            _BOX,
            '<Component id="0" ',
            "<Component ",
            "circuitbox #1425 (Battery charge rate): <Component> missing id attribute",
        ),
        (
            _BOX,
            '<Wire id="0" ',
            "<Wire ",
            "circuitbox #1425 (Battery charge rate): <Wire> missing id attribute",
        ),
        (
            _BOX,
            '<Component id="1" ',
            '<Component id="0" ',
            "circuitbox #1425 (Battery charge rate): duplicate <Component id='0'>",
        ),
        (
            _BOX,
            'backingitemid="0,0" usedresource',
            'backingitemid="x" usedresource',
            "circuitbox #1425 (Battery charge rate): <Component id='0'> invalid "
            "backingitemid='x'",
        ),
        (
            _BOX,
            '<Wire id="3" backingitemid="0,0"',
            '<Wire id="3" backingitemid="x"',
            "circuitbox #1425 (Battery charge rate): <Wire id='3'> invalid "
            "backingitemid='x'",
        ),
        (
            732,
            'identifier="memorycomponent"',
            'identifier="battery"',
            "circuitbox #1425 (Battery charge rate): contained component #732 "
            "(battery) lacks circuitboxcomponent prefab tag",
        ),
        (
            732,
            '<input name="signal_in" />',
            '<input name="signal_in">\r\n        <link w="1423" i="0" />\r\n'
            "      </input>",
            "circuitbox #1425 (Battery charge rate): contained part #732 "
            "(memorycomponent).signal_in has loose <link w='1423'>",
        ),
        (
            _BOX,
            '<From name="signal_out" target="0" />',
            '<From name="signal_in" target="0" />',
            "circuitbox #1425 (Battery charge rate): <Wire id='3'> <From "
            "name='signal_in' target='0'> does not name an existing output pin on #732",
        ),
        (
            _BOX,
            '<To name="signal_in1" target="1" />',
            '<To name="signal_out" target="1" />',
            "circuitbox #1425 (Battery charge rate): <Wire id='3'> <To "
            "name='signal_out' target='1'> does not name an existing input pin on #731",
        ),
        (
            _BOX,
            '<From name="signal_in1" target="" />',
            '<From name="signal_in42" target="" />',
            "circuitbox #1425 (Battery charge rate): <Wire id='0'> <From "
            "name='signal_in42' target=\"\"> does not name an existing box input pin",
        ),
        (
            _BOX,
            '<To name="signal_out1" target="" />',
            '<To name="signal_out42" target="" />',
            "circuitbox #1425 (Battery charge rate): <Wire id='6'> <To "
            "name='signal_out42' target=\"\"> does not name an existing box output pin",
        ),
        (
            _BOX,
            '<Wire id="0" backingitemid=""',
            '<Wire id="0" backingitemid="0,5"',
            "circuitbox #1425 (Battery charge rate): <Wire id='0'> touches box I/O pin "
            "but has backingitemid='0,5'",
        ),
        (
            _BOX,
            '<Wire id="4" backingitemid="0,1"',
            '<Wire id="4" backingitemid="0,0"',
            "circuitbox #1425 (Battery charge rate): duplicate wire "
            "backingitemid='0,0'",
        ),
        (
            _BOX,
            '<To name="signal_in1" target="1" />',
            '<To name="signal_in1" target="3" />',
            "circuitbox #1425 (Battery charge rate): <Wire id='3'> backing wire #733 "
            "links [(731, 'signal_in1'), (732, 'signal_out')] != expected "
            "[(732, 'signal_out'), (734, 'signal_in1')]",
        ),
        (
            _BOX,
            '<From name="signal_in1" target="" />',
            '<From name="signal_in2" target="" />',
            "circuitbox #1425 (Battery charge rate): box pin 'signal_in1' has outside "
            "wire(s) but no inside <Wire>",
        ),
        (
            _BOX,
            '<output name="signal_out1">\r\n        <link w="743" i="0" />\r\n'
            "      </output>",
            '<output name="signal_out1" />',
            "circuitbox #1425 (Battery charge rate): box pin 'signal_out1' has inside "
            "<Wire>(s) but no outside wire",
        ),
    ],
)
def test_rule_family_fires_on_built_sub(
    built_xml: str,
    prefabs: dict[str, dict[str, object]],
    item_id: int | None,
    old: str,
    new: str,
    message: str,
) -> None:
    """One edit to the real built sub makes each rule family report its message."""
    mutant = _edit_item(built_xml, item_id, old, new)
    failures, _ = check.check_xml(mutant, prefabs=prefabs)
    assert message in failures, failures


def test_missing_circuitbox_and_container_fail(
    built_xml: str, prefabs: dict[str, dict[str, object]]
) -> None:
    """A box with no `<CircuitBox>`, or with one `<ItemContainer>`, fails."""
    block = next(b for b in iter_item_blocks(built_xml) if b.item_id == _BOX)
    no_cb = re.sub(r"\r\n    <CircuitBox\b.*?</CircuitBox>", "", block.text, flags=re.S)
    one_container = re.sub(
        r"\r\n    <ItemContainer\b[^>]*/>(?=\r\n    <CircuitBox)", "", block.text
    )
    for text, message in (
        (no_cb, "circuitbox #1425 (circuitbox@-216,44): missing <CircuitBox> element"),
        (
            one_container,
            "circuitbox #1425 (Battery charge rate): expected 2 <ItemContainer> "
            "elements, found 1",
        ),
    ):
        assert text != block.text
        mutant = built_xml[: block.start] + text + built_xml[block.end :]
        failures, _ = check.check_xml(mutant, prefabs=prefabs)
        assert message in failures, failures


def _run_main(
    args: list[str], prefabs: dict[str, dict[str, object]]
) -> tuple[int, str]:
    """Run `check.main` with the session's prefabs and return `(code, stdout)`."""
    stdout = io.StringIO()
    with (
        mock.patch.object(check, "load_prefabs", return_value=prefabs),
        contextlib.redirect_stdout(stdout),
    ):
        code = check.main(args)
    return code, stdout.getvalue()


def test_main_prints_ok_for_the_built_sub(
    prefabs: dict[str, dict[str, object]],
) -> None:
    """`check.main` exits 0 and prints one OK line with the drone's counts."""
    code, out = _run_main([str(build.OUTPUT_SUB_PATH)], prefabs)
    assert code == 0
    assert out == (
        f"OK {build.OUTPUT_SUB_PATH} (entities=1425, items=667, wires=295, "
        "spare_wires=0, unknown_skipped=0, mod_items=1, circuit_boxes=2; "
        "linked_subs=1 (entities=179, items=153, wires=88, unknown_skipped=0, "
        "mod_items=0))\n"
    )


def test_main_prints_one_fail_line_per_failure(
    built_xml: str, prefabs: dict[str, dict[str, object]], tmp_path: Path
) -> None:
    """`check.main` exits 1 and prints `FAIL <reason>` for each failure."""
    mutant = _edit_item(built_xml, 1424, 'linked="', 'linked="9998,9999,')
    path = tmp_path / "mutant.xml"
    path.write_bytes(mutant.encode("utf-8"))
    code, out = _run_main([str(path)], prefabs)
    assert code == 1
    assert out.splitlines() == [
        "FAIL bad linked ref 9998 on #1424 valve",
        "FAIL bad linked ref 9999 on #1424 valve",
    ]


def test_main_fails_on_usage_and_unreadable_file(
    prefabs: dict[str, dict[str, object]], tmp_path: Path
) -> None:
    """`check.main` exits 1 on a wrong argument count or a missing file."""
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        assert _run_main([], prefabs) == (1, "")
    assert stderr.getvalue() == "FAIL usage: python -I tools/check.py <sub or xml>\n"
    missing = tmp_path / "missing.sub"
    code, out = _run_main([str(missing)], prefabs)
    assert code == 1
    assert out.startswith(f"FAIL Failed to read {missing}: ")
