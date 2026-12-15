"""`check.py` rules on the R-278 Dugang: mod items, valve links, circuit boxes and
each other rule family. The sub has no linked sub, so no test covers those."""

from __future__ import annotations

import contextlib
import io
from pathlib import Path
from unittest import mock

import pytest

from tools import build, check
from tools.xmltext import find_one, iter_item_blocks

RESET_RELAY = ("relaycomponent", (-448, 136, 16, 16))
DOCK_BOX = ("circuitbox", (39, 273, 32, 32))  # "Upper dock"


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


def _edit_item(
    xml_text: str,
    item: tuple[str, tuple[int, int, int, int]] | None,
    old: str,
    new: str,
) -> str:
    """Replace `old`, which must occur once in the item `(identifier, rect)`, with `new`.

    With `item` None, replace the first `old` in the whole document.
    """
    if item is None:
        assert old in xml_text
        return xml_text.replace(old, new, 1)
    block = find_one(iter_item_blocks(xml_text), identifier=item[0], rect=item[1])
    assert block.text.count(old) == 1, (item, old)
    return (
        xml_text[: block.start] + block.text.replace(old, new) + xml_text[block.end :]
    )


_OUT1_LAST = '<link w="2997" i="0" />'


@pytest.mark.parametrize(
    ("item", "old", "new", "message"),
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
        (
            RESET_RELAY,
            '<input name="toggle" />',
            '<input name="bogus_in">\r\n        <link w="2744" />\r\n      </input>',
            "pin 'bogus_in' not in prefab for #2749 relaycomponent (1 wires)",
        ),
        (
            RESET_RELAY,
            _OUT1_LAST,
            _OUT1_LAST + '\r\n        <link w="2998" i="0" />',
            "pin #2749 relaycomponent.signal_out1 has 6 wires > maxwires 5",
        ),
        (
            RESET_RELAY,
            '\r\n        <link w="3000" i="0" />',
            "",
            "wire #3000 (wire) has 1 end(s) (contained)",
        ),
        (
            ("orcomponent", (-816, -120, 16, 16)),
            '\r\n        <link w="2673" />',
            "",
            "wire #2673 (bluewire) has 1 end(s) (loose)",
        ),
    ],
)
def test_rule_family_fires_on_built_sub(
    built_xml: str,
    prefabs: dict[str, dict[str, object]],
    item: tuple[str, tuple[int, int, int, int]] | None,
    old: str,
    new: str,
    message: str,
) -> None:
    """One edit to the real built sub makes each rule family report its message."""
    mutant = _edit_item(built_xml, item, old, new)
    failures, _ = check.check_xml(mutant, prefabs=prefabs)
    assert message in failures, failures


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (
            'contained="498,',
            'contained="9999,',
            "<Wire id='6'> backing wire #505 ends on missing entity #9999",
        ),
        (
            'contained="498,',
            'contained="498;497,',
            "component container slot 0 has stack size 2 > 1",
        ),
        (
            'contained="505;507;508,',
            'contained="505;507;508,,',
            "wire container has 11 slots > 10",
        ),
        ('<Component id="0" ', "<Component ", "<Component> missing id attribute"),
        ('<Component id="1" ', '<Component id="0" ', "duplicate <Component id='0'>"),
        (
            'position="-180,320" backingitemid="0,0"',
            'position="-180,320" backingitemid="0"',
            "<Component id='0'> invalid backingitemid='0'",
        ),
        (
            'position="-180,320" backingitemid="0,0"',
            'position="-180,320" backingitemid="1,0"',
            "contained component #498 has no <Component> entry",
        ),
        (
            '<From name="signal_out" target="4" />',
            '<From name="signal_in" target="4" />',
            "<Wire id='7'> <From name='signal_in' target='4'> does not name an "
            "existing output pin on #495",
        ),
        (
            '<To name="signal_in2" target="1" />',
            '<To name="signal_out" target="1" />',
            "<Wire id='7'> <To name='signal_out' target='1'> does not name an "
            "existing input pin on #497",
        ),
        (
            '<Wire id="0" backingitemid=""',
            '<Wire id="0" backingitemid="0,5"',
            "<Wire id='0'> touches box I/O pin but has backingitemid='0,5'",
        ),
        (
            '<Wire id="7" backingitemid="0,1"',
            '<Wire id="7" backingitemid="0,0"',
            "duplicate wire backingitemid='0,0'",
        ),
        (
            '<Wire id="7" backingitemid="0,1"',
            '<Wire id="7" backingitemid=""',
            "contained wire #507 has no <Wire> entry",
        ),
        (
            '<To name="signal_in2" target="1" />',
            '<To name="signal_in2" target="0" />',
            "<Wire id='7'> backing wire #507 links [(495, 'signal_out'), "
            "(497, 'signal_in2')] != expected [(495, 'signal_out'), "
            "(498, 'signal_in2')]",
        ),
        (
            '<To name="signal_out3" target="" />',
            '<To name="signal_out4" target="" />',
            "box pin 'signal_out3' has outside wire(s) but no inside <Wire>",
        ),
        (
            '<link w="502" i="1" />',
            "",
            "box pin 'signal_in1' has inside <Wire>(s) but no outside wire",
        ),
    ],
)
def test_circuit_box_rules_fire_on_built_sub(
    built_xml: str,
    prefabs: dict[str, dict[str, object]],
    old: str,
    new: str,
    message: str,
) -> None:
    """One edit to a real circuit box makes each box rule report its message."""
    mutant = _edit_item(built_xml, DOCK_BOX, old, new)
    failures, _ = check.check_xml(mutant, prefabs=prefabs)
    assert f"circuitbox #3040 (Upper dock): {message}" in failures, failures


def test_new_wires_stay_under_maxwires(
    built_xml: str, prefabs: dict[str, dict[str, object]]
) -> None:
    """The built sub's fullest new pin (reset relay signal_out1) sits at the limit."""
    failures, stats = check.check_xml(built_xml, prefabs=prefabs)
    assert failures == []
    block = find_one(
        iter_item_blocks(built_xml), identifier=RESET_RELAY[0], rect=RESET_RELAY[1]
    )
    pin = block.text[block.text.index('<output name="signal_out1">') :]
    assert pin[: pin.index("</output>")].count("<link ") == 5
    assert stats["spare_wires"] == 0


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
    """`check.main` exits 0 and prints one OK line with the build's counts."""
    code, out = _run_main([str(build.OUTPUT_SUB_PATH)], prefabs)
    assert code == 0
    assert out == (
        f"OK {build.OUTPUT_SUB_PATH} (entities=2956, items=1851, wires=800, "
        "spare_wires=0, unknown_skipped=0, mod_items=0, circuit_boxes=19; "
        "linked_subs=0 (entities=0, items=0, wires=0, unknown_skipped=0, "
        "mod_items=0))\n"
    )


def test_main_prints_one_fail_line_per_failure(
    built_xml: str, prefabs: dict[str, dict[str, object]], tmp_path: Path
) -> None:
    """`check.main` exits 1 and prints `FAIL <reason>` for each failure."""
    mutant = _edit_item(
        built_xml,
        RESET_RELAY,
        'conditionpercentage="100"',
        'conditionpercentage="100" linked="9998,9999"',
    )
    path = tmp_path / "mutant.xml"
    path.write_bytes(mutant.encode("utf-8"))
    code, out = _run_main([str(path)], prefabs)
    assert code == 1
    assert out.splitlines() == [
        "FAIL bad linked ref 9998 on #2749 relaycomponent",
        "FAIL bad linked ref 9999 on #2749 relaycomponent",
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
