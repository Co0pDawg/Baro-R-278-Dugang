"""F1-F9 in the circuit simulator: each scenario passes on the build in every
shuffled update order (8 by default, `DUGANG_SEEDS` to change) and fails on the base
sub (in at least one of 4 orders)."""

from __future__ import annotations

from collections.abc import Iterable
from concurrent.futures import Executor

import pytest

from tests import simcases as sc
from tools import changegraph, sim

FUELS = (80, 160, 240, 320)
LOADS = (600, 1500, 2400, 3000)
# Fuel 80 cannot carry 3000 kW under this law: fission caps at 80 (heat 128), the
# turbine at 3000/32 = 94% holds the temperature near 34, and the temperature factor
# (34/50) caps output near 2190 kW (0.73). That cell is held to "no meltdown, under
# 70" only.
INFEASIBLE = ((80, 3000),)
GATED_SENSOR = "motiondetector@205,128"


def _check(pool: Executor, fn: sc.Case, cases: Iterable[tuple[object, ...]]) -> None:
    """Assert `fn` passes on the build for every seed and fails somewhere on base."""
    cases = list(cases)
    built = sc.run_cases(pool, fn, "built", cases)
    assert built == [], "\n".join(built[:20])
    base = sc.run_cases(pool, fn, "base", cases)
    assert base, f"{fn.__name__} also passes on the base sub"


def test_f1_reactor_matrix(pool: Executor) -> None:
    """F1: fuel 80-320 x load 600-3000 settle within 0.95-1.1 and stay under 70."""
    cells = [(f, ld) for f in FUELS for ld in LOADS if (f, ld) not in INFEASIBLE]
    _check(pool, sc.reactor_steady, cells)


def test_f1_reactor_infeasible_cell_is_safe(pool: Executor) -> None:
    """F1: the load the fuel cannot carry still neither melts nor overheats."""
    assert sc.run_cases(pool, sc.reactor_infeasible, "built", INFEASIBLE) == []


def test_f1_reactor_load_step(pool: Executor) -> None:
    """F1: a 600 -> 2400 -> 600 load step recovers at every fuel level."""
    _check(pool, sc.reactor_step, [(f,) for f in FUELS])


def test_f1_reactor_out_of_fuel(pool: Executor) -> None:
    """F1: fuel 0 sends fission 0, never a stale or non-numeric value."""
    _check(pool, sc.reactor_no_fuel, [()])


@pytest.mark.parametrize(
    "case",
    [
        sc.hold_full_supply,
        sc.hold_redock,
    ],
)
def test_f2_docked_hold(pool: Executor, case: sc.Case) -> None:
    """F2: docked with supply, relay#1570 is off and the reactor holds at 0."""
    _check(pool, case, [()])


def test_f2_docked_supply_levels(pool: Executor) -> None:
    """F2: no, weak and ample shore supply: at most one release, no cycling."""
    _check(pool, sc.hold_supply, [(0.0,), (0.3,), (0.7,), (0.9,), (1.0,)])


def test_f2_silent_junction_box_releases_the_hold(pool: Executor) -> None:
    """F2: a broken dock junction box cannot leave the reactor held off."""
    assert sc.run_cases(pool, sc.hold_silent_box, "built", [()]) == []


def test_f2_docked_hold_on_manual(pool: Executor) -> None:
    """F2: on manual control the docked hold works and its release stays silent."""
    assert sc.run_cases(pool, sc.hold_manual_docked, "built", [()]) == []


@pytest.mark.parametrize("case", [sc.hold_undocked, sc.hold_switch_off, sc.hold_manual])
def test_f2_normal_control_unchanged(pool: Executor, case: sc.Case) -> None:
    """F2: undocked, switch off and manual mode behave as automatic or manual control."""
    assert sc.run_cases(pool, case, "built", [()]) == []


def test_f3_weapons_charge_rate(pool: Executor) -> None:
    """F3: lever off sets 40% (400 of 1000); the terminal command still overrides it."""
    _check(pool, sc.weapons_rate, [(None, 400.0)])
    assert (
        sc.run_cases(
            pool, sc.weapons_rate, "built", [("Weapons charge rate 70", 700.0)]
        )
        == []
    )


CYCLE_SECONDS = tuple(float(t) for t in range(1, 12))


def test_f4_airlock_reset(pool: Executor) -> None:
    """F4: reset from idle, at each second of a cycle out (filling, flooded) and
    back, and twice in a row; each ends idle and then cycles out and back."""
    cases: list[tuple[object, ...]] = [
        ("idle", (1.0,), False),
        ("idle", (1.0,), True),
        ("out", CYCLE_SECONDS, False),
        ("back", CYCLE_SECONDS, False),
        ("out", (12.0,), True),
        ("back", (5.0,), True),
    ]
    _check(pool, sc.airlock_reset, cases)


def test_f5_airlock_emergency(pool: Executor) -> None:
    """F5: emergency in each idle state and at each second of a cycle both ways."""
    cases: list[tuple[object, ...]] = [
        ("idle", (1.0,)),
        ("idle_out", (1.0,)),
        ("out", CYCLE_SECONDS),
        ("back", CYCLE_SECONDS),
    ]
    _check(pool, sc.airlock_emergency, cases)


def test_f6_pump_failure_enters_emergency(pool: Executor) -> None:
    """F6: condition <= 10 (0 included) enters emergency; 11 does not; repair leaves it."""
    _check(pool, sc.pump_failure, [(0.0, True), (10.0, True), (11.0, False)])


def test_f4_f5_reset_during_emergency(pool: Executor) -> None:
    """F4/F5: a reset typed while in emergency never leaves both doors open."""
    times = CYCLE_SECONDS[::2]
    _check(
        pool,
        sc.airlock_reset_in_emergency,
        [("idle", (1.0,)), ("out", times), ("back", times)],
    )


def test_f6_pump_breaks_mid_cycle(pool: Executor) -> None:
    """F6: a pump that breaks during a cycle leaves the buttons working the doors."""
    times = CYCLE_SECONDS[::2]
    _check(pool, sc.pump_breaks_mid_cycle, [("out", times), ("back", times)])


def test_f7_lower_hatch(pool: Executor) -> None:
    """F7: undocking closes the hatch before the dock opens; redocking reopens it."""
    _check(pool, sc.lower_hatch_undock, [()])
    assert sc.run_cases(pool, sc.lower_hatch_switch_off, "built", [()]) == []


def test_f7_lever_path_unchanged(base_xml: str, built_xml: str) -> None:
    """F7: the lever@1004,-315 emergency path keeps every wire."""
    keys = {"lever@1004,-315", "notcomponent@1168,-440", "relaycomponent@1184,-425"}
    keys |= {"andcomponent@1184,-440", "hatch@912,-399"}
    graph = changegraph.compute_changegraph(base_xml, built_xml)
    touched = {
        end.split(".")[0]
        for pair in graph.added_connections + graph.removed_connections
        for end in pair
    }
    assert touched & keys == {"hatch@912,-399"}  # only its F7 toggle wire


def _dry_detector_rooms(xml_text: str) -> list[int]:
    """Hulls that are not wet rooms and hold at least one water detector."""
    net = sim.extract_netlist(xml_text)
    wet = {h.hull_id for h in net.hulls if h.wet}
    return sorted(
        {
            s.hull_id
            for s in net.specs
            if s.comp_tag == "WaterDetector"
            and s.hull_id is not None
            and s.hull_id not in wet
        }
    )


def test_f8_every_dry_room_raises_both_alarms(pool: Executor, built_xml: str) -> None:
    """F8: water or lethal pressure in any dry room with a detector raises that alarm.

    Wet rooms (airlock, airlock access, both ballast tanks, the docking ports) are
    left out.
    """
    rooms = _dry_detector_rooms(built_xml)
    assert len(rooms) == 11
    _check(pool, sc.alarm_room, sc.params(rooms, ("flood", "pressure")))


def test_f9_corpses_do_not_hold_doors(pool: Executor, built_xml: str) -> None:
    """F9: every motion-sensor door closes with only a moving corpse in range."""
    net = sim.extract_netlist(built_xml)
    pairs = sc.sensor_doors(net)
    sensors = [spec.key for spec in net.specs if spec.comp_tag == "MotionSensor"]
    assert len(sensors) == 13
    # The last sensor's door also needs relay@256,136, so it is simulated below.
    assert set(sensors) - {s for s, _ in pairs} == {GATED_SENSOR}
    _check(pool, sc.corpse_at_door, pairs)


def test_f9_gated_sensor_ignores_corpses(pool: Executor) -> None:
    """F9: the one sensor behind a relay also lets its hatch close on a corpse."""
    _check(pool, sc.corpse_at_door, [(GATED_SENSOR, "hatchwbuttons@80,144")])


def test_scenarios_leave_out_only_the_terminal_readouts() -> None:
    """The simulator skips no part a scenario depends on, except the parts that
    write the terminal's status text, which sends nothing on."""
    readouts = {"concatcomponent", "roundcomponent", "engine", "outpostoxygenerator"}
    for targets, allowed in (
        ((sc.REACTOR,), set()),
        ((sc.LOWER_HATCH, sc.LOWER_DOCK), set()),
        ((sc.FLOOD_END, sc.PRESSURE_END), set()),
        (sc.CAPACITORS, readouts),
        (sc.AIRLOCK_TARGETS, readouts),
    ):
        skipped = {key.split("@")[0] for key in sc.netlist("built", targets).unmodelled}
        assert skipped == allowed, targets
