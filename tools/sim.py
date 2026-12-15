"""Frame-by-frame (60 fps) wiring and power simulator for The Plague Rat.

Component semantics are implemented directly from Barotrauma's shared source
(game version 1.15.38.1), with file:line citations in comments. The netlist is
always extracted from the submarine XML rather than hand-coded.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
import math
import random
import xml.etree.ElementTree as ET

from tools import circuitbox

FPS = 60
DT = 1.0 / FPS
MAX_SIGNAL_DEPTH = 32

_SEED_KEYS = frozenset({
    "reactor1@-309,-31",
    "dockinghatch@64,481",
    "switch@-112,-57",
    "relaycomponent@896,152",
    "relaycomponent@-335,56",
    "shuttlebattery@224,568",
})

_SIM_COMP_TAGS = (
    "Reactor",
    "PowerContainer",
    "DockingPort",
    "RelayComponent",
    "Controller",
    "XorComponent",
    "AndComponent",
    "OrComponent",
    "NotComponent",
    "SignalCheckComponent",
    "GreaterComponent",
    "MemoryComponent",
    "OscillatorComponent",
    "AdderComponent",
    "SubtractComponent",
    "MultiplyComponent",
    "DivideComponent",
)


def _parse_float(value: str) -> tuple[bool, float]:
    """Parse a Barotrauma invariant-culture float; return `(ok, 0.0)` on failure."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return (False, 0.0)
    if not math.isfinite(parsed):
        return (False, 0.0)
    return (True, parsed)


def _clamp(val: float, lo: float, hi: float) -> float:
    """Clamp `val` to `[lo, hi]`."""
    return max(lo, min(hi, val))


def _round_half_away(val: float) -> int:
    """Match C# `Math.Round` / integer rounding used on Barotrauma outputs."""
    return int(math.floor(val + 0.5)) if val >= 0 else int(math.ceil(val - 0.5))


def _round_towards_closest(value: float, step: float) -> float:
    """Round `value` to the nearest multiple of `step` (PowerContainer.cs:105)."""
    if step <= 0.0:
        return value
    return round(value / step) * step


def _format_float(value: float) -> str:
    """Format a float like C# `ToString("G", CultureInfo.InvariantCulture)`."""
    if abs(value) < 1e-12:
        value = 0.0
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.7g}"


def _item_key(elem: ET.Element) -> str:
    """Return canonical `identifier@x,y` key for an XML `<Item>`."""
    idf = elem.get("identifier") or ""
    parts = [int(float(v)) for v in (elem.get("rect") or "0,0,0,0").split(",")]
    return f"{idf}@{parts[0]},{parts[1]}"


@dataclass(frozen=True)
class NodeSpec:
    """Immutable component specification extracted from submarine XML."""

    item_id: int
    identifier: str
    key: str
    comp_tag: str
    attrs: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Netlist:
    """Extracted signal netlist ready to instantiate across many RNG seeds."""

    specs: tuple[NodeSpec, ...]
    connections: dict[tuple[int, str], tuple[tuple[int, str], ...]]
    backup_battery_specs: tuple[NodeSpec, ...] = ()


def extract_netlist(xml_text: str) -> Netlist:
    """Extract the simulated component netlist directly from submarine XML text.

    Args:
        xml_text: Decompressed submarine XML text.

    Returns:
        `Netlist` containing all components and signal wires in the power/reactor/
        shore/backup-battery connected subgraph, plus the backup batteries wired
        to the backup battery relay's `power_in`.
    """
    root = ET.fromstring(xml_text.lstrip("\ufeff"))
    by_id: dict[int, ET.Element] = {}
    key_of: dict[int, str] = {}
    item_order: list[int] = []

    for elem in root:
        if elem.tag != "Item":
            continue
        raw_id = elem.get("ID")
        if raw_id is None:
            continue
        iid = int(raw_id)
        by_id[iid] = elem
        key_of[iid] = _item_key(elem)
        item_order.append(iid)

    flat = circuitbox.flatten_graph(root)

    # Build undirected signal adjacency (excluding junctionbox buses to unrelated lights/alarms).
    adj: dict[int, set[int]] = {}
    edges: list[tuple[int, str, int, str]] = []
    seen_undirected: set[tuple[tuple[int, str], tuple[int, str]]] = set()
    for id_a, pin_a, id_b, pin_b in flat.signal_edges:
        if id_a not in by_id or id_b not in by_id:
            continue
        if by_id[id_a].get("identifier") == "junctionbox" or by_id[id_b].get("identifier") == "junctionbox":
            continue
        ep_a = (id_a, pin_a)
        ep_b = (id_b, pin_b)
        pair = (ep_a, ep_b) if ep_a <= ep_b else (ep_b, ep_a)
        if pair in seen_undirected:
            continue
        seen_undirected.add(pair)
        adj.setdefault(id_a, set()).add(id_b)
        adj.setdefault(id_b, set()).add(id_a)
        edges.append((id_a, pin_a, id_b, pin_b))

    # Keep the connected component touching the core reactor/shore/backup/stealth items.
    reachable: set[int] = set()
    stack = [iid for iid, k in key_of.items() if k in _SEED_KEYS]
    while stack:
        cur = stack.pop()
        if cur in reachable:
            continue
        reachable.add(cur)
        for nxt in adj.get(cur, ()):
            if nxt not in reachable:
                stack.append(nxt)

    # Preserve exact XML document order (Item.cs:1574; MapEntity.cs UpdateAll).
    specs: list[NodeSpec] = []
    included_ids: set[int] = set()
    for iid in item_order:
        if iid not in reachable:
            continue
        elem = by_id[iid]
        idf = elem.get("identifier") or ""
        for tag in _SIM_COMP_TAGS:
            comp = elem.find(tag)
            if comp is not None:
                specs.append(
                    NodeSpec(
                        item_id=iid,
                        identifier=idf,
                        key=key_of[iid],
                        comp_tag=tag,
                        attrs=tuple(sorted(comp.attrib.items())),
                    )
                )
                included_ids.add(iid)
                break

    # Discover backup batteries wired into the backup battery relay's `power_in`.
    backup_relay_ids = {
        iid for iid, k in key_of.items() if k == "relaycomponent@-335,56"
    }
    backup_batt_ids: set[int] = set()
    for (id_a, pin_a), (id_b, pin_b) in flat.power_edges:
        if id_a in backup_relay_ids and pin_a == "power_in" and pin_b == "power_out":
            backup_batt_ids.add(id_b)
        elif id_b in backup_relay_ids and pin_b == "power_in" and pin_a == "power_out":
            backup_batt_ids.add(id_a)

    backup_battery_specs: list[NodeSpec] = []
    for iid in sorted(backup_batt_ids):
        elem = by_id[iid]
        comp = elem.find("PowerContainer")
        if comp is not None:
            backup_battery_specs.append(
                NodeSpec(
                    item_id=iid,
                    identifier=elem.get("identifier") or "",
                    key=key_of[iid],
                    comp_tag="PowerContainer",
                    attrs=tuple(sorted(comp.attrib.items())),
                )
            )

    conn_lists: dict[tuple[int, str], list[tuple[int, str]]] = {}
    for id_a, pin_a, id_b, pin_b in edges:
        if id_a in included_ids and id_b in included_ids:
            conn_lists.setdefault((id_a, pin_a), []).append((id_b, pin_b))
            conn_lists.setdefault((id_b, pin_b), []).append((id_a, pin_a))

    connections = {k: tuple(v) for k, v in conn_lists.items()}
    return Netlist(
        specs=tuple(specs),
        connections=connections,
        backup_battery_specs=tuple(backup_battery_specs),
    )


class ComponentNode:
    """Base class for simulated Barotrauma item components."""

    has_update = True

    def __init__(self, item_id: int, identifier: str, key: str) -> None:
        """Initialise common node metadata."""
        self.item_id = item_id
        self.identifier = identifier
        self.key = key
        self.is_active = True

    def update(self, dt: float, sim: Simulator) -> None:
        """Advance one simulation frame (`dt` seconds)."""

    def receive_signal(self, pin: str, value: str, sim: Simulator) -> None:
        """Handle an incoming signal on `pin`."""


class MemoryNode(ComponentNode):
    """MemoryComponent (MemoryComponent.cs:44-77)."""

    def __init__(self, item_id: int, identifier: str, key: str, attrs: dict[str, str]) -> None:
        """Initialise memory value and writeability from XML."""
        super().__init__(item_id, identifier, key)
        self.value = attrs.get("Value", "")
        self.writeable = attrs.get("Writeable", "True").lower() == "true"

    def update(self, dt: float, sim: Simulator) -> None:
        """Continuously emit stored Value every frame (MemoryComponent.cs:50-53)."""
        sim.send_signal(self.item_id, "signal_out", self.value)

    def receive_signal(self, pin: str, value: str, sim: Simulator) -> None:
        """Store incoming signal if writeable, or lock/unlock (MemoryComponent.cs:57-77)."""
        if pin == "signal_in":
            if self.writeable:
                self.value = value
        elif pin in ("signal_store", "lock_state"):
            self.writeable = value == "1"


class OscillatorNode(ComponentNode):
    """OscillatorComponent (OscillatorComponent.cs:50-113)."""

    def __init__(self, item_id: int, identifier: str, key: str, attrs: dict[str, str]) -> None:
        """Initialise wave type and frequency from XML."""
        super().__init__(item_id, identifier, key)
        self.output_type = attrs.get("OutputType", "Pulse")
        _, freq = _parse_float(attrs.get("Frequency", "1"))
        self.frequency = _clamp(freq, 0.0, 240.0)
        self.phase = 0.0

    def update(self, dt: float, sim: Simulator) -> None:
        """Advance oscillator phase and emit pulses/waves (OscillatorComponent.cs:56-89)."""
        if self.output_type == "Pulse":
            if self.frequency <= 0.0:
                return
            self.phase += dt
            interval = 1.0 / self.frequency
            while self.phase >= interval:
                sim.send_signal(self.item_id, "signal_out", "1")
                self.phase -= interval
        elif self.output_type == "Square":
            self.phase = (self.phase + dt * self.frequency) % 1.0
            sim.send_signal(self.item_id, "signal_out", "0" if self.phase < 0.5 else "1")

    def receive_signal(self, pin: str, value: str, sim: Simulator) -> None:
        """Update frequency or wave type (OscillatorComponent.cs:91-113)."""
        if pin in ("set_frequency", "frequency_in"):
            ok, new_freq = _parse_float(value)
            if ok:
                self.frequency = _clamp(new_freq, 0.0, 240.0)
        elif pin in ("set_outputtype", "set_wavetype"):
            self.output_type = value


class BooleanOperatorNode(ComponentNode):
    """And/Or/XorComponent (BooleanOperatorComponent.cs:77-135)."""

    def __init__(
        self,
        item_id: int,
        identifier: str,
        key: str,
        attrs: dict[str, str],
        op: str,
    ) -> None:
        """Initialise boolean gate attributes and freshness timers."""
        super().__init__(item_id, identifier, key)
        self.op = op
        _, tf = _parse_float(attrs.get("TimeFrame", "0"))
        self.time_frame = max(0.0, tf)
        self.output = attrs.get("Output", "1")
        self.false_output = attrs.get("FalseOutput", "0")
        # BooleanOperatorComponent.cs:80
        init_age = max(self.time_frame * 2.0, 0.1)
        self.time_since_received = [init_age, init_age]
        self.last_output = ""

    def _eval(self, num_true: int) -> bool:
        """Evaluate gate truth table (AndComponent.cs:8, XorComponent.cs:8)."""
        if self.op == "and":
            return num_true >= 2
        if self.op == "xor":
            return num_true == 1
        return num_true >= 1

    def update(self, dt: float, sim: Simulator) -> None:
        """Count fresh non-zero inputs and emit Output/FalseOutput (BooleanOperatorComponent.cs:86-110)."""
        received = 0
        all_timed_out = True
        for i in range(2):
            if self.time_since_received[i] <= self.time_frame:
                all_timed_out = False
                received += 1
            self.time_since_received[i] += dt
        state = self._eval(received)
        sig_out = self.output if state else self.false_output
        self.last_output = sig_out
        if not sig_out:
            if not state and all_timed_out:
                self.is_active = False
            return
        sim.send_signal(self.item_id, "signal_out", sig_out)

    def receive_signal(self, pin: str, value: str, sim: Simulator) -> None:
        """Ignore '0' inputs; mark non-zero input fresh (BooleanOperatorComponent.cs:112-135)."""
        if pin == "signal_in1":
            if value == "0":
                return
            self.time_since_received[0] = 0.0
            self.is_active = True
        elif pin == "signal_in2":
            if value == "0":
                return
            self.time_since_received[1] = 0.0
            self.is_active = True
        elif pin == "set_output":
            self.output = value
        elif pin == "set_falseoutput":
            self.false_output = value


class ArithmeticNode(ComponentNode):
    """Adder/Subtract/Multiply/DivideComponent (ArithmeticComponent.cs:52-99)."""

    def __init__(
        self,
        item_id: int,
        identifier: str,
        key: str,
        attrs: dict[str, str],
        op: str,
    ) -> None:
        """Initialise arithmetic operator, clamps, and freshness timers."""
        super().__init__(item_id, identifier, key)
        self.op = op
        _, tf = _parse_float(attrs.get("TimeFrame", "0"))
        self.time_frame = max(0.0, tf)
        _, cmin = _parse_float(attrs.get("ClampMin", "-999999"))
        _, cmax = _parse_float(attrs.get("ClampMax", "999999"))
        self.clamp_min = cmin
        self.clamp_max = cmax
        # ArithmeticComponent.cs:55-56
        init_age = max(self.time_frame * 2.0, 0.1)
        self.time_since_received = [init_age, init_age]
        self.received_signal = [0.0, 0.0]
        self.is_active = False
        self.last_output: float | None = None

    def _calculate(self, s1: float, s2: float) -> float:
        """Perform the binary operation (Adder/Subtract/Multiply/DivideComponent.cs:12-16)."""
        if self.op == "add":
            return s1 + s2
        if self.op == "sub":
            return s1 - s2
        if self.op == "mul":
            return s1 * s2
        if abs(s2) < 1e-6:
            return math.nan
        return s1 / s2

    def update(self, dt: float, sim: Simulator) -> None:
        """Emit clamped result only when both inputs are fresh (ArithmeticComponent.cs:59-78)."""
        deactivate = True
        early_return = False
        for i in range(2):
            stale = self.time_since_received[i] > self.time_frame
            deactivate = deactivate and stale
            early_return = early_return or stale
            self.time_since_received[i] += dt
        self.is_active = not deactivate
        if early_return:
            return
        raw = self._calculate(self.received_signal[0], self.received_signal[1])
        if math.isfinite(raw):
            clamped = _clamp(raw, self.clamp_min, self.clamp_max)
            self.last_output = clamped
            sim.send_signal(self.item_id, "signal_out", _format_float(clamped))

    def receive_signal(self, pin: str, value: str, sim: Simulator) -> None:
        """Parse float (unparsable -> 0.0) and mark input fresh (ArithmeticComponent.cs:82-99)."""
        if pin == "signal_in1":
            _, parsed = _parse_float(value)
            self.received_signal[0] = parsed
            self.time_since_received[0] = 0.0
            self.is_active = True
        elif pin == "signal_in2":
            _, parsed = _parse_float(value)
            self.received_signal[1] = parsed
            self.time_since_received[1] = 0.0
            self.is_active = True


class GreaterNode(ComponentNode):
    """GreaterComponent (GreaterComponent.cs:38-97, EqualsComponent.cs:92-98)."""

    def __init__(self, item_id: int, identifier: str, key: str, attrs: dict[str, str]) -> None:
        """Initialise greater-than comparator from XML."""
        super().__init__(item_id, identifier, key)
        _, tf = _parse_float(attrs.get("TimeFrame", "0"))
        self.time_frame = max(0.0, tf)
        self.output = attrs.get("Output", "1")
        self.false_output = attrs.get("FalseOutput", "0")
        self.value1_str = attrs.get("Value1", "")
        self.value2_str = attrs.get("Value2", "")
        _, self.fixed1 = _parse_float(self.value1_str)
        _, self.fixed2 = _parse_float(self.value2_str)
        init_age = max(self.time_frame * 2.0, 0.1)
        self.time_since_received = [init_age, init_age]
        self.received_values = [0.0, 0.0]

    def update(self, dt: float, sim: Simulator) -> None:
        """Compare inputs and emit Output if value1 > value2 (GreaterComponent.cs:38-79)."""
        v1 = self.received_values[0]
        v2 = self.received_values[1]
        send_output = False
        for i in range(2):
            if self.time_since_received[i] <= self.time_frame:
                send_output = True
            else:
                if i == 0 and self.value1_str:
                    v1 = self.fixed1
                    send_output = True
                elif i == 1 and self.value2_str:
                    v2 = self.fixed2
                    send_output = True
            self.time_since_received[i] += dt
        if send_output:
            sig_out = self.output if v1 > v2 else self.false_output
            if sig_out:
                sim.send_signal(self.item_id, "signal_out", sig_out)

    def receive_signal(self, pin: str, value: str, sim: Simulator) -> None:
        """Parse float input (unparsable -> 0.0) (GreaterComponent.cs:81-97)."""
        if pin == "signal_in1":
            _, parsed = _parse_float(value)
            self.received_values[0] = parsed
            self.time_since_received[0] = 0.0
        elif pin == "signal_in2":
            _, parsed = _parse_float(value)
            self.received_values[1] = parsed
            self.time_since_received[1] = 0.0
        elif pin == "set_output":
            self.output = value
        elif pin == "set_falseoutput":
            self.false_output = value


class NotNode(ComponentNode):
    """NotComponent (NotComponent.cs:7-39)."""

    def __init__(self, item_id: int, identifier: str, key: str, attrs: dict[str, str]) -> None:
        """Initialise NOT gate from XML."""
        super().__init__(item_id, identifier, key)
        self.continuous_output = attrs.get("ContinuousOutput", "False").lower() == "true"
        self.is_active = self.continuous_output
        self.has_update = self.continuous_output
        self.signal_received = False

    def update(self, dt: float, sim: Simulator) -> None:
        """Emit '1' when ContinuousOutput is true and no input arrived (NotComponent.cs:20-28)."""
        if not self.continuous_output:
            return
        if not self.signal_received:
            sim.send_signal(self.item_id, "signal_out", "1")
        self.signal_received = False

    def receive_signal(self, pin: str, value: str, sim: Simulator) -> None:
        """Invert signal immediately on receipt (NotComponent.cs:30-38)."""
        if pin != "signal_in":
            return
        out = "1" if value in ("0", "") else "0"
        self.signal_received = True
        sim.send_signal(self.item_id, "signal_out", out)


class SignalCheckNode(ComponentNode):
    """SignalCheckComponent (SignalCheckComponent.cs:54-80)."""

    has_update = False

    def __init__(self, item_id: int, identifier: str, key: str, attrs: dict[str, str]) -> None:
        """Initialise target signal and outputs from XML."""
        super().__init__(item_id, identifier, key)
        self.output = attrs.get("Output", "1")
        self.false_output = attrs.get("FalseOutput", "0")
        self.target_signal = attrs.get("TargetSignal", "")
        self.is_active = False

    def receive_signal(self, pin: str, value: str, sim: Simulator) -> None:
        """Compare against TargetSignal and immediately emit Output/FalseOutput (SignalCheckComponent.cs:59-79)."""
        if pin == "signal_in":
            out = self.output if value == self.target_signal else self.false_output
            if out:
                sim.send_signal(self.item_id, "signal_out", out)
        elif pin == "set_output":
            self.output = value
        elif pin == "set_falseoutput":
            self.false_output = value
        elif pin == "set_targetsignal":
            self.target_signal = value


class RelayNode(ComponentNode):
    """RelayComponent signal behaviour (RelayComponent.cs:34-43, 127-134, 338-356)."""

    _SIGNAL_PAIRS = {
        "signal_in": "signal_out",
        "signal_in1": "signal_out1",
        "signal_in2": "signal_out2",
        "signal_in3": "signal_out3",
        "signal_in4": "signal_out4",
        "signal_in5": "signal_out5",
    }

    def __init__(self, item_id: int, identifier: str, key: str, attrs: dict[str, str]) -> None:
        """Initialise relay state from XML."""
        super().__init__(item_id, identifier, key)
        self.is_on = attrs.get("IsOn", "True").lower() == "true"
        _, mp = _parse_float(attrs.get("MaxPower", "1000"))
        self.max_power = max(0.0, mp)
        self.set_state_log: list[str] = []

    def update(self, dt: float, sim: Simulator) -> None:
        """Emit current IsOn state on state_out every frame (RelayComponent.cs:131)."""
        sim.send_signal(self.item_id, "state_out", "1" if self.is_on else "0")

    def receive_signal(self, pin: str, value: str, sim: Simulator) -> None:
        """Pass signals when IsOn, or update state via toggle/set_state (RelayComponent.cs:338-356)."""
        out_pin = self._SIGNAL_PAIRS.get(pin)
        if out_pin is not None:
            if self.is_on:
                sim.send_signal(self.item_id, out_pin, value)
        elif pin == "toggle":
            if value != "0":
                self.is_on = not self.is_on
        elif pin == "set_state":
            self.set_state_log.append(value)
            self.is_on = value != "0"


class ControllerNode(ComponentNode):
    """Controller switch/lever (Controller.cs:96-147, 348-353)."""

    def __init__(self, item_id: int, identifier: str, key: str, attrs: dict[str, str]) -> None:
        """Initialise toggle state and output strings from XML."""
        super().__init__(item_id, identifier, key)
        self.is_toggle = attrs.get("IsToggle", "False").lower() == "true"
        self.state = attrs.get("State", "False").lower() == "true"
        self.output = attrs.get("Output", "1")
        self.false_output = attrs.get("FalseOutput", "0")
        self.has_update = self.is_toggle
        self.is_active = self.is_toggle

    def update(self, dt: float, sim: Simulator) -> None:
        """Continuously emit Output/FalseOutput when IsToggle is True (Controller.cs:348-353)."""
        if not self.is_toggle:
            return
        sig = self.output if self.state else self.false_output
        if sig:
            sim.send_signal(self.item_id, "signal_out", sig)


class DockingPortNode(ComponentNode):
    """DockingPort state_out emitter (DockingPort.cs:1117, 1176)."""

    def __init__(self, item_id: int, identifier: str, key: str) -> None:
        """Initialise undocked state."""
        super().__init__(item_id, identifier, key)
        self.docked = False

    def update(self, dt: float, sim: Simulator) -> None:
        """Emit '1' when docked and '0' when undocked (DockingPort.cs:1117, 1176)."""
        sim.send_signal(self.item_id, "state_out", "1" if self.docked else "0")


class PowerContainerNode(ComponentNode):
    """PowerContainer (PowerContainer.cs:64-122, 161-312, 375-400)."""

    def __init__(self, item_id: int, identifier: str, key: str, attrs: dict[str, str]) -> None:
        """Initialise battery parameters from XML."""
        super().__init__(item_id, identifier, key)
        _, self.max_output = _parse_float(attrs.get("MaxOutPut", "10"))
        _, cap = _parse_float(attrs.get("Capacity", "10"))
        self.capacity = max(cap, 1.0)
        _, ch = _parse_float(attrs.get("Charge", "0"))
        self.charge = _clamp(ch, 0.0, self.capacity)
        self.prev_charge = self.charge
        _, mrs = _parse_float(attrs.get("MaxRechargeSpeed", "10"))
        self.max_recharge_speed = max(mrs, 1.0)
        _, rs = _parse_float(attrs.get("RechargeSpeed", "0"))
        self.recharge_speed = _clamp(rs, 0.0, self.max_recharge_speed)
        self.exponential = attrs.get("ExponentialRechargeSpeed", "False").lower() == "true"
        _, eff = _parse_float(attrs.get("Efficiency", "0.95"))
        self.efficiency = _clamp(eff, 0.0, 1.0)
        self.output_disabled = False
        self.curr_power_output = 0.0
        self.curr_power_consumption = 0.0

    def update(self, dt: float, sim: Simulator) -> None:
        """Emit charge and output signals each frame (PowerContainer.cs:192-196)."""
        sim.send_signal(self.item_id, "power_value_out", str(_round_half_away(self.curr_power_output)))
        sim.send_signal(self.item_id, "charge", str(_round_half_away(self.charge)))
        charge_pct = _round_half_away(self.charge / self.capacity * 100.0)
        sim.send_signal(self.item_id, "charge_%", str(charge_pct))
        rate_pct = _round_half_away(self.recharge_speed / self.max_recharge_speed * 100.0)
        sim.send_signal(self.item_id, "charge_rate", str(rate_pct))

    def receive_signal(self, pin: str, value: str, sim: Simulator) -> None:
        """Handle disable_output and set_rate (PowerContainer.cs:375-400)."""
        if pin == "disable_output":
            self.output_disabled = value != "0"
        elif pin == "set_rate":
            # PowerContainer.cs:384-389: ignores unparsable values.
            ok, temp_speed = _parse_float(value)
            if not ok:
                return
            rate = _clamp(temp_speed / 100.0, 0.0, 1.0)
            raw_speed = _clamp(rate * self.max_recharge_speed, 0.0, self.max_recharge_speed)
            # PowerContainer.cs:105: rounds to nearest 10% of MaxRechargeSpeed.
            step = max(self.max_recharge_speed * 0.1, 1.0)
            self.recharge_speed = _clamp(_round_towards_closest(raw_speed, step), 0.0, self.max_recharge_speed)

    def get_input_draw(self) -> float:
        """Compute power drawn on power_in (PowerContainer.cs:205-232)."""
        if self.charge >= self.capacity:
            self.charge = self.capacity
            self.curr_power_consumption = 0.0
            return 0.0
        missing = self.capacity - self.charge
        target = self.recharge_speed
        if self.exponential:
            target = ((self.recharge_speed / self.max_recharge_speed) ** 2) * self.max_recharge_speed
        if missing < 1.0:
            target *= missing
        self.curr_power_consumption = _clamp(target, 0.0, self.max_recharge_speed)
        return self.curr_power_consumption

    def max_power_out(self, dt: float) -> float:
        """Compute maximum instantaneous output on power_out (PowerContainer.cs:249-268)."""
        if self.output_disabled:
            return 0.0
        charge_ratio = self.prev_charge / self.capacity
        if charge_ratio < 0.1:
            max_out = max(charge_ratio * 10.0, 0.0) * self.max_output
        else:
            max_out = self.max_output
        return min(max_out, self.prev_charge * 60.0 / dt)

    def resolve_group_power(
        self,
        share_ratio: float,
        max_out: float,
        input_voltage: float,
        dt: float,
    ) -> tuple[float, float]:
        """Resolve one power grid tick within a shared PowerSourceGroup (PowerContainer.cs:283-312).

        Args:
            share_ratio: Clamped `(load - higher_priority_power) / group_max_out` in `[0, 1]`.
            max_out: This battery's capped maximum power output for this tick.
            input_voltage: Voltage available on `power_in` (1.0 live outpost, 0.0 dead/undocked).
            dt: Frame time step in seconds.

        Returns:
            Tuple `(power_supplied, input_draw)` in kW.
        """
        in_draw = self.get_input_draw()
        self.curr_power_output = _clamp(share_ratio, 0.0, 1.0) * max_out if max_out > 0.0 else 0.0

        # PowerContainer.cs:304 & 309: charge in and discharge out.
        self.charge = _clamp(
            self.charge + (in_draw * input_voltage) / 60.0 * dt * self.efficiency,
            0.0,
            self.capacity,
        )
        self.charge = _clamp(
            self.charge - (self.curr_power_output / 60.0) * dt,
            0.0,
            self.capacity,
        )
        self.prev_charge = self.charge
        return (self.curr_power_output, in_draw if input_voltage > 0.0 else 0.0)

    def resolve_power(
        self,
        load_remaining: float,
        input_voltage: float,
        dt: float,
    ) -> tuple[float, float]:
        """Resolve one power grid tick for a single battery (PowerContainer.cs:283-312).

        Args:
            load_remaining: Unmet load after higher-priority sources (Reactor).
            input_voltage: Voltage available on `power_in` (1.0 live outpost, 0.0 dead/undocked).
            dt: Frame time step in seconds.

        Returns:
            Tuple `(power_supplied, input_draw)` in kW.
        """
        max_out = self.max_power_out(dt)
        share_ratio = _clamp(load_remaining / max_out, 0.0, 1.0) if (max_out > 0.0 and load_remaining > 0.0) else 0.0
        return self.resolve_group_power(share_ratio, max_out, input_voltage, dt)


class ReactorNode(ComponentNode):
    """ReactorBase + Reactor (ReactorBase.cs:17-343, Reactor.cs:161-257, 414-436)."""

    SIGNAL_ADJUST_SPEED = 5.0  # ReactorBase.cs:17

    def __init__(self, item_id: int, identifier: str, key: str, attrs: dict[str, str]) -> None:
        """Initialise reactor parameters from XML."""
        super().__init__(item_id, identifier, key)
        _, self.max_power_output = _parse_float(attrs.get("MaxPowerOutput", "10000"))
        self.power_on = True
        self.broken = False
        self.available_fuel = 80.0  # Standard uranium fuel rod (reactor.xml:120)
        self.fission_rate = 0.0
        self.turbine_output = 0.0
        self.target_fission_rate = 0.0
        self.target_turbine_output = 0.0
        self.temperature = 0.0
        self.load = 0.0
        self.curr_power_output = 0.0
        self.signal_target_fission: float | None = None
        self.signal_target_turbine: float | None = None
        self.last_fission_sig_time = -10.0
        self.last_turbine_sig_time = -10.0
        self.last_commanded_turbine: float | None = None
        self.last_commanded_fission: float | None = None

    def set_steady_state(self, load_kw: float, fuel: float = 80.0) -> None:
        """Initialise the reactor at steady state for `load_kw`."""
        self.power_on = True
        self.broken = False
        self.available_fuel = fuel
        self.load = load_kw
        turbine = _clamp(load_kw / (self.max_power_output / 100.0), 0.0, 100.0)
        fission = _clamp(turbine * 75.0 / fuel, 0.0, 100.0) if fuel > 0.0 else 0.0
        self.target_turbine_output = turbine
        self.turbine_output = turbine
        self.target_fission_rate = fission
        self.fission_rate = fission
        self.temperature = 0.5 * turbine
        self.curr_power_output = load_kw

    def set_dead(self) -> None:
        """Put reactor into powered-off / zero-output dead state (still intact)."""
        self.power_on = False
        self.broken = False
        self.available_fuel = 0.0
        self.target_fission_rate = 0.0
        self.target_turbine_output = 0.0
        self.fission_rate = 0.0
        self.turbine_output = 0.0
        self.temperature = 0.0
        self.curr_power_output = 0.0

    def set_broken(self) -> None:
        """Put reactor into condition-0 broken state (Item.cs:2939-2941, Reactor.cs:372-378)."""
        self.broken = True
        self.power_on = False
        self.target_fission_rate = 0.0
        self.target_turbine_output = 0.0
        self.fission_rate = 0.0
        self.turbine_output = 0.0
        self.curr_power_output = 0.0

    def update(self, dt: float, sim: Simulator) -> None:
        """Advance reactor dynamics and emit telemetry signals (ReactorBase.cs:193-250, Reactor.cs:162-218, 372-378)."""
        if self.broken:
            # Item.cs:2939-2941 runs UpdateBroken instead of Update when condition <= 0.
            # Reactor.cs:372-378 sends only temperature_out, never power_value_out.
            self.temperature = max(0.0, self.temperature - dt * 1000.0)
            return
        if not self.power_on:
            self.target_fission_rate = 0.0
            self.target_turbine_output = 0.0
        # ReactorBase.cs:203-204
        self.fission_rate += (min(self.target_fission_rate, self.available_fuel) - self.fission_rate) * dt
        self.turbine_output += (self.target_turbine_output - self.turbine_output) * dt

        # ReactorBase.cs:247-249
        sim.send_signal(self.item_id, "power_value_out", str(int(self.curr_power_output)))
        sim.send_signal(self.item_id, "load_value_out", str(int(self.load)))
        sim.send_signal(self.item_id, "fuel_out", str(int(self.available_fuel)))

        # Reactor.cs:162-186
        now = sim.total_time
        if self.signal_target_fission is not None and self.last_fission_sig_time > now - 1.0:
            self.target_fission_rate = _adjust_no_overshoot(
                self.target_fission_rate,
                self.signal_target_fission,
                dt * self.SIGNAL_ADJUST_SPEED,
            )
        else:
            self.signal_target_fission = None

        if self.signal_target_turbine is not None and self.last_turbine_sig_time > now - 1.0:
            self.target_turbine_output = _adjust_no_overshoot(
                self.target_turbine_output,
                self.signal_target_turbine,
                dt * self.SIGNAL_ADJUST_SPEED,
            )
        else:
            self.signal_target_turbine = None

        # Reactor.cs:210-213, 254
        heat = self.fission_rate * (self.available_fuel / 100.0) * 2.0
        temp_diff = (heat - self.turbine_output) - self.temperature
        step = 10.0 * dt
        if temp_diff > 0.0:
            self.temperature += min(step, temp_diff)
        elif temp_diff < 0.0:
            self.temperature -= min(step, -temp_diff)
        self.temperature = _clamp(self.temperature, 0.0, 100.0)

    def receive_signal(self, pin: str, value: str, sim: Simulator) -> None:
        """Accept set_fissionrate / set_turbineoutput only while PowerOn (Reactor.cs:414-436)."""
        if pin == "set_fissionrate":
            ok, val = _parse_float(value)
            if ok:
                self.last_commanded_fission = _clamp(val, 0.0, 100.0)
            if self.power_on and ok:
                self.signal_target_fission = _clamp(val, 0.0, 100.0)
                self.last_fission_sig_time = sim.total_time
        elif pin == "set_turbineoutput":
            ok, val = _parse_float(value)
            if ok:
                self.last_commanded_turbine = _clamp(val, 0.0, 100.0)
            if self.power_on and ok:
                self.signal_target_turbine = _clamp(val, 0.0, 100.0)
                self.last_turbine_sig_time = sim.total_time

    def resolve_power(self, grid_load: float) -> float:
        """Compute reactor power output at Reactor priority (Reactor.cs:227-250, ReactorBase.cs:309-343, Powered.cs:371)."""
        self.load = grid_load
        if self.broken:
            # Powered.cs:371 excludes condition <= 0 items from power grids.
            self.curr_power_output = 0.0
            return 0.0
        if not self.power_on and self.turbine_output <= 0.0 and self.temperature <= 0.0:
            self.curr_power_output = 0.0
            return 0.0
        tol = 1.0
        temp_factor = min(self.temperature / 50.0, 1.0)
        min_out = self.max_power_output * _clamp(min((self.turbine_output - tol) / 100.0, temp_factor), 0.0, 1.0)
        max_out = self.max_power_output * min((self.turbine_output + tol) / 100.0, temp_factor)
        if max_out < min_out:
            max_out = min_out
        if max_out > min_out:
            ratio = max((grid_load - min_out) / (max_out - min_out), 0.0)
            out = _clamp(ratio * (max_out - min_out) + min_out, min_out, max_out)
        else:
            out = min_out
        self.curr_power_output = out
        return out


def _adjust_no_overshoot(current: float, target: float, speed: float) -> float:
    """Move `current` toward `target` by at most `speed` (ReactorBase.cs:293-296)."""
    if target < current:
        return max(target, current - speed)
    return min(target, current + speed)


def _instantiate_node(spec: NodeSpec) -> ComponentNode:
    """Create a fresh `ComponentNode` from an immutable `NodeSpec`."""
    attrs = dict(spec.attrs)
    tag = spec.comp_tag
    if tag == "Reactor":
        return ReactorNode(spec.item_id, spec.identifier, spec.key, attrs)
    if tag == "PowerContainer":
        return PowerContainerNode(spec.item_id, spec.identifier, spec.key, attrs)
    if tag == "DockingPort":
        return DockingPortNode(spec.item_id, spec.identifier, spec.key)
    if tag == "RelayComponent":
        return RelayNode(spec.item_id, spec.identifier, spec.key, attrs)
    if tag == "Controller":
        return ControllerNode(spec.item_id, spec.identifier, spec.key, attrs)
    if tag == "XorComponent":
        return BooleanOperatorNode(spec.item_id, spec.identifier, spec.key, attrs, op="xor")
    if tag == "AndComponent":
        return BooleanOperatorNode(spec.item_id, spec.identifier, spec.key, attrs, op="and")
    if tag == "OrComponent":
        return BooleanOperatorNode(spec.item_id, spec.identifier, spec.key, attrs, op="or")
    if tag == "NotComponent":
        return NotNode(spec.item_id, spec.identifier, spec.key, attrs)
    if tag == "SignalCheckComponent":
        return SignalCheckNode(spec.item_id, spec.identifier, spec.key, attrs)
    if tag == "GreaterComponent":
        return GreaterNode(spec.item_id, spec.identifier, spec.key, attrs)
    if tag == "MemoryComponent":
        return MemoryNode(spec.item_id, spec.identifier, spec.key, attrs)
    if tag == "OscillatorComponent":
        return OscillatorNode(spec.item_id, spec.identifier, spec.key, attrs)
    if tag == "AdderComponent":
        return ArithmeticNode(spec.item_id, spec.identifier, spec.key, attrs, op="add")
    if tag == "SubtractComponent":
        return ArithmeticNode(spec.item_id, spec.identifier, spec.key, attrs, op="sub")
    if tag == "MultiplyComponent":
        return ArithmeticNode(spec.item_id, spec.identifier, spec.key, attrs, op="mul")
    if tag == "DivideComponent":
        return ArithmeticNode(spec.item_id, spec.identifier, spec.key, attrs, op="div")
    raise ValueError(f"Unsupported component tag {tag!r}")


@dataclass
class FrameSample:
    """Per-frame telemetry snapshot captured by the simulator."""

    time: float
    grid_load: float
    reactor_power: float
    shore_battery_power: float
    total_supply: float
    outpost_draw: float
    shore_recharge_speed: float
    shore_charge_pct: float
    ramp_value: str
    reactor_target_turbine: float
    reactor_commanded_turbine: float | None
    backup_relay_on: bool
    backup_relay_signals: tuple[str, ...] = field(default_factory=tuple)
    shore_mode_a: str = ""
    backup_battery_power: float = 0.0


class Simulator:
    """Frame-by-frame (60 fps) Barotrauma wiring & power simulator extracted from XML."""

    def __init__(self, source: str | Netlist, *, seed: int | None = 0) -> None:
        """Build a simulation instance from submarine XML text or a cached `Netlist`.

        Args:
            source: Decompressed submarine XML text or `Netlist` from `extract_netlist`.
            seed: RNG seed used to shuffle component update order once per run, or
                `None` to preserve exact XML file order (`Item.cs:1574`).
        """
        netlist = source if isinstance(source, Netlist) else extract_netlist(source)
        self.seed = seed
        self.total_time = 0.0
        self.nodes: dict[int, ComponentNode] = {}
        self.by_key: dict[str, ComponentNode] = {}
        self.connections = netlist.connections
        self._signal_depth = 0

        for spec in netlist.specs:
            node = _instantiate_node(spec)
            self.nodes[spec.item_id] = node
            if spec.key not in self.by_key:
                self.by_key[spec.key] = node

        backup_batts: list[PowerContainerNode] = []
        for spec in netlist.backup_battery_specs:
            bnode = _instantiate_node(spec)
            if isinstance(bnode, PowerContainerNode):
                backup_batts.append(bnode)
        self.backup_batteries: tuple[PowerContainerNode, ...] = tuple(backup_batts)

        self._update_order: list[ComponentNode] = [
            node for node in self.nodes.values() if node.has_update
        ]
        if seed is not None:
            rng = random.Random(seed)
            rng.shuffle(self._update_order)

        self.reactor = self._require_typed("reactor1@-309,-31", ReactorNode)
        self.dock = self._require_typed("dockinghatch@64,481", DockingPortNode)
        self.hold_switch = self._require_typed("switch@-112,-57", ControllerNode)
        self.stealth_relay = self._require_typed("relaycomponent@896,152", RelayNode)
        self.backup_relay = self._require_typed("relaycomponent@-335,56", RelayNode)
        self.shore_battery = self._require_typed("shuttlebattery@224,568", PowerContainerNode)
        self.ramp_memory = self._require_typed("memorycomponent@208,487", MemoryNode)
        self.shore_and: BooleanOperatorNode | None = self._find_shore_and()

    def _require_typed(self, key: str, cls: type) -> ComponentNode:
        """Return node by key asserting its expected runtime type."""
        node = self.by_key.get(key)
        if not isinstance(node, cls):
            raise ValueError(f"Expected {cls.__name__} at {key}, found {type(node).__name__}")
        return node

    def _find_shore_and(self) -> BooleanOperatorNode | None:
        """Locate Fix A's shore-mode AND (`A`) via dock XOR's outgoing connection."""
        xor_node = self.by_key.get("xorcomponent@240,454")
        if xor_node is None:
            return None
        for target_id, target_pin in self.connections.get((xor_node.item_id, "signal_out"), ()):
            candidate = self.nodes.get(target_id)
            if isinstance(candidate, BooleanOperatorNode) and candidate.op == "and" and target_pin == "signal_in1":
                return candidate
        return None

    def send_signal(self, source_id: int, pin_name: str, value: str) -> None:
        """Deliver `value` from `(source_id, pin_name)` to all wired peers (Connection.cs:343-388)."""
        if self._signal_depth >= MAX_SIGNAL_DEPTH:
            return
        recipients = self.connections.get((source_id, pin_name))
        if not recipients:
            return
        self._signal_depth += 1
        try:
            for target_id, target_pin in recipients:
                if target_id == source_id:
                    continue
                target = self.nodes.get(target_id)
                if target is not None:
                    target.receive_signal(target_pin, value, self)
        finally:
            self._signal_depth -= 1

    def step(
        self,
        *,
        grid_load: float,
        outpost_live: bool = False,
        outpost_supply_kw: float | None = None,
    ) -> FrameSample:
        """Advance the entire submarine circuit and power grid by one 60 fps frame.

        Args:
            grid_load: Total submarine electrical load in kW.
            outpost_live: Whether the docked outpost supplies power (voltage 1.0).
            outpost_supply_kw: Most the outpost can supply; `None` means no limit. Above
                it the voltage, and so the charge rate, drops in proportion.

        Returns:
            `FrameSample` capturing this frame's power and signal state.
        """
        assert isinstance(self.reactor, ReactorNode)
        assert isinstance(self.shore_battery, PowerContainerNode)
        assert isinstance(self.backup_relay, RelayNode)
        assert isinstance(self.dock, DockingPortNode)
        assert isinstance(self.ramp_memory, MemoryNode)

        self.backup_relay.set_state_log.clear()

        # 1. Power grid resolution by PowerPriority (Powered.cs:15-21, 594-641;
        # PowerContainer.cs:249-312):
        # Reactor (priority 1) -> Backup Relay (priority 3) -> Shore Battery (priority 5).
        reactor_out = self.reactor.resolve_power(grid_load)
        remaining_after_reactor = max(grid_load - reactor_out, 0.0)
        input_voltage = 1.0 if (self.dock.docked and outpost_live) else 0.0
        if input_voltage > 0.0 and outpost_supply_kw is not None:
            input_voltage = min(1.0, outpost_supply_kw / max(self.shore_battery.get_input_draw(), 1e-6))

        # Priority 3: backup batteries feeding through their relay ahead of shore battery.
        backup_out = 0.0
        if self.backup_relay.is_on and self.backup_batteries:
            raw_backup_maxes = [b.max_power_out(DT) for b in self.backup_batteries]
            sum_backup_max = sum(raw_backup_maxes)
            relay_scale = (
                min(1.0, self.backup_relay.max_power / sum_backup_max)
                if sum_backup_max > 0.0
                else 0.0
            )
            backup_maxes = [m * relay_scale for m in raw_backup_maxes]
            relay_group_max = sum(backup_maxes)
            backup_share = (
                _clamp(remaining_after_reactor / relay_group_max, 0.0, 1.0)
                if (relay_group_max > 0.0 and remaining_after_reactor > 0.0)
                else 0.0
            )
            for batt, bmax in zip(self.backup_batteries, backup_maxes):
                supplied, _ = batt.resolve_group_power(backup_share, bmax, 0.0, DT)
                backup_out += supplied
        else:
            for batt in self.backup_batteries:
                batt.curr_power_output = 0.0

        # Priority 5: shore shuttlebattery directly on the grid.
        remaining_after_relay = max(remaining_after_reactor - backup_out, 0.0)
        batt_out, outpost_draw = self.shore_battery.resolve_power(
            remaining_after_relay,
            input_voltage,
            DT,
        )

        # 2. Component signal updates in file order (seed=None) or per-run shuffled order.
        for node in self._update_order:
            if node.is_active:
                node.update(DT, self)

        self.total_time += DT
        return FrameSample(
            time=self.total_time,
            grid_load=grid_load,
            reactor_power=reactor_out,
            shore_battery_power=batt_out,
            total_supply=reactor_out + batt_out + backup_out,
            outpost_draw=outpost_draw,
            shore_recharge_speed=self.shore_battery.recharge_speed,
            shore_charge_pct=self.shore_battery.charge / self.shore_battery.capacity * 100.0,
            ramp_value=self.ramp_memory.value,
            reactor_target_turbine=self.reactor.target_turbine_output,
            reactor_commanded_turbine=self.reactor.last_commanded_turbine,
            backup_relay_on=self.backup_relay.is_on,
            backup_relay_signals=tuple(self.backup_relay.set_state_log),
            shore_mode_a=self.shore_and.last_output if self.shore_and is not None else "",
            backup_battery_power=backup_out,
        )

    def run_seconds(
        self,
        seconds: float,
        *,
        grid_load: float,
        outpost_live: bool = False,
        outpost_supply_kw: float | None = None,
    ) -> list[FrameSample]:
        """Step the simulator for `seconds` at 60 fps and return all frame samples."""
        frames = int(round(seconds * FPS))
        return [
            self.step(
                grid_load=grid_load,
                outpost_live=outpost_live,
                outpost_supply_kw=outpost_supply_kw,
            )
            for _ in range(frames)
        ]


def run_scenario_undocked(source: str | Netlist, seed: int | None, load_kw: float = 1800.0) -> list[FrameSample]:
    """Scenario (a): undocked cruising at steady `load_kw`."""
    sim = Simulator(source, seed=seed)
    assert isinstance(sim.reactor, ReactorNode)
    assert isinstance(sim.dock, DockingPortNode)
    assert isinstance(sim.hold_switch, ControllerNode)
    assert isinstance(sim.stealth_relay, RelayNode)
    sim.dock.docked = False
    sim.hold_switch.state = False
    sim.stealth_relay.is_on = False
    sim.reactor.set_steady_state(load_kw)
    return sim.run_seconds(2.0, grid_load=load_kw, outpost_live=False)


def run_scenario_dock_live(source: str | Netlist, seed: int | None, load_kw: float = 1800.0) -> list[FrameSample]:
    """Scenario (b): settle undocked, then dock at a live outpost with `load_kw`."""
    sim = Simulator(source, seed=seed)
    assert isinstance(sim.reactor, ReactorNode)
    assert isinstance(sim.dock, DockingPortNode)
    assert isinstance(sim.hold_switch, ControllerNode)
    assert isinstance(sim.stealth_relay, RelayNode)
    assert isinstance(sim.backup_relay, RelayNode)
    sim.dock.docked = False
    sim.hold_switch.state = False
    sim.stealth_relay.is_on = False
    sim.backup_relay.is_on = False
    sim.reactor.set_steady_state(load_kw)
    # Settle undocked so ramp memory resets to "0" and shore battery rate is 0 before docking.
    sim.run_seconds(2.0, grid_load=load_kw, outpost_live=False)
    sim.dock.docked = True
    return sim.run_seconds(60.0, grid_load=load_kw, outpost_live=True)


def run_scenario_dock_weak(
    source: str | Netlist,
    seed: int | None,
    load_kw: float = 1800.0,
    outpost_supply_kw: float = 900.0,
    seconds: float = 100.0,
) -> tuple[list[FrameSample], list[FrameSample]]:
    """Scenario (l): dock at an outpost that supplies less than the sub's load, then redock.

    Returns:
        Frames of the weak dock, and frames after undocking for 5 s and docking at a
        fully powered outpost.
    """
    sim = Simulator(source, seed=seed)
    assert isinstance(sim.reactor, ReactorNode)
    assert isinstance(sim.dock, DockingPortNode)
    assert isinstance(sim.hold_switch, ControllerNode)
    assert isinstance(sim.stealth_relay, RelayNode)
    assert isinstance(sim.backup_relay, RelayNode)
    sim.dock.docked = False
    sim.hold_switch.state = False
    sim.stealth_relay.is_on = False
    sim.backup_relay.is_on = False
    sim.reactor.set_steady_state(load_kw)
    sim.run_seconds(2.0, grid_load=load_kw, outpost_live=False)
    sim.dock.docked = True
    weak = sim.run_seconds(
        seconds, grid_load=load_kw, outpost_live=True, outpost_supply_kw=outpost_supply_kw
    )
    sim.dock.docked = False
    sim.run_seconds(5.0, grid_load=load_kw, outpost_live=False)
    sim.dock.docked = True
    return weak, sim.run_seconds(2.0, grid_load=load_kw, outpost_live=True)


def run_scenario_dock_dead(source: str | Netlist, seed: int | None, load_kw: float = 1800.0) -> list[FrameSample]:
    """Scenario (c): settle undocked, then dock at a dead (unpowered) outpost."""
    sim = Simulator(source, seed=seed)
    assert isinstance(sim.reactor, ReactorNode)
    assert isinstance(sim.dock, DockingPortNode)
    assert isinstance(sim.hold_switch, ControllerNode)
    assert isinstance(sim.stealth_relay, RelayNode)
    sim.dock.docked = False
    sim.hold_switch.state = False
    sim.stealth_relay.is_on = False
    sim.reactor.set_steady_state(load_kw)
    sim.run_seconds(2.0, grid_load=load_kw, outpost_live=False)
    sim.dock.docked = True
    return sim.run_seconds(40.0, grid_load=load_kw, outpost_live=False)


def run_scenario_hold_switch(source: str | Netlist, seed: int | None, load_kw: float = 1800.0) -> list[FrameSample]:
    """Scenario (d): hold-reactor switch ON while docked at a live outpost."""
    sim = Simulator(source, seed=seed)
    assert isinstance(sim.reactor, ReactorNode)
    assert isinstance(sim.dock, DockingPortNode)
    assert isinstance(sim.hold_switch, ControllerNode)
    assert isinstance(sim.stealth_relay, RelayNode)
    sim.dock.docked = False
    sim.hold_switch.state = True
    sim.stealth_relay.is_on = False
    sim.reactor.set_steady_state(load_kw)
    sim.run_seconds(2.0, grid_load=load_kw, outpost_live=False)
    sim.dock.docked = True
    return sim.run_seconds(55.0, grid_load=load_kw, outpost_live=True)


def run_scenario_stealth(source: str | Netlist, seed: int | None, load_kw: float = 1800.0) -> list[FrameSample]:
    """Scenario (e): stealth mode enabled while undocked."""
    sim = Simulator(source, seed=seed)
    assert isinstance(sim.reactor, ReactorNode)
    assert isinstance(sim.dock, DockingPortNode)
    assert isinstance(sim.hold_switch, ControllerNode)
    assert isinstance(sim.stealth_relay, RelayNode)
    assert isinstance(sim.backup_relay, RelayNode)
    sim.dock.docked = False
    sim.hold_switch.state = False
    sim.stealth_relay.is_on = False
    sim.backup_relay.is_on = False
    sim.reactor.set_steady_state(load_kw)
    sim.run_seconds(1.0, grid_load=load_kw, outpost_live=False)
    sim.stealth_relay.is_on = True
    return sim.run_seconds(5.0, grid_load=load_kw, outpost_live=False)


def run_scenario_stealth_docked(source: str | Netlist, seed: int | None, load_kw: float = 1800.0) -> list[FrameSample]:
    """Stealth enabled while docked at a live outpost with hold-reactor switch off."""
    sim = Simulator(source, seed=seed)
    assert isinstance(sim.reactor, ReactorNode)
    assert isinstance(sim.dock, DockingPortNode)
    assert isinstance(sim.hold_switch, ControllerNode)
    assert isinstance(sim.stealth_relay, RelayNode)
    assert isinstance(sim.backup_relay, RelayNode)
    assert isinstance(sim.ramp_memory, MemoryNode)
    sim.dock.docked = True
    sim.hold_switch.state = False
    sim.stealth_relay.is_on = False
    sim.backup_relay.is_on = False
    sim.ramp_memory.value = "100"
    sim.reactor.set_steady_state(0.0)
    # Settle docked with shore mode A=1 and OFF holding backup relay off, then enable stealth.
    sim.run_seconds(1.0, grid_load=load_kw, outpost_live=True)
    sim.stealth_relay.is_on = True
    return sim.run_seconds(5.0, grid_load=load_kw, outpost_live=True)


def run_scenario_backup_battery(
    source: str | Netlist,
    seed: int | None,
    *,
    reactor_alive: bool,
    docked: bool,
    outpost_live: bool = False,
    load_kw: float = 1800.0,
) -> list[FrameSample]:
    """Scenario (f): check backup battery relay signals under reactor/shore states.

    When testing shore mode (`docked=True, reactor_alive=False`), docks with the
    reactor running first so shore mode (`A=1`) establishes before reactor power
    reaches 0 (matching real operation and avoiding frame-0 uninitialised noise).
    """
    sim = Simulator(source, seed=seed)
    assert isinstance(sim.reactor, ReactorNode)
    assert isinstance(sim.dock, DockingPortNode)
    assert isinstance(sim.hold_switch, ControllerNode)
    assert isinstance(sim.stealth_relay, RelayNode)
    assert isinstance(sim.backup_relay, RelayNode)
    sim.dock.docked = docked
    sim.hold_switch.state = False
    sim.stealth_relay.is_on = False

    if docked and not reactor_alive:
        # Establish shore mode A=1 with reactor alive, then drop reactor power to 0.
        sim.reactor.set_steady_state(load_kw)
        sim.backup_relay.is_on = False
        sim.run_seconds(0.5, grid_load=load_kw, outpost_live=outpost_live)
        sim.reactor.set_dead()
        return sim.run_seconds(1.5, grid_load=load_kw, outpost_live=outpost_live)

    sim.backup_relay.is_on = reactor_alive
    if reactor_alive:
        sim.reactor.set_steady_state(load_kw)
    else:
        sim.reactor.set_dead()
    return sim.run_seconds(1.5, grid_load=load_kw, outpost_live=outpost_live)


def run_scenario_reactor_breaks(
    source: str | Netlist,
    seed: int | None,
    load_kw: float = 1800.0,
) -> list[FrameSample]:
    """Scenario (g): undocked steady cruise, then reactor breaks (condition 0)."""
    sim = Simulator(source, seed=seed)
    assert isinstance(sim.reactor, ReactorNode)
    assert isinstance(sim.dock, DockingPortNode)
    assert isinstance(sim.hold_switch, ControllerNode)
    assert isinstance(sim.stealth_relay, RelayNode)
    assert isinstance(sim.backup_relay, RelayNode)
    sim.dock.docked = False
    sim.hold_switch.state = False
    sim.stealth_relay.is_on = False
    sim.backup_relay.is_on = False
    sim.reactor.set_steady_state(load_kw)
    # Settle undocked while reactor is healthy, then break reactor (condition 0).
    sim.run_seconds(1.0, grid_load=load_kw, outpost_live=False)
    sim.reactor.set_broken()
    return sim.run_seconds(5.0, grid_load=load_kw, outpost_live=False)


def run_scenario_outpost_power_loss(
    source: str | Netlist,
    seed: int | None,
    load_kw: float = 1800.0,
) -> list[FrameSample]:
    """Scenario (h): docked on live shore power for 70 s, then outpost loses power."""
    sim = Simulator(source, seed=seed)
    assert isinstance(sim.reactor, ReactorNode)
    assert isinstance(sim.dock, DockingPortNode)
    assert isinstance(sim.hold_switch, ControllerNode)
    assert isinstance(sim.stealth_relay, RelayNode)
    assert isinstance(sim.backup_relay, RelayNode)
    sim.dock.docked = False
    sim.hold_switch.state = False
    sim.stealth_relay.is_on = False
    sim.backup_relay.is_on = False
    sim.reactor.set_steady_state(load_kw)
    sim.run_seconds(2.0, grid_load=load_kw, outpost_live=False)
    sim.dock.docked = True
    docked_samples = sim.run_seconds(70.0, grid_load=load_kw, outpost_live=True)
    outage_samples = sim.run_seconds(40.0, grid_load=load_kw, outpost_live=False)
    return docked_samples + outage_samples


def run_scenario_round_start_docked(
    source: str | Netlist,
    seed: int | None,
    load_kw: float = 1800.0,
    backup_saved_on: bool = False,
) -> list[FrameSample]:
    """Scenario (i): round starts docked at a live outpost with reactor power 0.

    The sub file saves the backup relay on; a campaign save may hold it off. Both are run.
    """
    sim = Simulator(source, seed=seed)
    assert isinstance(sim.reactor, ReactorNode)
    assert isinstance(sim.dock, DockingPortNode)
    assert isinstance(sim.hold_switch, ControllerNode)
    assert isinstance(sim.stealth_relay, RelayNode)
    assert isinstance(sim.backup_relay, RelayNode)
    assert isinstance(sim.ramp_memory, MemoryNode)
    sim.dock.docked = True
    sim.hold_switch.state = False
    sim.stealth_relay.is_on = False
    sim.backup_relay.is_on = backup_saved_on
    sim.ramp_memory.value = "100"
    sim.reactor.set_steady_state(0.0)
    return sim.run_seconds(120.5, grid_load=load_kw, outpost_live=True)


def run_scenario_dock_reactor_broken(
    source: str | Netlist,
    seed: int | None,
    load_kw: float = 1800.0,
) -> list[FrameSample]:
    """Scenario (j): undocked with reactor broken (backups on), then dock at a live outpost."""
    sim = Simulator(source, seed=seed)
    assert isinstance(sim.reactor, ReactorNode)
    assert isinstance(sim.dock, DockingPortNode)
    assert isinstance(sim.hold_switch, ControllerNode)
    assert isinstance(sim.stealth_relay, RelayNode)
    assert isinstance(sim.backup_relay, RelayNode)
    sim.dock.docked = False
    sim.hold_switch.state = False
    sim.stealth_relay.is_on = False
    sim.backup_relay.is_on = False
    sim.reactor.set_steady_state(load_kw)
    # Settle undocked so ramp resets to 0, then break reactor so backups turn on before docking.
    sim.run_seconds(1.0, grid_load=load_kw, outpost_live=False)
    sim.reactor.set_broken()
    sim.run_seconds(2.0, grid_load=load_kw, outpost_live=False)
    assert sim.backup_relay.is_on, "Backup relay did not turn on while undocked with broken reactor"
    sim.dock.docked = True
    return sim.run_seconds(70.0, grid_load=load_kw, outpost_live=True)


def run_scenario_undock_after_handoff(
    source: str | Netlist,
    seed: int | None,
    load_kw: float = 1800.0,
) -> tuple[list[FrameSample], int]:
    """Scenario (k): dock at a live outpost for 60 s (hold switch off), then undock.

    Returns:
        Tuple `(samples, undock_frame)` covering the 60 s docked phase followed by
        15 s undocked recovery, where `undock_frame` is the first frame after undocking.
    """
    sim = Simulator(source, seed=seed)
    assert isinstance(sim.reactor, ReactorNode)
    assert isinstance(sim.dock, DockingPortNode)
    assert isinstance(sim.hold_switch, ControllerNode)
    assert isinstance(sim.stealth_relay, RelayNode)
    assert isinstance(sim.backup_relay, RelayNode)
    sim.dock.docked = False
    sim.hold_switch.state = False
    sim.stealth_relay.is_on = False
    sim.backup_relay.is_on = False
    sim.reactor.set_steady_state(load_kw)
    # Settle undocked so ramp resets to 0 before docking.
    sim.run_seconds(2.0, grid_load=load_kw, outpost_live=False)
    sim.dock.docked = True
    docked_samples = sim.run_seconds(60.0, grid_load=load_kw, outpost_live=True)
    undock_frame = len(docked_samples)
    sim.dock.docked = False
    undocked_samples = sim.run_seconds(15.0, grid_load=load_kw, outpost_live=False)
    return docked_samples + undocked_samples, undock_frame


def max_consecutive_below(
    samples: Sequence[FrameSample],
    ratio_threshold: float,
) -> float:
    """Return longest contiguous duration (seconds) where supply < ratio * load."""
    longest = 0
    current = 0
    for s in samples:
        if s.grid_load > 0.0 and s.total_supply < s.grid_load * ratio_threshold:
            current += 1
            if current > longest:
                longest = current
        else:
            current = 0
    return longest * DT


def total_below(
    samples: Sequence[FrameSample],
    ratio_threshold: float,
) -> float:
    """Return total duration (seconds) where supply < ratio * load."""
    count = sum(
        1
        for s in samples
        if s.grid_load > 0.0 and s.total_supply < s.grid_load * ratio_threshold
    )
    return count * DT
