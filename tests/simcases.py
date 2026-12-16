"""Simulated scenarios for F1-F9, run per sub ("base" or "built") and seed.

Each case returns `None` when the scenario passes and a short failure message
otherwise. The functions are module-level so worker processes can import them;
`run_cases` maps them over seeds on a process pool.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Executor
from functools import lru_cache
import math
import os

from tools import build, sim, subfile


def _seed_count() -> int:
    """`DUGANG_SEEDS` seeds for the built sub (default 8; `DUGANG_SEEDS=40` is the full check)."""
    raw = os.environ.get("DUGANG_SEEDS", "").strip()
    return int(raw) if raw.isdigit() and int(raw) > 0 else 8


SEEDS = range(_seed_count())
BASE_SEEDS = range(4)
SUBS = {"base": build.BASE_SUB_PATH, "built": build.OUTPUT_SUB_PATH}

Case = Callable[..., str | None]


@lru_cache(maxsize=None)
def _xml(label: str) -> str:
    """Read one sub's XML once per process."""
    return subfile.read_sub(SUBS[label])


@lru_cache(maxsize=None)
def netlist(label: str, targets: tuple[str, ...]) -> sim.Netlist:
    """Extract the part of one sub that can reach `targets`, once per process."""
    return sim.extract_netlist(_xml(label), targets=targets)


def _call(job: tuple[Case, str, int, tuple[object, ...]]) -> str | None:
    """Run one case; prefix its failure with where it happened."""
    fn, label, seed, args = job
    result = fn(label, seed, *args)
    return None if result is None else f"{fn.__name__}{args} seed {seed}: {result}"


def run_cases(
    pool: Executor,
    fn: Case,
    label: str,
    params: Iterable[tuple[object, ...]],
    seeds: Iterable[int] | None = None,
) -> list[str]:
    """Run `fn(label, seed, *args)` for every seed and parameter tuple; return failures."""
    chosen = seeds if seeds is not None else (SEEDS if label == "built" else BASE_SEEDS)
    jobs = [(fn, label, seed, args) for args in params for seed in chosen]
    return [msg for msg in pool.map(_call, jobs, chunksize=4) if msg is not None]


# ---------------------------------------------------------------------------
# F1 and F2: reactor
# ---------------------------------------------------------------------------

REACTOR = "reactor1@-880,-214"
REACTOR_RELAY = "relaycomponent@-864,-425"
REACTOR_LEVER = "lever@-494,-322"
HOLD_SWITCH = "switch@-448,-327"
UPPER_DOCK = "dockinghatch@79,449"
DOCK_JUNCTION_BOX = "junctionbox@1303,62"
MIN_DOCK_SUPPLY = 0.8
VOLTAGE_OK = (0.95, 1.1)
MAX_SAFE_TEMP = 70.0


def _reactor_sim(label: str, seed: int, fuel: float, load: float) -> sim.Simulator:
    """A reactor-control simulator with the given fuel and grid load."""
    s = sim.Simulator(netlist(label, (REACTOR,)), seed=seed)
    s.typed(REACTOR, sim.ReactorNode).fuel = fuel
    s.grid_load = load
    return s


def _voltage_window(s: sim.Simulator, seconds: float) -> tuple[float, float]:
    """Run `seconds` and return the min and max grid voltage (power / load)."""
    lo, hi = math.inf, -math.inf
    for _ in range(int(seconds * sim.FPS)):
        s.step()
        volts = s.grid_power / s.grid_load if s.grid_load else 1.0
        lo, hi = min(lo, volts), max(hi, volts)
    return lo, hi


def reactor_steady(label: str, seed: int, fuel: float, load: float) -> str | None:
    """Fixed load for 90 s: from 60 s on the temperature stays under 70 and the
    voltage ends within 0.95-1.1; no meltdown."""
    s = _reactor_sim(label, seed, fuel, load)
    reactor = s.typed(REACTOR, sim.ReactorNode)
    s.run(60)
    hottest = 0.0
    for _ in range(20 * sim.FPS):
        s.step()
        hottest = max(hottest, reactor.temperature)
    lo, hi = _voltage_window(s, 10)
    hottest = max(hottest, reactor.temperature)
    if reactor.melted_down:
        return "meltdown"
    if hottest >= MAX_SAFE_TEMP:
        return f"temperature {hottest:.1f} after 60 s"
    if lo < VOLTAGE_OK[0] or hi > VOLTAGE_OK[1]:
        return f"voltage {lo:.3f}-{hi:.3f} in the last 10 s"
    return None


def reactor_infeasible(label: str, seed: int, fuel: float, load: float) -> str | None:
    """A load the fuel cannot carry: no meltdown and under 70 after 60 s."""
    s = _reactor_sim(label, seed, fuel, load)
    reactor = s.typed(REACTOR, sim.ReactorNode)
    s.run(60)
    hottest = 0.0
    for _ in range(30 * sim.FPS):
        s.step()
        hottest = max(hottest, reactor.temperature)
    if reactor.melted_down:
        return "meltdown"
    if hottest >= MAX_SAFE_TEMP:
        return f"temperature {hottest:.1f} after 60 s"
    return None


def reactor_step(label: str, seed: int, fuel: float) -> str | None:
    """Load 600 -> 2400 -> 600, 45 s each: each phase ends within 0.95-1.1."""
    s = _reactor_sim(label, seed, fuel, 600)
    reactor = s.typed(REACTOR, sim.ReactorNode)
    for load in (600.0, 2400.0, 600.0):
        s.grid_load = load
        s.run(35)
        lo, hi = _voltage_window(s, 10)
        if reactor.melted_down:
            return f"meltdown at load {load}"
        if lo < VOLTAGE_OK[0] or hi > VOLTAGE_OK[1]:
            return f"load {load}: voltage {lo:.3f}-{hi:.3f} at the end"
    return None


def reactor_no_fuel(label: str, seed: int) -> str | None:
    """Fuel runs out: every fission command stays a number and the last is 0."""
    s = _reactor_sim(label, seed, 160, 1500)
    reactor = s.typed(REACTOR, sim.ReactorNode)
    s.run(30)
    reactor.record = True
    reactor.fuel = 0.0
    s.run(5)
    fission = [v for pin, v in reactor.commands if pin == "set_fissionrate"]
    bad = [v for v in fission if not math.isfinite(sim._parse_float(v)[1])]
    if bad:
        return f"non-numeric fission commands {sorted(set(bad))}"
    if not fission or fission[-1] != "0":
        return f"last fission command {fission[-1:]!r}, expected '0'"
    return None


def _hold_sim(
    label: str, seed: int, *, lever: bool = True, switch: bool = True
) -> sim.Simulator:
    """Reactor at fuel 160, load 1500, warmed up undocked for 30 s."""
    s = _reactor_sim(label, seed, 160, 1500)
    s.typed(REACTOR_LEVER, sim.ControllerNode).state = lever
    s.typed(HOLD_SWITCH, sim.ControllerNode).state = switch
    s.run(30)
    return s


def _relay_flips(s: sim.Simulator, seconds: float) -> tuple[int, float, float]:
    """Run, counting relay#1570 state changes; return flips and the last-10-s voltage."""
    relay = s.typed(REACTOR_RELAY, sim.RelayNode)
    flips, prev = 0, relay.is_on
    lo, hi = math.inf, -math.inf
    frames = int(seconds * sim.FPS)
    for frame in range(frames):
        s.step()
        if relay.is_on != prev:
            flips, prev = flips + 1, relay.is_on
        if frame >= frames - 10 * sim.FPS:
            volts = s.grid_power / s.grid_load
            lo, hi = min(lo, volts), max(hi, volts)
    return flips, lo, hi


def _dock(s: sim.Simulator, docked: bool, supply: float) -> None:
    """Dock or undock the upper port with a shore supply of `supply` x load."""
    s.typed(UPPER_DOCK, sim.DockingPortNode).docked = docked
    s.shore_supply_kw = supply * s.grid_load


def hold_undocked(label: str, seed: int) -> str | None:
    """Undocked: automatic control carries the load, relay#1570 stays on."""
    s = _hold_sim(label, seed)
    flips, lo, hi = _relay_flips(s, 30)
    if flips or not s.typed(REACTOR_RELAY, sim.RelayNode).is_on:
        return f"relay#1570 flips {flips}"
    if lo < VOLTAGE_OK[0] or hi > VOLTAGE_OK[1]:
        return f"voltage {lo:.3f}-{hi:.3f}"
    return None


def hold_full_supply(label: str, seed: int) -> str | None:
    """Docked with full supply: relay#1570 off, both targets go to 0 and stay."""
    s = _hold_sim(label, seed)
    _dock(s, True, 1.0)
    reactor = s.typed(REACTOR, sim.ReactorNode)
    relay = s.typed(REACTOR_RELAY, sim.RelayNode)
    s.run(20)
    for _ in range(20 * sim.FPS):
        s.step()
        if relay.is_on or reactor.target_fission > 0 or reactor.target_turbine > 0:
            return (
                f"relay on={relay.is_on} fission={reactor.target_fission:.1f} "
                f"turbine={reactor.target_turbine:.1f} while holding"
            )
    return None


def hold_supply(label: str, seed: int, supply: float) -> str | None:
    """Docked with `supply` x load: at most one release, then steady (no cycling).

    Below 80% of the load the latch releases and the reactor carries the load.
    """
    s = _hold_sim(label, seed)
    _dock(s, True, supply)
    flips, lo, hi = _relay_flips(s, 60)
    relay_on = s.typed(REACTOR_RELAY, sim.RelayNode).is_on
    if flips > 2:
        return f"relay#1570 flipped {flips} times"
    if supply < MIN_DOCK_SUPPLY:
        if not relay_on:
            return "hold not released with too little supply"
        if lo < VOLTAGE_OK[0] or hi > VOLTAGE_OK[1]:
            return f"voltage {lo:.3f}-{hi:.3f} after release"
    elif relay_on:
        return "hold released with enough supply"
    return None


def hold_silent_box(label: str, seed: int) -> str | None:
    """Docked on a dead dock while the dock's junction box sends no readings.

    The hold still releases, once, and the reactor carries the load.
    """
    s = _hold_sim(label, seed)
    s.typed(DOCK_JUNCTION_BOX, sim.PowerTransferNode).silent = True
    _dock(s, True, 0.0)
    flips, lo, hi = _relay_flips(s, 60)
    if not s.typed(REACTOR_RELAY, sim.RelayNode).is_on:
        return "hold not released while the junction box is silent"
    if flips > 2:
        return f"relay#1570 flipped {flips} times"
    if lo < VOLTAGE_OK[0] or hi > VOLTAGE_OK[1]:
        return f"voltage {lo:.3f}-{hi:.3f} after release"
    return None


def hold_redock(label: str, seed: int) -> str | None:
    """Release on a dead dock, undock, then dock with full supply: the hold works again."""
    s = _hold_sim(label, seed)
    _dock(s, True, 0.0)
    s.run(40)
    relay = s.typed(REACTOR_RELAY, sim.RelayNode)
    if not relay.is_on:
        return "not released on the dead dock"
    _dock(s, False, 0.0)
    s.run(10)
    _dock(s, True, 1.0)
    s.run(20)
    reactor = s.typed(REACTOR, sim.ReactorNode)
    if relay.is_on or reactor.target_fission > 0 or reactor.target_turbine > 0:
        return "hold did not re-engage after redocking"
    return None


def hold_switch_off(label: str, seed: int) -> str | None:
    """Switch off while docked on a weak supply: normal automatic control."""
    s = _hold_sim(label, seed, switch=False)
    _dock(s, True, 0.3)
    flips, lo, hi = _relay_flips(s, 40)
    if flips or not s.typed(REACTOR_RELAY, sim.RelayNode).is_on:
        return f"relay#1570 flips {flips} with the hold switched off"
    if lo < VOLTAGE_OK[0] or hi > VOLTAGE_OK[1]:
        return f"voltage {lo:.3f}-{hi:.3f}"
    return None


def hold_manual(label: str, seed: int) -> str | None:
    """Lever switched to manual, undocked: from the next second on, no automatic
    signal reaches the reactor."""
    s = _reactor_sim(label, seed, 160, 1500)
    s.run(30)
    s.typed(REACTOR_LEVER, sim.ControllerNode).state = False
    s.run(1)
    reactor = s.typed(REACTOR, sim.ReactorNode)
    reactor.record = True
    s.run(30)
    if reactor.commands:
        return f"{len(reactor.commands)} commands reached the reactor, e.g. {reactor.commands[0]}"
    return None


def hold_manual_docked(label: str, seed: int) -> str | None:
    """Lever on manual, docked: the hold still keeps the reactor at 0; once the dock
    supply fails and the hold lets go, no automatic signal reaches the reactor."""
    s = _hold_sim(label, seed, lever=False)
    _dock(s, True, 1.0)
    s.run(20)
    reactor = s.typed(REACTOR, sim.ReactorNode)
    relay = s.typed(REACTOR_RELAY, sim.RelayNode)
    if reactor.target_fission > 0 or reactor.target_turbine > 0:
        return "docked on manual: reactor not held at 0"
    if relay.is_on:
        return "docked on manual: automatic control on"
    _dock(s, True, 0.0)
    s.run(10)
    reactor.record = True
    s.run(20)
    if relay.is_on or reactor.commands:
        return f"after release on manual: {len(reactor.commands)} commands"
    return None


# ---------------------------------------------------------------------------
# F3: weapons charge rate
# ---------------------------------------------------------------------------

CAPACITORS = (
    "supercapacitor@41,-258",
    "supercapacitor@41,-187",
    "supercapacitor@41,-329",
)
WEAPONS_LEVER = "lever@-574,-40"
TERMINAL = "terminal@-836,42"


def weapons_rate(label: str, seed: int, typed: str | None, expect: float) -> str | None:
    """Lever on (full rate), then off: the capacitors drop to `expect` kW/s."""
    s = sim.Simulator(netlist(label, CAPACITORS), seed=seed)
    lever = s.typed(WEAPONS_LEVER, sim.ControllerNode)
    lever.state = True
    s.run(2)
    if typed is not None:
        terminal = s.typed(TERMINAL, sim.TerminalNode)
        s.at_random_point(lambda sm: terminal.type_text(typed, sm))
        s.run(1)
    lever.state = False
    s.run(2)
    rates = [s.typed(k, sim.PowerContainerNode).recharge_speed for k in CAPACITORS]
    if any(abs(r - expect) > 1e-6 for r in rates):
        return f"recharge speeds {rates}, expected {expect}"
    return None


# ---------------------------------------------------------------------------
# F4, F5, F6: airlock
# ---------------------------------------------------------------------------

OUTER = "door@-460,352"
INNER = "door@-236,352"
PUMP = "smallpump@-356,197"
BUTTONS = ("button@-491,268", "button@-335,268", "button@-170,268", "button@-659,-33")
EMERGENCY_LEVER = "lever@-174,213"
EMERGENCY_RELAY = "relaycomponent@-160,399"
AIRLOCK_TARGETS = (OUTER, INNER, PUMP, EMERGENCY_RELAY)
CYCLE_S = 30.0
SETTLE_S = 11.0


def _airlock(label: str, seed: int) -> sim.Simulator:
    """An airlock simulator, idle (inner door open, dry)."""
    s = sim.Simulator(netlist(label, AIRLOCK_TARGETS), seed=seed)
    s.run(2)
    return s


def _parts(s: sim.Simulator) -> tuple[sim.DoorNode, sim.DoorNode, sim.HullState]:
    """Outer door, inner door and the airlock room."""
    pump = s.typed(PUMP, sim.PumpNode)
    assert pump.spec.hull_id is not None
    return (
        s.typed(OUTER, sim.DoorNode),
        s.typed(INNER, sim.DoorNode),
        s.hulls[pump.spec.hull_id],
    )


def _is_out(s: sim.Simulator) -> bool:
    """Flooded with the outer door open and the inner door shut."""
    outer, inner, room = _parts(s)
    return outer.open_state >= 1.0 and inner.open_state <= 0.0 and room.water >= 0.99


def _is_in(s: sim.Simulator) -> bool:
    """Dry with the inner door open and the outer door shut."""
    outer, inner, room = _parts(s)
    return inner.open_state >= 1.0 and outer.open_state <= 0.0 and room.water <= 0.01


def _press(s: sim.Simulator, button: str = BUTTONS[0]) -> None:
    """Press an airlock button at a seeded point in the next frame."""
    s.at_random_point(s.typed(button, sim.ControllerNode).press)


def _start(s: sim.Simulator, direction: str) -> None:
    """Begin a cycle "out" (from idle) or "back" (from out); "idle" does nothing."""
    if direction == "back":
        _press(s)
        s.run(25)
    if direction in ("out", "back"):
        _press(s)


def _full_cycle(s: sim.Simulator) -> str | None:
    """From idle, a press goes out and a second press comes back."""
    s.run(SETTLE_S)
    _press(s)
    if not s.run_until(CYCLE_S, _is_out):
        return "cycle out failed"
    s.run(SETTLE_S)
    _press(s)
    if not s.run_until(CYCLE_S, _is_in):
        return "cycle back failed"
    return None


def _reset(s: sim.Simulator) -> None:
    """Type 'Reset airlock' at a seeded point in the next frame."""
    terminal = s.typed(TERMINAL, sim.TerminalNode)
    s.at_random_point(lambda sm: terminal.type_text("Reset airlock", sm))


def _sweep(
    s: sim.Simulator,
    times: Sequence[float],
    branch: Callable[[sim.Simulator, float], str | None],
) -> str | None:
    """Run to each time in `times` (seconds from now) and test a fork there."""
    elapsed = 0.0
    for at_s in times:
        s.run(at_s - elapsed)
        elapsed = at_s
        result = branch(s.fork(), at_s)
        if result is not None:
            return f"at {at_s:g} s: {result}"
    return None


def _after_reset(s: sim.Simulator, twice: bool) -> str | None:
    """Reset (twice when asked): idle within 15 s, then a full cycle works."""
    _reset(s)
    if twice:
        s.run(0.5)
        _reset(s)
    if not s.run_until(15, _is_in):
        outer, inner, room = _parts(s)
        return (
            f"not idle after reset: outer {outer.open_state:.2f} inner "
            f"{inner.open_state:.2f} water {room.water:.2f}"
        )
    return _full_cycle(s)


def airlock_reset(
    label: str, seed: int, direction: str, times: tuple[float, ...], twice: bool
) -> str | None:
    """Reset at each of `times` seconds into a cycle ("idle": with no cycle)."""
    s = _airlock(label, seed)
    _start(s, direction)
    return _sweep(s, times, lambda fork, _t: _after_reset(fork, twice))


class _BothOpen:
    """Per-frame watcher of the longest time both doors were open together."""

    def __init__(self) -> None:
        """Start with no overlap seen."""
        self.current = 0.0
        self.longest = 0.0

    def __call__(self, s: sim.Simulator) -> None:
        """Extend or end the current overlap."""
        outer, inner, _ = _parts(s)
        if outer.open_state > 0.0 and inner.open_state > 0.0:
            self.current += sim.DT
        else:
            self.current = 0.0
        self.longest = max(self.longest, self.current)


def _door_move_s(s: sim.Simulator) -> float:
    """The longest time either airlock door takes to open or close."""
    outer, inner, _ = _parts(s)
    speeds = (
        outer.opening_speed,
        outer.closing_speed,
        inner.opening_speed,
        inner.closing_speed,
    )
    return 1.0 / min(speeds)


def _emergency(s: sim.Simulator) -> str | None:
    """Enter emergency, press six times, leave it: never both doors open longer
    than one door's move, and the airlock then cycles out and back."""
    watch = _BothOpen()
    s.on_frame.append(watch)
    lever = s.typed(EMERGENCY_LEVER, sim.ControllerNode)
    s.at_random_point(lever.press)
    for k in range(6):
        s.run(1.2 + 0.3 * k)
        _press(s, BUTTONS[k % len(BUTTONS)])
    s.run(3)
    limit = _door_move_s(s) + 2 * sim.DT
    if watch.longest > limit:
        return f"both doors open {watch.longest:.2f} s > {limit:.2f} s"
    s.at_random_point(lever.press)
    if not s.run_until(15, lambda sm: _is_in(sm) or _is_out(sm)):
        return "after emergency: airlock neither in nor out"
    if _is_out(s):
        s.run(SETTLE_S)
        _press(s)
        if not s.run_until(CYCLE_S, _is_in):
            return "after emergency: no way back in"
    result = _full_cycle(s)
    if watch.longest > limit:
        return f"both doors open {watch.longest:.2f} s > {limit:.2f} s"
    return None if result is None else f"after emergency: {result}"


def airlock_emergency(
    label: str, seed: int, direction: str, times: tuple[float, ...]
) -> str | None:
    """Emergency at each of `times` seconds into a cycle, or in an idle state
    ("idle": inner door open; "idle_out": outer door open)."""
    s = _airlock(label, seed)
    if direction == "idle_out":
        _press(s)
        s.run(25)
    else:
        _start(s, direction)
    return _sweep(s, times, lambda fork, _t: _emergency(fork))


def pump_failure(
    label: str, seed: int, condition: float, emergency: bool
) -> str | None:
    """A pump at `condition` % puts the airlock in emergency (relay#1998 on) or not;
    repairing it ends emergency."""
    s = _airlock(label, seed)
    pump = s.typed(PUMP, sim.PumpNode)
    relay = s.typed(EMERGENCY_RELAY, sim.RelayNode)
    pump.condition = condition
    s.run(1)
    if relay.is_on != emergency:
        return f"condition {condition}: emergency {relay.is_on}, expected {emergency}"
    pump.condition = 100.0
    s.run(1)
    if relay.is_on:
        return "emergency kept after repair"
    return None


def _reset_in_emergency(s: sim.Simulator) -> str | None:
    """Enter emergency, reset, leave it: never both doors open longer than one
    door's move, and after one more reset the airlock cycles out and back."""
    watch = _BothOpen()
    s.on_frame.append(watch)
    lever = s.typed(EMERGENCY_LEVER, sim.ControllerNode)
    s.at_random_point(lever.press)
    s.run(3)
    _reset(s)
    s.run(5)
    limit = _door_move_s(s) + 2 * sim.DT
    if watch.longest > limit:
        return f"both doors open {watch.longest:.2f} s > {limit:.2f} s"
    s.at_random_point(lever.press)
    s.run(3)
    result = _after_reset(s, False)
    return None if result is None else f"after emergency: {result}"


def airlock_reset_in_emergency(
    label: str, seed: int, direction: str, times: tuple[float, ...]
) -> str | None:
    """Emergency at each of `times` seconds into a cycle, with a reset during it."""
    s = _airlock(label, seed)
    _start(s, direction)
    return _sweep(s, times, lambda fork, _t: _reset_in_emergency(fork))


def _pump_breaks(s: sim.Simulator) -> str | None:
    """The pump breaks, the buttons still swap the doors, and after a repair and a
    reset the airlock cycles out and back."""
    watch = _BothOpen()
    s.on_frame.append(watch)
    pump = s.typed(PUMP, sim.PumpNode)
    pump.condition = 0.0
    s.run(8)
    outer, inner, _ = _parts(s)
    for _ in range(2):
        before = outer.is_open
        _press(s)
        s.run(8)
        if outer.is_open == before:
            return "broken pump: the button did not move the outer door"
        if outer.is_open == inner.is_open:
            return f"broken pump: both doors open={outer.is_open}"
    limit = _door_move_s(s) + 2 * sim.DT
    if watch.longest > limit:
        return f"both doors open {watch.longest:.2f} s > {limit:.2f} s"
    pump.condition = 100.0
    s.run(3)
    result = _after_reset(s, False)
    return None if result is None else f"after repair: {result}"


def pump_breaks_mid_cycle(
    label: str, seed: int, direction: str, times: tuple[float, ...]
) -> str | None:
    """The pump breaks at each of `times` seconds into a cycle."""
    s = _airlock(label, seed)
    _start(s, direction)
    return _sweep(s, times, lambda fork, _t: _pump_breaks(fork))


# ---------------------------------------------------------------------------
# F7: lower hatch
# ---------------------------------------------------------------------------

LOWER_HATCH = "hatch@912,-399"
LOWER_DOCK = "dockinghatch@912,-381"
NAV = "navterminal@-1019,97"
HATCH_SWITCH = "switch@1008,-266"


def _hatch_sim(label: str, seed: int, switch: bool) -> sim.Simulator:
    """Docked at the lower port for 5 s with switch#2528 set."""
    s = sim.Simulator(netlist(label, (LOWER_HATCH, LOWER_DOCK)), seed=seed)
    s.typed(HATCH_SWITCH, sim.ControllerNode).state = switch
    s.typed(LOWER_DOCK, sim.DockingPortNode).docked = True
    s.run(5)
    return s


def lower_hatch_undock(label: str, seed: int) -> str | None:
    """Switch on, docked: pressing dock closes the hatch before the dock opens and
    it stays shut; docking again opens it."""
    s = _hatch_sim(label, seed, True)
    hatch = s.typed(LOWER_HATCH, sim.DoorNode)
    dock = s.typed(LOWER_DOCK, sim.DockingPortNode)
    nav = s.typed(NAV, sim.SteeringNode)
    if not hatch.is_open:
        return "hatch not open while docked"
    pressed = s.total_time
    s.at_random_point(nav.press_docking)
    undocked_at = None
    for _ in range(10 * sim.FPS):
        s.step()
        if undocked_at is None and not dock.docked:
            undocked_at = s.total_time
    if undocked_at is None:
        return "dock never opened"
    after = [(t, pin, v) for t, pin, v in hatch.set_log if t >= pressed]
    closes = [
        i for i, (_t, pin, v) in enumerate(after) if pin == "set_state" and v == "0"
    ]
    if not closes or after[closes[0]][0] >= undocked_at:
        first = after[closes[0]][0] if closes else None
        return f"hatch set_state 0 at {first}, dock opened at {undocked_at:.2f}"
    reopen = [e for e in after[closes[0] :] if e[2] != "0"]
    if reopen or hatch.is_open:
        return f"hatch reopened: {reopen[:1]}"
    s.at_random_point(nav.press_docking)
    if not s.run_until(5, lambda sm: hatch.open_state >= 1.0):
        return "hatch did not open after docking again"
    return None


def lower_hatch_switch_off(label: str, seed: int) -> str | None:
    """Switch off, docked: the hatch stays closed."""
    s = _hatch_sim(label, seed, False)
    hatch = s.typed(LOWER_HATCH, sim.DoorNode)
    s.run(5)
    return "hatch opened with the switch off" if hatch.open_state > 0 else None


# ---------------------------------------------------------------------------
# F8: alarms
# ---------------------------------------------------------------------------

FLOOD_END = "orcomponent@-1104,-128"
PRESSURE_END = "orcomponent@513,-440"


def alarm_room(label: str, seed: int, hull_id: int, kind: str) -> str | None:
    """Water (`kind` "flood") or lethal pressure in one room raises that alarm."""
    end = FLOOD_END if kind == "flood" else PRESSURE_END
    s = sim.Simulator(netlist(label, (FLOOD_END, PRESSURE_END)), seed=seed)
    gate = s.typed(end, sim.BooleanNode)
    s.run(2)
    if gate.last_output != gate.false_output:
        return f"{kind} alarm on while dry"
    room = s.hulls[hull_id]
    if kind == "flood":
        room.water = 1.0
    else:
        room.lethal_pressure = 100.0
    s.run(2)
    if gate.last_output != gate.output:
        return f"hull {hull_id} {room.spec.name}: no {kind} alarm"
    return None


# ---------------------------------------------------------------------------
# F9: motion sensors
# ---------------------------------------------------------------------------


def sensor_doors(net: sim.Netlist) -> list[tuple[str, str]]:
    """Pairs (sensor key, door key) wired sensor -> not -> and -> door.set_state."""
    by_id = {spec.item_id: spec for spec in net.specs}
    pairs: list[tuple[str, str]] = []
    for spec in net.specs:
        if spec.comp_tag != "MotionSensor":
            continue
        for not_id, _ in net.connections.get((spec.item_id, "state_out"), ()):
            if by_id[not_id].comp_tag != "NotComponent":
                continue
            for and_id, _ in net.connections.get((not_id, "signal_out"), ()):
                if by_id[and_id].comp_tag != "AndComponent":
                    continue
                for door_id, pin in net.connections.get((and_id, "signal_out"), ()):
                    if by_id[door_id].comp_tag == "Door" and pin == "set_state":
                        pairs.append((spec.key, by_id[door_id].key))
    return pairs


def corpse_at_door(label: str, seed: int, sensor: str, door: str) -> str | None:
    """Someone walks through, then only a moving corpse stays: the door closes."""
    s = sim.Simulator(netlist(label, (door,)), seed=seed)
    node = s.typed(sensor, sim.MotionSensorNode)
    gate = s.typed(door, sim.DoorNode)
    gate.is_open = True
    node.characters = [sim.Character(alive=True), sim.Character(alive=False)]
    s.run(2)
    node.characters = [sim.Character(alive=False)]
    s.run(12)
    return f"{door} still open with a corpse at {sensor}" if gate.is_open else None


def params(*values: Sequence[object]) -> list[tuple[object, ...]]:
    """Cartesian product of parameter lists, as tuples."""
    out: list[tuple[object, ...]] = [()]
    for options in values:
        out = [prev + (opt,) for prev in out for opt in options]
    return out
