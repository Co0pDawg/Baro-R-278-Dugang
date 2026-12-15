"""The exact change graph from the base sub to the build: F1-F11, then the boxes."""

from __future__ import annotations

import contextlib
import dataclasses
import io
from pathlib import Path

from tools import changegraph, subfile
from tools.changegraph import AttrChange, ChangeGraph, CircuitBoxSummary

# The full printed graph of the build with `circuit_boxes` skipped: F1-F11 and
# nothing else. Reviewed line by line against the fix list; regenerate only when
# a fix changes on purpose.
EXPECTED_LINES = (
    "== Submarine attributes changed ==",
    "  ~ Submarine.checkval: '86503456' -> '855711002'",
    "  ~ Submarine.description: 'Submarines of the R-278 project is a modernized version of the Dugong submarine. Modernization provides for the replacement and installation of all necessary equipment for more modern, increased carrying capacity, refinement and expansion of internal compartments. The relatively small size of the submarine, increased autonomy and a large number of storage containers make the R-278 Dugong an excellent choice for a close-knit team of 5 people.' -> 'Submarines of the R-278 project is a modernized version of the Dugong submarine. Modernization provides for the replacement and installation of all necessary equipment for more modern, increased carrying capacity, refinement and expansion of internal compartments. The relatively small size of the submarine, increased autonomy and a large number of storage containers make the R-278 Dugang an excellent choice for a close-knit team of 5 people.'",
    "== Items added ==",
    "  + andcomponent@-495,-440",
    "  + andcomponent@-575,-440",
    "  + delaycomponent@-383,-440",
    "  + dividecomponent@-415,-440",
    "  + dividecomponent@-880,-440",
    "  + dividecomponent@-944,-440",
    "  + greatercomponent@-559,-440",
    "  + greatercomponent@16,135",
    "  + memorycomponent@-32,135",
    "  + memorycomponent@-543,-440",
    "  + memorycomponent@-912,-440",
    "  + memorycomponent@-928,-440",
    "  + notcomponent@-399,-440",
    "  + notcomponent@-431,-440",
    "  + notcomponent@-447,-440",
    "  + relaycomponent@-463,-440",
    "  + signalcheckcomponent@-511,-440",
    "  + signalcheckcomponent@-527,-440",
    "  + signalcheckcomponent@-591,-440",
    "  + signalcheckcomponent@-592,136",
    "  + signalcheckcomponent@-880,-425",
    "== Items removed ==",
    "  - equalscomponent@-568,136",
    "  - equalscomponent@1152,-440",
    "  - greatercomponent@-896,-409",
    "  - memorycomponent@-912,152",
    "  - signalcheckcomponent@-896,-424",
    "== Non-new item attributes changed ==",
    "  ~ andcomponent@-479,-440 AndComponent.FalseOutput: '' -> '1'",
    "  ~ motiondetector@-1115,93 MotionSensor.IgnoreDead: 'False' -> 'True'",
    "  ~ motiondetector@-1347,-128 MotionSensor.IgnoreDead: 'False' -> 'True'",
    "  ~ motiondetector@-275,-192 MotionSensor.IgnoreDead: 'False' -> 'True'",
    "  ~ motiondetector@1069,-192 MotionSensor.IgnoreDead: 'False' -> 'True'",
    "  ~ motiondetector@1173,96 MotionSensor.IgnoreDead: 'False' -> 'True'",
    "  ~ motiondetector@1397,96 MotionSensor.IgnoreDead: 'False' -> 'True'",
    "  ~ motiondetector@141,-192 MotionSensor.IgnoreDead: 'False' -> 'True'",
    "  ~ motiondetector@205,128 MotionSensor.IgnoreDead: 'False' -> 'True'",
    "  ~ motiondetector@333,-128 MotionSensor.IgnoreDead: 'False' -> 'True'",
    "  ~ motiondetector@5,352 MotionSensor.IgnoreDead: 'False' -> 'True'",
    "  ~ motiondetector@53,96 MotionSensor.IgnoreDead: 'False' -> 'True'",
    "  ~ motiondetector@805,96 MotionSensor.IgnoreDead: 'False' -> 'True'",
    "  ~ motiondetector@861,-192 MotionSensor.IgnoreDead: 'False' -> 'True'",
    "  ~ signalcheckcomponent@-432,120 SignalCheckComponent.Output: 'The airlock settings have been reset. Enter the command again if you see that the airlock is not working correctly' -> 'The airlock settings have been reset.'",
    "  ~ signalcheckcomponent@-560,-136 SignalCheckComponent.Output: '' -> '40'",
    "== Connections removed ==",
    "  - andcomponent@-479,-440.signal_out <-> reactor1@-880,-214.set_fissionrate",
    "  - andcomponent@1057,-421.signal_out <-> equalscomponent@1152,-440.signal_in2",
    "  - delaycomponent@-352,408.signal_out <-> relaycomponent@-144,376.toggle",
    "  - delaycomponent@-352,408.signal_out <-> relaycomponent@-336,408.toggle",
    "  - delaycomponent@-352,408.signal_out <-> relaycomponent@-368,408.toggle",
    "  - dividecomponent@-896,-440.signal_in1 <-> greatercomponent@-896,-409.signal_out",
    "  - dividecomponent@-896,-440.signal_in2 <-> reactor1@-880,-214.fuel_out",
    "  - door@-236,352.toggle <-> relaycomponent@-160,399.signal_out1",
    "  - equalscomponent@1152,-440.signal_in1 <-> signalcheckcomponent@1136,-440.signal_out",
    "  - equalscomponent@1152,-440.signal_out <-> relaycomponent@1168,-425.signal_in1",
    "  - greatercomponent@-896,-409.signal_in1 <-> reactor1@-880,-214.load_value_out",
    "  - greatercomponent@-896,-409.signal_in2 <-> reactor1@-880,-214.power_value_out",
    "  - greatercomponent@-896,-409.signal_out <-> signalcheckcomponent@-896,-424.signal_in",
    "  - hatch@912,-399.toggle <-> relaycomponent@1168,-425.signal_out1",
    "  - lever@-494,-322.signal_out <-> relaycomponent@-864,-425.set_state",
    "  - reactor1@-880,-214.fuel_out <-> signalcheckcomponent@-896,-424.set_output",
    "  - relaycomponent@-144,376.signal_out1 <-> relaycomponent@-384,392.set_state",
    "  - relaycomponent@-144,376.signal_out1 <-> relaycomponent@-384,408.set_state",
    "  - relaycomponent@-144,376.toggle <-> relaycomponent@-448,136.signal_out2",
    "  - relaycomponent@-176,400.toggle <-> relaycomponent@-448,136.signal_out2",
    "  - relaycomponent@-224,392.toggle <-> relaycomponent@-448,136.signal_out1",
    "  - relaycomponent@-224,408.toggle <-> relaycomponent@-448,136.signal_out1",
    "  - relaycomponent@-320,392.toggle <-> relaycomponent@-448,136.signal_out1",
    "  - relaycomponent@-336,376.toggle <-> relaycomponent@-448,136.signal_out2",
    "  - relaycomponent@-336,408.toggle <-> relaycomponent@-448,136.signal_out1",
    "  - relaycomponent@-368,408.toggle <-> relaycomponent@-448,136.signal_out1",
    "  - relaycomponent@-448,136.signal_out2 <-> relaycomponent@-80,376.toggle",
    "  - relaycomponent@-864,-425.signal_in1 <-> signalcheckcomponent@-896,-424.signal_out",
    "== Connections added ==",
    "  + andcomponent@-479,-440.signal_out <-> andcomponent@-495,-440.signal_in2",
    "  + andcomponent@-479,-440.signal_out <-> notcomponent@-431,-440.signal_in",
    "  + andcomponent@-479,-440.signal_out <-> relaycomponent@-463,-440.signal_in1",
    "  + andcomponent@-479,-440.signal_out <-> signalcheckcomponent@-527,-440.signal_in",
    "  + andcomponent@-495,-440.signal_in1 <-> lever@-494,-322.signal_out",
    "  + andcomponent@-495,-440.signal_in2 <-> notcomponent@-447,-440.signal_out",
    "  + andcomponent@-495,-440.signal_out <-> relaycomponent@-864,-425.set_state",
    "  + andcomponent@-575,-440.signal_in1 <-> notcomponent@-399,-440.signal_out",
    "  + andcomponent@-575,-440.signal_in2 <-> notcomponent@-431,-440.signal_out",
    "  + andcomponent@-575,-440.signal_out <-> delaycomponent@-383,-440.signal_in",
    "  + andcomponent@1057,-421.signal_out <-> equalscomponent@1152,-424.signal_in2",
    "  + delaycomponent@-352,408.signal_out <-> relaycomponent@-144,376.set_state",
    "  + delaycomponent@-352,408.signal_out <-> relaycomponent@-336,408.set_state",
    "  + delaycomponent@-352,408.signal_out <-> relaycomponent@-368,408.set_state",
    "  + delaycomponent@-383,-440.signal_out <-> signalcheckcomponent@-591,-440.signal_in",
    "  + dividecomponent@-415,-440.signal_in1 <-> junctionbox@1303,62.load_value_out",
    "  + dividecomponent@-415,-440.signal_in2 <-> memorycomponent@-543,-440.signal_out",
    "  + dividecomponent@-415,-440.signal_out <-> greatercomponent@-559,-440.signal_in2",
    "  + dividecomponent@-880,-440.signal_in1 <-> reactor1@-880,-214.load_value_out",
    "  + dividecomponent@-880,-440.signal_in2 <-> memorycomponent@-912,-440.signal_out",
    "  + dividecomponent@-880,-440.signal_out <-> dividecomponent@-896,-440.signal_in1",
    "  + dividecomponent@-880,-440.signal_out <-> relaycomponent@-864,-425.signal_in1",
    "  + dividecomponent@-896,-440.signal_in2 <-> dividecomponent@-944,-440.signal_out",
    "  + dividecomponent@-944,-440.signal_in1 <-> reactor1@-880,-214.fuel_out",
    "  + dividecomponent@-944,-440.signal_in2 <-> memorycomponent@-928,-440.signal_out",
    "  + door@-236,352.set_state <-> relaycomponent@-160,399.signal_out2",
    "  + greatercomponent@-559,-440.signal_in1 <-> junctionbox@1303,62.power_value_out",
    "  + greatercomponent@-559,-440.signal_out <-> notcomponent@-399,-440.signal_in",
    "  + greatercomponent@16,135.signal_in1 <-> memorycomponent@-32,135.signal_out",
    "  + greatercomponent@16,135.signal_in2 <-> smallpump@-356,197.condition_out",
    "  + greatercomponent@16,135.signal_out <-> orcomponent@-160,135.signal_in2",
    "  + notcomponent@-415,375.signal_out <-> relaycomponent@-160,399.signal_in2",
    "  + notcomponent@-447,-440.signal_in <-> relaycomponent@-463,-440.state_out",
    "  + notcomponent@-48,400.signal_out <-> relaycomponent@-384,392.set_state",
    "  + notcomponent@-48,400.signal_out <-> relaycomponent@-384,408.set_state",
    "  + orcomponent@1136,-122.signal_in1 <-> waterdetector@965,-98.signal_out",
    "  + orcomponent@257,-440.signal_in1 <-> waterdetector@-1433,-291.high_pressure",
    "  + orcomponent@513,-440.signal_in1 <-> waterdetector@1168,-385.high_pressure",
    "  + reactor1@-880,-214.fuel_out <-> signalcheckcomponent@-880,-425.signal_in",
    "  + reactor1@-880,-214.set_fissionrate <-> signalcheckcomponent@-511,-440.signal_out",
    "  + reactor1@-880,-214.set_turbineoutput <-> signalcheckcomponent@-511,-440.signal_out",
    "  + relaycomponent@-144,376.set_state <-> relaycomponent@-448,136.signal_out2",
    "  + relaycomponent@-176,400.set_state <-> relaycomponent@-448,136.signal_out1",
    "  + relaycomponent@-224,392.set_state <-> signalcheckcomponent@-592,136.signal_out",
    "  + relaycomponent@-224,408.set_state <-> relaycomponent@-448,136.signal_out1",
    "  + relaycomponent@-320,392.set_state <-> signalcheckcomponent@-592,136.signal_out",
    "  + relaycomponent@-336,376.set_state <-> relaycomponent@-448,136.signal_out1",
    "  + relaycomponent@-336,408.set_state <-> relaycomponent@-448,136.signal_out1",
    "  + relaycomponent@-368,408.set_state <-> relaycomponent@-448,136.signal_out1",
    "  + relaycomponent@-448,136.signal_out2 <-> signalcheckcomponent@-592,136.signal_in",
    "  + relaycomponent@-463,-440.set_state <-> signalcheckcomponent@-527,-440.signal_out",
    "  + relaycomponent@-463,-440.set_state <-> signalcheckcomponent@-591,-440.signal_out",
    "  + relaycomponent@-463,-440.signal_out1 <-> signalcheckcomponent@-511,-440.signal_in",
    "  + relaycomponent@-80,376.set_state <-> signalcheckcomponent@-592,136.signal_out",
    "  + relaycomponent@-864,-425.signal_in2 <-> signalcheckcomponent@-880,-425.signal_out",
    "== Linked entities removed ==",
    "== Linked entities added ==",
    "== Circuit boxes ==",
)


BOX_NAMES = {
    "Airlock control": "-36,205",
    "Airlock pump": "8,0",
    "Alarm state": "599,-200",
    "Battery gauge": "-1088,16",
    "Engine status": "-1392,-176",
    "Fire alarm": "327,-200",
    "Flood alarm": "287,-312",
    "Fore alarm sensors": "287,-200",
    "Guns and camera selector": "-928,-64",
    "Lower dock": "895,-264",
    "Oxygen status": "935,-280",
    "Pressure alarm": "327,-312",
    "Reactor control": "-248,-272",
    "Reactor lamps": "167,-232",
    "Reactor readouts": "-248,-312",
    "Searchlight and reactor emergency": "207,-200",
    "Sirens": "-1088,-24",
    "Terminal": "-888,-64",
    "Upper dock": "39,273",
}


def test_exact_changegraph(base_xml: str, unboxed_xml: str) -> None:
    """The logic fixes: any extra, missing or altered item, attribute, wire or
    link fails."""
    actual = changegraph.compute_changegraph(base_xml, unboxed_xml)
    assert tuple(changegraph.format_changegraph(actual).split("\n")) == EXPECTED_LINES


def test_boxes_change_only_checkval_and_the_box_list(
    base_xml: str, unboxed_xml: str, built_xml: str
) -> None:
    """Packing the boxes leaves every item, attribute and flattened connection of
    the logic fixes as it was; only `checkval` and the box list differ."""
    unboxed = changegraph.compute_changegraph(base_xml, unboxed_xml)
    boxed = changegraph.compute_changegraph(base_xml, built_xml)
    assert [c.attr for c in boxed.root_attr_changes] == [
        c.attr for c in unboxed.root_attr_changes
    ]
    assert unboxed.circuit_boxes == ()
    assert (
        dataclasses.replace(
            boxed, root_attr_changes=unboxed.root_attr_changes, circuit_boxes=()
        )
        == unboxed
    )


def test_no_links_and_nineteen_named_boxes(base_xml: str, built_xml: str) -> None:
    """The build adds no linked entities, and the 19 boxes sit where planned."""
    actual = changegraph.compute_changegraph(base_xml, built_xml)
    assert actual.added_links == ()
    assert actual.removed_links == ()
    assert {box.name: box.position for box in actual.circuit_boxes} == BOX_NAMES
    assert len(actual.circuit_boxes) == len(BOX_NAMES)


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
    graph = changegraph.compute_changegraph(base_xml, built_xml)
    expected = changegraph.format_changegraph(graph) + "\n"
    assert "== Circuit boxes ==\n  * Airlock control @-36,205 (41 parts)\n" in expected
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
