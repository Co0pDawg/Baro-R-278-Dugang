"""The exact change graph from the base sub to the build: Fixes A-F and nothing else."""

from __future__ import annotations

import contextlib
import io
from pathlib import Path

from tools import changegraph, subfile
from tools.changegraph import AttrChange, ChangeGraph, CircuitBoxSummary

_FIX_ATTR_CHANGES = (
    *(
        AttrChange(f"battery@-301,{y}", "PowerContainer.MaxOutPut", "1300", "2300")
        for y in (-19, 109, 45)
    ),
    *(
        AttrChange(f"motiondetector@{xy}", "MotionSensor.IgnoreDead", "False", "True")
        for xy in (
            "-11,328",
            "-172,120",
            "-668,120",
            "-940,120",
            "1317,24",
            "564,120",
            "948,24",
        )
    ),
    AttrChange("pump@-567,-232", "linked", "", "1424"),
    AttrChange("relaycomponent@-351,375", "RelayComponent.MaxPower", "1000", "3100"),
    *(
        AttrChange(
            f"supercapacitor@{x},-12", "PowerContainer.RechargeSpeed", "0", "1000"
        )
        for x in (592, 672, 752)
    ),
)

EXPECTED_CHANGEGRAPH = ChangeGraph(
    root_attr_changes=(
        AttrChange("Submarine", "checkval", "321882213", "1268491606"),
        AttrChange(
            "Submarine",
            "requiredcontentpackages",
            "",
            "Vanilla, Exosuit Platform - H&H Updated",
        ),
    ),
    added_items=("valve@-415,-160",),
    removed_items=(),
    item_attr_changes=_FIX_ATTR_CHANGES,
    added_connections=(),
    removed_connections=(),
    added_links=(
        ("pump@-567,-232", "valve@-415,-160"),
        ("valve@-415,-160", "pump@-567,-232"),
    ),
    removed_links=(),
    circuit_boxes=(
        CircuitBoxSummary(
            name="Ballast control",
            position="-216,88",
            parts=(
                "addercomponent@-495,-361",
                "floorcomponent@-400,-344",
                "memorycomponent@-400,-360",
                "memorycomponent@-479,-345",
                "memorycomponent@-495,-345",
                "multiplycomponent@-400,-377",
                "multiplycomponent@-479,-361",
                "subtractcomponent@-432,-345",
                "subtractcomponent@-432,-377",
            ),
            inputs=(("signal_in1", "Velocity Y"), ("signal_in2", "Ballast water %")),
            outputs=(
                ("signal_out1", "Ballast pump speed"),
                ("signal_out2", "Duct blocks"),
            ),
        ),
        CircuitBoxSummary(
            name="Battery charge rate",
            position="-216,44",
            parts=tuple(
                f"{idf}@{x},{y}"
                for idf, x in (("memorycomponent", -224), ("subtractcomponent", -207))
                for y in (103, 71, 87)
            ),
            inputs=tuple((f"signal_in{n}", f"Battery {n} charge %") for n in (1, 2, 3)),
            outputs=tuple((f"signal_out{n}", f"Battery {n} rate") for n in (1, 2, 3)),
        ),
    ),
)


def test_exact_changegraph(base_xml: str, built_xml: str) -> None:
    """Any extra, missing or altered item, attribute, wire or link fails."""
    actual = changegraph.compute_changegraph(base_xml, built_xml)
    assert actual == EXPECTED_CHANGEGRAPH


def test_no_wire_or_connection_changes(base_xml: str, built_xml: str) -> None:
    """The build adds and removes no wire and no pin connection."""
    actual = changegraph.compute_changegraph(base_xml, built_xml)
    assert actual.added_connections == ()
    assert actual.removed_connections == ()
    assert not any(item.split("@")[0].endswith("wire") for item in actual.added_items)


def test_format_changegraph_renders_every_section() -> None:
    """Each section prints its header, then one line per entry in a fixed form."""
    graph = ChangeGraph(
        root_attr_changes=(AttrChange("Submarine", "checkval", "1", "2"),),
        added_items=("valve@0,0",),
        removed_items=("pump@1,1",),
        item_attr_changes=(AttrChange("pump@2,2", "linked", "", "5"),),
        added_connections=(("a@0,0.signal_out", "b@0,0.signal_in"),),
        removed_connections=(("c@0,0.power_out", "d@0,0.power_in"),),
        added_links=(("pump@2,2", "valve@0,0"),),
        removed_links=(("pump@1,1", "valve@0,0"),),
        circuit_boxes=(
            CircuitBoxSummary(
                name="Box",
                position="3,4",
                parts=("addercomponent@5,6", "memorycomponent@7,8"),
                inputs=(("signal_in1", "Speed"), ("signal_in2", "")),
                outputs=(("signal_out1", "Out"),),
            ),
        ),
    )
    assert changegraph.format_changegraph(graph).split("\n") == [
        "== Submarine attributes changed ==",
        "  ~ Submarine.checkval: '1' -> '2'",
        "== Items added ==",
        "  + valve@0,0",
        "== Items removed ==",
        "  - pump@1,1",
        "== Non-new item attributes changed ==",
        "  ~ pump@2,2 linked: '' -> '5'",
        "== Connections removed ==",
        "  - c@0,0.power_out <-> d@0,0.power_in",
        "== Connections added ==",
        "  + a@0,0.signal_out <-> b@0,0.signal_in",
        "== Linked entities removed ==",
        "  - pump@1,1 -> valve@0,0",
        "== Linked entities added ==",
        "  + pump@2,2 -> valve@0,0",
        "== Circuit boxes ==",
        "  * Box @3,4 (2 parts)",
        "    parts: addercomponent@5,6, memorycomponent@7,8",
        "    inputs (2): signal_in1='Speed', signal_in2",
        "    outputs (1): signal_out1='Out'",
    ]


def _run_main(args: list[str]) -> tuple[int, str, str]:
    """Run `changegraph.main` and return `(code, stdout, stderr)`."""
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = changegraph.main(args)
    return code, stdout.getvalue(), stderr.getvalue()


def test_main_prints_the_base_to_build_graph(
    base_xml: str, built_xml: str, tmp_path: Path
) -> None:
    """With no arguments, or the two subs as files, `main` prints the graph."""
    expected = changegraph.format_changegraph(EXPECTED_CHANGEGRAPH) + "\n"
    assert _run_main([]) == (0, expected, "")
    before, after = tmp_path / "before.xml", tmp_path / "after.sub"
    before.write_bytes(base_xml.encode("utf-8"))
    subfile.write_sub(after, built_xml)
    assert _run_main([str(before), str(after)]) == (0, expected, "")


def test_main_fails_on_usage_and_unreadable_file(tmp_path: Path) -> None:
    """`main` exits 1 on one argument or a missing file."""
    usage = "FAIL usage: python -I tools/changegraph.py [<before> <after>]\n"
    assert _run_main(["one"]) == (1, "", usage)
    missing = tmp_path / "missing.sub"
    code, out, err = _run_main([str(missing), str(missing)])
    assert (code, out) == (1, "")
    assert err.startswith(f"FAIL Failed to read {missing}: ")
