"""Frame-by-frame (60 fps) signal, power and water simulator for the R-278 Dugang.

Component semantics follow Barotrauma's shared source (game version 1.15.38.1),
with file:line citations in comments. The netlist is always read from the
submarine XML, never hand-coded: which items exist, their saved attributes and
every wire between them. Physical surroundings (grid load, dock supply, fuel,
water in a room, who stands at a motion sensor) are scenario inputs.

Simplifications, each named where it is modelled:
- the grid is the reactor plus the dock supply, resolved before the item
  updates each frame; the saved-off relay#397 batteries are not modelled;
- the dock supply is used before the reactor's, while the game shares the load
  by source priority;
- the reactor's built-in automatic control (AutoTemp) is not modelled;
- a door toggle never hits its cooldown (the presser is the last user,
  `Door.cs:865`);
- water moves between a door's two rooms, or in from the sea through a door
  with one room, at a fixed rate scaled by how far the door is open.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
import copy
from dataclasses import dataclass, field
import math
import random
import re
import struct
import xml.etree.ElementTree as ET

from tools import circuitbox

FPS = 60
DT = 1.0 / FPS
MAX_SIGNAL_DEPTH = 64
# Water through a fully open door, as a fraction of the room per second.
SEA_FILL_PER_S = 1.0
ROOM_FLOW_PER_S = 0.5
# Hull water volume is width x height (`Hull.cs`); pumps move
# `flow% / 100 * MaxFlow * 60` units a second (`Pump.cs:159-175`).
PUMP_UNITS_PER_FLOW = 60.0

Rect = tuple[int, int, int, int]


def _f32(value: float) -> float:
    """Round `value` to the nearest 32-bit float, as C# `float` stores it."""
    return float(struct.unpack("<f", struct.pack("<f", value))[0])


def _parse_float(value: str | None) -> tuple[bool, float]:
    """Parse an invariant-culture float; return `(False, 0.0)` when it fails.

    C# `float.TryParse` leaves the target at 0 on failure
    (`ArithmeticComponent.cs:87`, `GreaterComponent.cs:86`).
    """
    if value is None:
        return (False, 0.0)
    try:
        parsed = float(value.strip())
    except ValueError:
        return (False, 0.0)
    if math.isnan(parsed):
        return (True, math.nan)
    return (True, parsed)


def _clamp(val: float, lo: float, hi: float) -> float:
    """Clamp `val` to `[lo, hi]`."""
    return max(lo, min(hi, val))


def _format_float(value: float) -> str:
    """Format a float like C# `float.ToString("G", InvariantCulture)`."""
    value = _f32(value)
    if value == 0.0:
        return "0"
    if float(value).is_integer() and abs(value) < 1e9:
        return str(int(value))
    text = f"{value:.9g}"
    for digits in range(6, 10):
        candidate = f"{value:.{digits}g}"
        if _f32(float(candidate)) == value:
            text = candidate
            break
    if "e" in text:
        mantissa, exp = text.split("e")
        sign = "-" if exp.startswith("-") else "+"
        text = f"{mantissa}E{sign}{abs(int(exp)):02d}"
    return text


def _bool_attr(attrs: Mapping[str, str], name: str, default: bool) -> bool:
    """Read a saved `True`/`False` attribute."""
    raw = attrs.get(name)
    if raw is None:
        return default
    return raw.strip().lower() == "true"


def _float_attr(attrs: Mapping[str, str], name: str, default: float) -> float:
    """Read a saved float attribute, falling back to `default`."""
    ok, val = _parse_float(attrs.get(name))
    return val if ok and math.isfinite(val) else default


def item_key(elem: ET.Element) -> str:
    """Return the canonical `identifier@x,y` key of an `<Item>`."""
    return circuitbox.item_key(elem)


def _rect_of(elem: ET.Element) -> Rect:
    """Parse an element's `rect` as integers."""
    raw = elem.get("rect") or "0,0,0,0"
    x, y, w, h = (int(float(v)) for v in raw.split(","))
    return (x, y, w, h)


def _center(rect: Rect) -> tuple[float, float]:
    """Centre of a Barotrauma rect (y grows upward, the rect hangs down from y)."""
    x, y, w, h = rect
    return (x + w / 2.0, y - h / 2.0)


def _inside(point: tuple[float, float], rect: Rect) -> bool:
    """Return whether `point` lies in `rect`."""
    x, y, w, h = rect
    return x <= point[0] <= x + w and y - h <= point[1] <= y


def _overlap(a: Rect, b: Rect) -> bool:
    """Return whether two rects share any area."""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and bx < ax + aw and ay - ah < by and by - bh < ay


# ---------------------------------------------------------------------------
# Netlist extraction
# ---------------------------------------------------------------------------

# Simulated component tags, in the priority used when an item has several.
SIM_COMP_TAGS = (
    "Reactor",
    "PowerContainer",
    "DockingPort",
    "Door",
    "Pump",
    "WaterDetector",
    "MotionSensor",
    "RelayComponent",
    "PowerTransfer",
    "Controller",
    "Terminal",
    "Steering",
    "RegExFindComponent",
    "DelayComponent",
    "XorComponent",
    "AndComponent",
    "OrComponent",
    "NotComponent",
    "SignalCheckComponent",
    "GreaterComponent",
    "EqualsComponent",
    "MemoryComponent",
    "OscillatorComponent",
    "AdderComponent",
    "SubtractComponent",
    "MultiplyComponent",
    "DivideComponent",
)


@dataclass(frozen=True)
class NodeSpec:
    """Immutable description of one simulated item, read from the XML."""

    item_id: int
    identifier: str
    key: str
    comp_tag: str
    attrs: tuple[tuple[str, str], ...]
    rect: Rect
    hull_id: int | None
    door_hulls: tuple[int, ...] = ()


@dataclass(frozen=True)
class HullSpec:
    """A room: its ID, rect and saved room name."""

    hull_id: int
    rect: Rect
    name: str
    wet: bool


@dataclass(frozen=True)
class Netlist:
    """Extracted signal netlist, reusable across many shuffled runs."""

    specs: tuple[NodeSpec, ...]
    connections: Mapping[tuple[int, str], tuple[tuple[int, str], ...]]
    hulls: tuple[HullSpec, ...]
    shore_ports: frozenset[int] = frozenset()
    unmodelled: frozenset[str] = frozenset()  # kept items with no simulated component


def _signal_order(
    root: ET.Element,
    boxes: Iterable[circuitbox.ParsedCircuitBox] = (),
) -> dict[tuple[int, str, int, str], tuple[int, ...]]:
    """Rank each flattened signal edge by the order its source sends along it.

    `Connection.SendSignal` walks a pin's wires in their saved order
    (`Connection.cs`, `foreach (var wire in wires)`), so a loose wire ranks by
    its index among its source pin's links. A path through circuit boxes ranks
    by the tuple of indexes along it: a box input pin hands the signal to its
    inside `<Wire>`s in saved order, and a boxed part's pin sends along its
    backing wires (its panel links) before its wires to the box output node.
    `Connection.SendSignal` sends on the pin's wires before its circuit-box
    connections (`Connection.cs:347-363`). Without boxes every rank is the
    one-element tuple of the link index.
    """
    ends: dict[str, list[tuple[int, str, int, str]]] = {}
    link_count: dict[tuple[int, str], int] = {}
    for elem in root:
        if elem.tag != "Item" or elem.get("ID") is None:
            continue
        panel = elem.find("ConnectionPanel")
        if panel is None:
            continue
        iid = int(elem.get("ID") or "0")
        for pin in panel:
            if pin.tag not in ("input", "output"):
                continue
            name = pin.get("name") or ""
            links = pin.findall("link")
            link_count[(iid, name)] = len(links)
            for index, link in enumerate(links):
                wid = link.get("w")
                if wid is not None:
                    ends.setdefault(wid, []).append((iid, name, index, pin.tag))
    hops: dict[tuple[int, str], list[tuple[int, tuple[int, str]]]] = {}
    for pair in ends.values():
        if len(pair) != 2:
            continue
        (a, pa, ia, ka), (b, pb, ib, kb) = pair
        if not (ka == "input" and kb == "output"):
            hops.setdefault((a, pa), []).append((ia, (b, pb)))
        if not (ka == "output" and kb == "input"):
            hops.setdefault((b, pb), []).append((ib, (a, pa)))
    box_ids: set[int] = set()
    for box in boxes:
        box_ids.add(box.box_id)
        comps = box.component_by_cb_id()
        for index, bw in enumerate(box.wires):
            src = comps.get(bw.from_target)
            dst = comps.get(bw.to_target)
            if bw.from_target == "" and dst is not None and dst.item_id is not None:
                hops.setdefault((box.box_id, bw.from_name), []).append(
                    (index, (dst.item_id, bw.to_name))
                )
            elif bw.to_target == "" and src is not None and src.item_id is not None:
                pin_key = (src.item_id, bw.from_name)
                hops.setdefault(pin_key, []).append(
                    (link_count.get(pin_key, 0) + index, (box.box_id, bw.to_name))
                )
    order: dict[tuple[int, str, int, str], tuple[int, ...]] = {}
    for start in list(hops):
        if start[0] in box_ids:
            continue
        stack: list[tuple[tuple[int, str], tuple[int, ...], frozenset[tuple[int, str]]]]
        stack = [(start, (), frozenset({start}))]
        while stack:
            cur, rank, seen = stack.pop()
            for index, nxt in hops.get(cur, ()):
                path = (*rank, index)
                if nxt[0] in box_ids:
                    if nxt not in seen:
                        stack.append((nxt, path, seen | {nxt}))
                    continue
                key = (start[0], start[1], nxt[0], nxt[1])
                if key not in order or path < order[key]:
                    order[key] = path
    return order


def extract_netlist(
    xml_text: str,
    targets: Collection[str] | None = None,
) -> Netlist:
    """Extract the simulated components and signal wires from submarine XML.

    Args:
        xml_text: Decompressed submarine XML text.
        targets: Item keys (`identifier@x,y`); only items with a directed signal
            path to one of them are kept, since nothing else can change what
            they receive. `None` keeps every item.

    Returns:
        `Netlist` with the kept components in XML document order and their
        signal connections in each source pin's saved wire order.
    """
    root = ET.fromstring(xml_text.lstrip("﻿"))
    by_id: dict[int, ET.Element] = {}
    order: list[int] = []
    for elem in root:
        if elem.tag == "Item" and elem.get("ID") is not None:
            iid = int(elem.get("ID") or "0")
            by_id[iid] = elem
            order.append(iid)
    hulls = tuple(
        HullSpec(
            hull_id=int(elem.get("ID") or "0"),
            rect=_rect_of(elem),
            name=elem.get("RoomName") or elem.get("roomname") or "",
            wet=(elem.get("IsWetRoom") or "False").lower() == "true",
        )
        for elem in root
        if elem.tag == "Hull"
    )

    flat = circuitbox.flatten_graph(root)
    feeders: dict[int, set[int]] = {}
    for src, _sp, dst, _dp in flat.signal_edges:
        feeders.setdefault(dst, set()).add(src)

    if targets is None:
        kept = set(order)
    else:
        target_set = set(targets)
        key_of = {iid: item_key(by_id[iid]) for iid in order}
        missing = target_set - set(key_of.values())
        if missing:
            raise ValueError(f"Target item(s) not in the sub: {sorted(missing)}")
        kept = set()
        stack = [iid for iid in order if key_of[iid] in target_set]
        while stack:
            cur = stack.pop()
            if cur in kept:
                continue
            kept.add(cur)
            stack.extend(n for n in feeders.get(cur, ()) if n not in kept)

    specs: list[NodeSpec] = []
    sim_ids: set[int] = set()
    unmodelled: set[str] = set()
    for iid in order:
        if iid not in kept:
            continue
        elem = by_id[iid]
        for tag in SIM_COMP_TAGS:
            comp = elem.find(tag)
            if comp is None:
                continue
            rect = _rect_of(elem)
            center = _center(rect)
            hull_id = next(
                (h.hull_id for h in hulls if _inside(center, h.rect)),
                None,
            )
            door_hulls: tuple[int, ...] = ()
            if tag == "Door":
                door_hulls = tuple(h.hull_id for h in hulls if _overlap(rect, h.rect))
            attrs = dict(comp.attrib)
            if tag == "Pump":
                attrs["conditionpercentage"] = elem.get("conditionpercentage") or "100"
            specs.append(
                NodeSpec(
                    item_id=iid,
                    identifier=elem.get("identifier") or "",
                    key=item_key(elem),
                    comp_tag=tag,
                    attrs=tuple(sorted(attrs.items())),
                    rect=rect,
                    hull_id=hull_id,
                    door_hulls=door_hulls,
                )
            )
            sim_ids.add(iid)
            break
        else:
            unmodelled.add(item_key(elem))

    wire_order = _signal_order(root, flat.boxes)
    pending: dict[tuple[int, str], list[tuple[tuple[int, ...], int, str]]] = {}
    for src, src_pin, dst, dst_pin in flat.signal_edges:
        if src in sim_ids and dst in sim_ids:
            rank = wire_order.get((src, src_pin, dst, dst_pin), (1 << 20,))
            pending.setdefault((src, src_pin), []).append((rank, dst, dst_pin))
    connections = {
        k: tuple((d, p) for _r, d, p in sorted(v)) for k, v in pending.items()
    }

    shore_ports = frozenset(
        a_id
        if by_id.get(a_id) is not None and by_id[a_id].find("DockingPort") is not None
        else b_id
        for (a_id, _pa), (b_id, _pb) in flat.power_edges
        if (by_id.get(a_id) is not None and by_id[a_id].find("DockingPort") is not None)
        or (by_id.get(b_id) is not None and by_id[b_id].find("DockingPort") is not None)
    )
    return Netlist(
        specs=tuple(specs),
        connections=connections,
        hulls=hulls,
        shore_ports=frozenset(p for p in shore_ports if p in sim_ids),
        unmodelled=frozenset(unmodelled),
    )


# ---------------------------------------------------------------------------
# Component nodes
# ---------------------------------------------------------------------------


class Node:
    """Base class for one simulated item component."""

    has_update = True

    def __init__(self, spec: NodeSpec) -> None:
        """Initialise the common metadata from a `NodeSpec`."""
        self.spec = spec
        self.item_id = spec.item_id
        self.key = spec.key
        self.attrs = dict(spec.attrs)
        self.received: list[tuple[float, str, str]] = []
        self.record = False

    def update(self, sim: Simulator) -> None:
        """Advance one frame."""

    def receive(self, pin: str, value: str, sim: Simulator) -> None:
        """Handle a signal arriving on `pin`."""

    def deliver(self, pin: str, value: str, sim: Simulator) -> None:
        """Record (when asked) and handle an incoming signal."""
        if self.record:
            self.received.append((sim.total_time, pin, value))
        self.receive(pin, value, sim)


class MemoryNode(Node):
    """MemoryComponent: sends its value every frame (`MemoryComponent.cs:44-77`)."""

    def __init__(self, spec: NodeSpec) -> None:
        """Read `Value` and `Writeable`."""
        super().__init__(spec)
        self.value = self.attrs.get("Value", "")
        self.writeable = _bool_attr(self.attrs, "Writeable", True)

    def update(self, sim: Simulator) -> None:
        """Send the stored value (`MemoryComponent.cs:50-53`)."""
        sim.send(self.item_id, "signal_out", self.value)

    def receive(self, pin: str, value: str, sim: Simulator) -> None:
        """Store or lock (`MemoryComponent.cs:57-77`)."""
        if pin == "signal_in":
            if self.writeable:
                self.value = value
        elif pin in ("signal_store", "lock_state"):
            self.writeable = value == "1"


class OscillatorNode(Node):
    """OscillatorComponent (`OscillatorComponent.cs:50-113`)."""

    def __init__(self, spec: NodeSpec) -> None:
        """Read the wave type and frequency."""
        super().__init__(spec)
        self.output_type = self.attrs.get("OutputType", "Pulse")
        self.frequency = _clamp(_float_attr(self.attrs, "Frequency", 1.0), 0.0, 240.0)
        self.phase = 0.0

    def update(self, sim: Simulator) -> None:
        """Advance the phase and send pulses or a square wave."""
        if self.output_type == "Pulse":
            if self.frequency <= 0.0:
                return
            self.phase += DT
            interval = 1.0 / self.frequency
            while self.phase >= interval:
                sim.send(self.item_id, "signal_out", "1")
                self.phase -= interval
        elif self.output_type == "Square":
            self.phase = (self.phase + DT * self.frequency) % 1.0
            sim.send(self.item_id, "signal_out", "0" if self.phase < 0.5 else "1")


class BooleanNode(Node):
    """And/Or/Xor (`BooleanOperatorComponent.cs:77-135`); "0" inputs are ignored."""

    def __init__(self, spec: NodeSpec, op: str) -> None:
        """Read the gate's outputs and time frame."""
        super().__init__(spec)
        self.op = op
        self.time_frame = max(0.0, _float_attr(self.attrs, "TimeFrame", 0.0))
        self.output = self.attrs.get("Output", "1")
        self.false_output = self.attrs.get("FalseOutput", "0")
        init = max(self.time_frame * 2.0, 0.1)
        self.since = [init, init]
        self.last_output = ""

    def update(self, sim: Simulator) -> None:
        """Count fresh inputs and send Output or FalseOutput."""
        received = 0
        for i in (0, 1):
            if self.since[i] <= self.time_frame:
                received += 1
            self.since[i] += DT
        if self.op == "and":
            state = received >= 2
        elif self.op == "xor":
            state = received == 1
        else:
            state = received >= 1
        out = self.output if state else self.false_output
        self.last_output = out
        if out:
            sim.send(self.item_id, "signal_out", out)

    def receive(self, pin: str, value: str, sim: Simulator) -> None:
        """Mark a non-"0" input fresh (`BooleanOperatorComponent.cs:112-135`)."""
        if pin == "signal_in1":
            if value != "0":
                self.since[0] = 0.0
        elif pin == "signal_in2":
            if value != "0":
                self.since[1] = 0.0
        elif pin == "set_output":
            self.output = value
        elif pin == "set_falseoutput":
            self.false_output = value


class ArithmeticNode(Node):
    """Adder/Subtract/Multiply/Divide (`ArithmeticComponent.cs:59-99`)."""

    def __init__(self, spec: NodeSpec, op: str) -> None:
        """Read the clamps and time frame."""
        super().__init__(spec)
        self.op = op
        self.time_frame = max(0.0, _float_attr(self.attrs, "TimeFrame", 0.0))
        self.clamp_min = _float_attr(self.attrs, "ClampMin", -999999.0)
        self.clamp_max = _float_attr(self.attrs, "ClampMax", 999999.0)
        init = max(self.time_frame * 2.0, 0.1)
        self.since = [init, init]
        self.values = [0.0, 0.0]
        self.sent: list[str] = []

    def _calc(self) -> float:
        """Apply the operator (`DivideComponent.cs:12-16`: x/~0 is NaN)."""
        a, b = _f32(self.values[0]), _f32(self.values[1])
        if self.op == "add":
            return a + b
        if self.op == "sub":
            return a - b
        if self.op == "mul":
            return a * b
        if abs(b) < 1e-6:
            return math.nan
        return a / b

    def update(self, sim: Simulator) -> None:
        """Send the clamped result only when both inputs are fresh."""
        stale = False
        for i in (0, 1):
            if self.since[i] > self.time_frame:
                stale = True
            self.since[i] += DT
        if stale:
            return
        raw = self._calc()
        if math.isfinite(raw):
            out = _format_float(_clamp(raw, self.clamp_min, self.clamp_max))
            if self.record:
                self.sent.append(out)
            sim.send(self.item_id, "signal_out", out)

    def receive(self, pin: str, value: str, sim: Simulator) -> None:
        """Parse a float input; an unparsable one reads 0 (`ArithmeticComponent.cs:87`)."""
        if pin in ("signal_in1", "signal_in2"):
            ok, parsed = _parse_float(value)
            idx = 0 if pin == "signal_in1" else 1
            self.values[idx] = parsed if ok else 0.0
            self.since[idx] = 0.0


class EqualsNode(Node):
    """EqualsComponent: compares the last received strings (`EqualsComponent.cs:110-170`)."""

    def __init__(self, spec: NodeSpec) -> None:
        """Read outputs, fixed values and time frame."""
        super().__init__(spec)
        self.time_frame = max(0.0, _float_attr(self.attrs, "TimeFrame", 0.0))
        self.output = self.attrs.get("Output", "1")
        self.false_output = self.attrs.get("FalseOutput", "0")
        self.value1 = self.attrs.get("Value1", "")
        self.value2 = self.attrs.get("Value2", "")
        init = max(self.time_frame * 2.0, 0.1)
        self.since = [init, init]
        self.signals: list[str | None] = [None, None]

    def update(self, sim: Simulator) -> None:
        """Send Output when the strings match and an input is fresh."""
        send = False
        for i in (0, 1):
            if self.since[i] <= self.time_frame:
                send = True
            else:
                fixed = self.value1 if i == 0 else self.value2
                if fixed:
                    self.signals[i] = fixed
                    send = True
            self.since[i] += DT
        if send:
            out = (
                self.output if self.signals[0] == self.signals[1] else self.false_output
            )
            if out:
                sim.send(self.item_id, "signal_out", out)

    def receive(self, pin: str, value: str, sim: Simulator) -> None:
        """Store the string on an input."""
        if pin == "signal_in1":
            self.signals[0] = value
            self.since[0] = 0.0
        elif pin == "signal_in2":
            self.signals[1] = value
            self.since[1] = 0.0
        elif pin == "set_output":
            self.output = value
        elif pin == "set_falseoutput":
            self.false_output = value


class GreaterNode(Node):
    """GreaterComponent (`GreaterComponent.cs:38-97`)."""

    def __init__(self, spec: NodeSpec) -> None:
        """Read outputs, fixed values and time frame."""
        super().__init__(spec)
        self.time_frame = max(0.0, _float_attr(self.attrs, "TimeFrame", 0.0))
        self.output = self.attrs.get("Output", "1")
        self.false_output = self.attrs.get("FalseOutput", "0")
        ok1, f1 = _parse_float(self.attrs.get("Value1", ""))
        ok2, f2 = _parse_float(self.attrs.get("Value2", ""))
        self.fixed: list[float | None] = [f1 if ok1 else None, f2 if ok2 else None]
        init = max(self.time_frame * 2.0, 0.1)
        self.since = [init, init]
        self.values = [0.0, 0.0]

    def update(self, sim: Simulator) -> None:
        """Send Output when value 1 > value 2 and an input is fresh."""
        v = list(self.values)
        send = False
        for i in (0, 1):
            if self.since[i] <= self.time_frame:
                send = True
            else:
                fixed = self.fixed[i]
                if fixed is not None:
                    v[i] = fixed
                    send = True
            self.since[i] += DT
        if send:
            out = self.output if _f32(v[0]) > _f32(v[1]) else self.false_output
            if out:
                sim.send(self.item_id, "signal_out", out)

    def receive(self, pin: str, value: str, sim: Simulator) -> None:
        """Parse a float input; unparsable reads 0."""
        if pin in ("signal_in1", "signal_in2"):
            ok, parsed = _parse_float(value)
            idx = 0 if pin == "signal_in1" else 1
            self.values[idx] = parsed if ok else 0.0
            self.since[idx] = 0.0
        elif pin == "set_output":
            self.output = value
        elif pin == "set_falseoutput":
            self.false_output = value


class NotNode(Node):
    """NotComponent (`NotComponent.cs:20-38`)."""

    def __init__(self, spec: NodeSpec) -> None:
        """Read ContinuousOutput."""
        super().__init__(spec)
        self.continuous = _bool_attr(self.attrs, "ContinuousOutput", False)
        self.has_update = self.continuous
        self.signal_received = False

    def update(self, sim: Simulator) -> None:
        """Send "1" when continuous and nothing arrived."""
        if not self.signal_received:
            sim.send(self.item_id, "signal_out", "1")
        self.signal_received = False

    def receive(self, pin: str, value: str, sim: Simulator) -> None:
        """Invert at once: "0" or empty -> "1", anything else -> "0"."""
        if pin != "signal_in":
            return
        self.signal_received = True
        sim.send(self.item_id, "signal_out", "1" if value in ("0", "") else "0")


class SignalCheckNode(Node):
    """SignalCheckComponent: answers at once, nothing on an empty output."""

    has_update = False

    def __init__(self, spec: NodeSpec) -> None:
        """Read the target and outputs."""
        super().__init__(spec)
        self.output = self.attrs.get("Output", "1")
        self.false_output = self.attrs.get("FalseOutput", "0")
        self.target = self.attrs.get("TargetSignal", "")

    def receive(self, pin: str, value: str, sim: Simulator) -> None:
        """Compare and send (`SignalCheckComponent.cs`, `ReceiveSignal`)."""
        if pin == "signal_in":
            out = self.output if value == self.target else self.false_output
            if out:
                sim.send(self.item_id, "signal_out", out)
        elif pin == "set_output":
            self.output = value
        elif pin == "set_falseoutput":
            self.false_output = value
        elif pin == "set_targetsignal":
            self.target = value


class RelayNode(Node):
    """RelayComponent signal side (`RelayComponent.cs`, `ReceiveSignal`, `Update:131`)."""

    _PAIRS = {
        "signal_in": "signal_out",
        "signal_in1": "signal_out1",
        "signal_in2": "signal_out2",
        "signal_in3": "signal_out3",
        "signal_in4": "signal_out4",
        "signal_in5": "signal_out5",
    }

    def __init__(self, spec: NodeSpec) -> None:
        """Read the saved IsOn."""
        super().__init__(spec)
        self.is_on = _bool_attr(self.attrs, "IsOn", True)

    def update(self, sim: Simulator) -> None:
        """Send state_out every frame."""
        sim.send(self.item_id, "state_out", "1" if self.is_on else "0")

    def receive(self, pin: str, value: str, sim: Simulator) -> None:
        """Pass a signal when on; toggle ignores "0"; set_state is value != "0"."""
        out_pin = self._PAIRS.get(pin)
        if out_pin is not None:
            if self.is_on:
                sim.send(self.item_id, out_pin, value)
        elif pin == "toggle":
            if value != "0":
                self.is_on = not self.is_on
        elif pin == "set_state":
            self.is_on = value != "0"


class ControllerNode(Node):
    """Controller: lever/switch every frame, button once per press (`Controller.cs:348-353, 742-744`)."""

    def __init__(self, spec: NodeSpec) -> None:
        """Read IsToggle, State and the outputs (defaults "1" and "0")."""
        super().__init__(spec)
        self.is_toggle = _bool_attr(self.attrs, "IsToggle", False)
        self.state = _bool_attr(self.attrs, "State", False)
        self.output = self.attrs.get("Output", "1")
        self.false_output = self.attrs.get("FalseOutput", "0")
        self.has_update = self.is_toggle

    def update(self, sim: Simulator) -> None:
        """Send Output or FalseOutput every frame while a toggle."""
        signal = self.output if self.state else self.false_output
        if signal:
            sim.send(self.item_id, "signal_out", signal)

    def press(self, sim: Simulator) -> None:
        """A character uses the controller: a toggle flips, a button sends Output once."""
        if self.is_toggle:
            self.state = not self.state
        elif self.output:
            sim.send(self.item_id, "signal_out", self.output)


class TerminalNode(Node):
    """Terminal: typed text goes out on signal_out once; received text is kept."""

    has_update = False

    def __init__(self, spec: NodeSpec) -> None:
        """Start with an empty screen."""
        super().__init__(spec)
        self.lines: list[str] = []

    def type_text(self, text: str, sim: Simulator) -> None:
        """Send a typed line (`Terminal.cs`, `OutputValue`)."""
        sim.send(self.item_id, "signal_out", text)

    def receive(self, pin: str, value: str, sim: Simulator) -> None:
        """Show text received on signal_in."""
        if pin in ("signal_in", "set_text"):
            self.lines.append(value)


class SteeringNode(Node):
    """Nav terminal: the docking button sends "1" on toggle_docking (`Steering.cs:824`)."""

    has_update = False

    def press_docking(self, sim: Simulator) -> None:
        """Press the docking button once."""
        sim.send(self.item_id, "toggle_docking", "1")


class RegexNode(Node):
    """RegExFindComponent (`RegExFindComponent.cs`, `Update`)."""

    def __init__(self, spec: NodeSpec) -> None:
        """Compile the saved expression."""
        super().__init__(spec)
        self.expression = self.attrs.get("Expression", "")
        self.output = self.attrs.get("Output", "1")
        self.false_output = self.attrs.get("FalseOutput", "0")
        self.use_group = _bool_attr(self.attrs, "UseCaptureGroup", False)
        self.continuous = _bool_attr(self.attrs, "ContinuousOutput", True)
        self.regex = re.compile(self.expression) if self.expression else None
        self.received_signal: str | None = None
        self.previous: str | None = None
        self.match: re.Match[str] | None = None
        self.sent_once = False

    def update(self, sim: Simulator) -> None:
        """Match a new input and send the group, Output or FalseOutput."""
        if self.regex is None:
            return
        if not self.continuous and self.sent_once:
            return
        if self.received_signal is not None and self.received_signal != self.previous:
            self.match = self.regex.search(self.received_signal)
            self.previous = self.received_signal
        if self.match is not None:
            if self.use_group:
                try:
                    out = self.match.group(int(self.output))
                except (ValueError, IndexError):
                    out = self.false_output
            else:
                out = self.output
        else:
            out = self.false_output
        if out:
            sim.send(self.item_id, "signal_out", out)
        if not self.continuous:
            self.sent_once = True

    def receive(self, pin: str, value: str, sim: Simulator) -> None:
        """Store the input and allow one more output."""
        if pin == "signal_in":
            self.received_signal = value
            self.sent_once = False


class DelayNode(Node):
    """DelayComponent, ported line for line (`DelayComponent.cs:33-139`)."""

    def __init__(self, spec: NodeSpec) -> None:
        """Read the delay and reset flags; ticks use the game's float/double maths."""
        super().__init__(spec)
        delay = _f32(_float_attr(self.attrs, "Delay", 1.0))
        self.delay_ticks = int(delay / (1.0 / 60.0))
        self.queue_size = max(self.delay_ticks, 1) * 2
        self.reset_any = _bool_attr(self.attrs, "ResetWhenSignalReceived", False)
        self.reset_diff = _bool_attr(
            self.attrs, "ResetWhenDifferentSignalReceived", False
        )
        # Each entry: [value, send_timer, send_duration].
        self.queue: list[list[object]] = []
        self.prev: list[object] | None = None

    def update(self, sim: Simulator) -> None:
        """Count down and send due signals (`DelayComponent.cs:67-95`)."""
        if not self.queue:
            return
        for entry in self.queue:
            entry[1] = int(str(entry[1])) - 1
        while self.queue and int(str(self.queue[0][1])) <= 0:
            head = self.queue[0]
            head[2] = int(str(head[2])) - 1
            sim.send(self.item_id, "signal_out", str(head[0]))
            if int(str(head[2])) <= 0:
                if self.queue and self.queue[0] is head:
                    self.queue.pop(0)
            else:
                break

    def receive(self, pin: str, value: str, sim: Simulator) -> None:
        """Queue a signal, merging repeats and resetting (`DelayComponent.cs:97-125`)."""
        if pin != "signal_in":
            return
        if len(self.queue) >= self.queue_size:
            return
        if self.reset_any:
            self.prev = None
            self.queue.clear()
        if self.reset_diff and self.queue and self.queue[0][0] != value:
            self.prev = None
            self.queue.clear()
        prev = self.prev
        if prev is not None and prev[0] == value:
            timer, duration = int(str(prev[1])), int(str(prev[2]))
            if timer + duration == self.delay_ticks or (timer <= 0 and duration > 0):
                prev[2] = duration + 1
                return
        entry: list[object] = [value, self.delay_ticks, 1]
        self.prev = entry
        self.queue.append(entry)


class DockingPortNode(Node):
    """Docking port: state_out every frame, set_state/toggle dock or undock (`DockingPort.cs:1100-1176, 1325-1336`).

    A dock command locks after `LOCK_DELAY_S`, the longest the joint pulls the
    subs together before `Lock` is forced (`DockingPort.cs:51, 1136`); state_out
    reads "1" only once locked. Undocking is immediate.
    """

    LOCK_DELAY_S = 1.0

    def __init__(self, spec: NodeSpec) -> None:
        """Start undocked."""
        super().__init__(spec)
        self.docked = False
        self.can_dock = True
        self.locking: float | None = None

    def update(self, sim: Simulator) -> None:
        """Advance a pending lock, then send "1" when locked to a port, else "0"."""
        if self.locking is not None:
            self.locking -= DT
            if self.locking <= 0.0:
                self.locking = None
                self.docked = True
        sim.send(self.item_id, "state_out", "1" if self.docked else "0")

    def receive(self, pin: str, value: str, sim: Simulator) -> None:
        """Undock on "0"; start docking on non-"0" when a port is in reach."""
        docking = self.docked or self.locking is not None
        new_state = docking
        if pin == "toggle":
            if value != "0":
                new_state = not docking
        elif pin in ("set_active", "set_state"):
            new_state = value != "0"
        if new_state == docking:
            return
        if not new_state:
            self.docked = False
            self.locking = None
        elif self.can_dock:
            self.locking = self.LOCK_DELAY_S


class DoorNode(Node):
    """Door/hatch: open state moves at OpeningSpeed/ClosingSpeed; state_out every frame (`Door.cs:445-524, 856-876`)."""

    def __init__(self, spec: NodeSpec) -> None:
        """Read IsOpen and the speeds."""
        super().__init__(spec)
        self.is_open = _bool_attr(self.attrs, "IsOpen", False)
        self.open_state = 1.0 if self.is_open else 0.0
        self.opening_speed = _float_attr(self.attrs, "OpeningSpeed", 3.0)
        self.closing_speed = _float_attr(self.attrs, "ClosingSpeed", 3.0)
        self.set_log: list[tuple[float, str, str]] = []

    def update(self, sim: Simulator) -> None:
        """Move the door and send its logical state."""
        if self.is_open:
            self.open_state = min(1.0, self.open_state + DT * self.opening_speed)
        else:
            self.open_state = max(0.0, self.open_state - DT * self.closing_speed)
        sim.send(self.item_id, "state_out", "1" if self.is_open else "0")

    def receive(self, pin: str, value: str, sim: Simulator) -> None:
        """Toggle on a non-"0" value; set_state opens on value != "0"."""
        if pin == "toggle":
            if value == "0":
                return
            self.set_log.append((sim.total_time, pin, value))
            self.is_open = not self.is_open
        elif pin == "set_state":
            self.set_log.append((sim.total_time, pin, value))
            self.is_open = value != "0"


class PumpNode(Node):
    """Pump: set_active/set_speed, water flow, condition_out (`Pump.cs:121-260`, `Repairable.cs:448-475`)."""

    def __init__(self, spec: NodeSpec) -> None:
        """Read IsOn, MaxFlow and the saved condition."""
        super().__init__(spec)
        self.is_active = _bool_attr(self.attrs, "IsOn", False)
        self.max_flow = _float_attr(self.attrs, "MaxFlow", 80.0)
        self.flow_percentage = _float_attr(self.attrs, "FlowPercentage", 0.0)
        self.condition = _float_attr(self.attrs, "conditionpercentage", 100.0)

    def update(self, sim: Simulator) -> None:
        """Send condition_out (also at 0: `UpdateBroken` calls `Update`) and move water."""
        sim.send(self.item_id, "condition_out", str(int(self.condition)))
        hull = (
            sim.hulls.get(self.spec.hull_id) if self.spec.hull_id is not None else None
        )
        if hull is None or not self.is_active or self.condition <= 0.0:
            return
        if self.flow_percentage <= 0.0 and hull.water <= 0.0:
            return
        flow = self.flow_percentage / 100.0 * self.max_flow
        flow *= 0.5 + 0.5 * (self.condition / 100.0)
        units = flow * DT * PUMP_UNITS_PER_FLOW
        hull.water = _clamp(hull.water + units / hull.volume, 0.0, 1.0)

    def receive(self, pin: str, value: str, sim: Simulator) -> None:
        """Handle toggle, set_active and set_speed (`Pump.cs:239-258`)."""
        if pin == "toggle":
            self.is_active = not self.is_active
        elif pin == "set_active":
            self.is_active = value != "0"
        elif pin == "set_speed":
            ok, speed = _parse_float(value)
            if ok and math.isfinite(speed):
                self.flow_percentage = _clamp(speed, -100.0, 100.0)


class WaterDetectorNode(Node):
    """WaterDetector (`WaterDetector.cs:70-125`)."""

    STATE_SWITCH_INTERVAL = 1.0

    def __init__(self, spec: NodeSpec) -> None:
        """Read the outputs."""
        super().__init__(spec)
        self.output = self.attrs.get("Output", "1")
        self.false_output = self.attrs.get("FalseOutput", "0")
        self.in_water = False
        self.switch_delay = 0.0

    def update(self, sim: Simulator) -> None:
        """Send signal_out, water_% and high_pressure every frame."""
        hull = (
            sim.hulls.get(self.spec.hull_id) if self.spec.hull_id is not None else None
        )
        if self.switch_delay > 0.0:
            self.switch_delay -= DT
        else:
            prev = self.in_water
            self.in_water = False
            if hull is not None and hull.percentage() > 0:
                bottom = self.spec.rect[1] - self.spec.rect[3]
                if hull.surface() > bottom:
                    self.in_water = True
            if prev != self.in_water:
                self.switch_delay = self.STATE_SWITCH_INTERVAL
        out = self.output if self.in_water else self.false_output
        if out:
            sim.send(self.item_id, "signal_out", out)
        if hull is not None:
            sim.send(self.item_id, "water_%", str(hull.percentage()))
        high = hull is None or hull.lethal_pressure > 5.0
        sim.send(self.item_id, "high_pressure", "1" if high else "0")


@dataclass
class Character:
    """Someone in a motion sensor's range."""

    alive: bool = True
    moving: bool = True


class MotionSensorNode(Node):
    """MotionSensor: moving characters in range, corpses only without IgnoreDead (`MotionSensor.cs:211-346`)."""

    def __init__(self, spec: NodeSpec) -> None:
        """Read IgnoreDead, the outputs and the update interval."""
        super().__init__(spec)
        self.ignore_dead = _bool_attr(self.attrs, "IgnoreDead", False)
        self.output = self.attrs.get("Output", "1")
        self.false_output = self.attrs.get("FalseOutput", "0")
        self.interval = _float_attr(self.attrs, "UpdateInterval", 0.1)
        self.timer = 0.0
        self.detected = False
        self.characters: list[Character] = []

    def update(self, sim: Simulator) -> None:
        """Send the last result, then re-check every UpdateInterval."""
        out = self.output if self.detected else self.false_output
        if out:
            sim.send(self.item_id, "state_out", out)
        self.timer -= DT
        if self.timer > 0.0:
            return
        self.timer = self.interval
        self.detected = any(
            c.moving and (c.alive or not self.ignore_dead) for c in self.characters
        )


class PowerTransferNode(Node):
    """Junction box: grid power and load every frame (`PowerTransfer.cs:220-248`).

    A broken box sends neither value; set `silent` to model that.
    """

    silent = False

    def update(self, sim: Simulator) -> None:
        """Send the grid's rounded power and load, unless the box is silent."""
        if self.silent:
            return
        sim.send(self.item_id, "power_value_out", str(int(round(sim.grid_power))))
        sim.send(self.item_id, "load_value_out", str(int(round(sim.grid_load))))


class PowerContainerNode(Node):
    """Battery or supercapacitor, signal side only (`PowerContainer.cs:192-196, 375-400`)."""

    def __init__(self, spec: NodeSpec) -> None:
        """Read the rates; the charge starts full (the sub is powered)."""
        super().__init__(spec)
        self.capacity = max(_float_attr(self.attrs, "Capacity", 10.0), 1.0)
        self.charge = self.capacity
        self.max_recharge = max(_float_attr(self.attrs, "MaxRechargeSpeed", 10.0), 1.0)
        self.recharge_speed = _clamp(
            _float_attr(self.attrs, "RechargeSpeed", 0.0), 0.0, self.max_recharge
        )

    def update(self, sim: Simulator) -> None:
        """Send the charge readouts."""
        pct = int(math.floor(self.charge / self.capacity * 100.0 + 0.5))
        sim.send(self.item_id, "charge_%", str(pct))
        rate = int(math.floor(self.recharge_speed / self.max_recharge * 100.0 + 0.5))
        sim.send(self.item_id, "charge_rate", str(rate))

    def receive(self, pin: str, value: str, sim: Simulator) -> None:
        """set_rate is a percentage, rounded to 10% steps (`PowerContainer.cs:105, 384-389`)."""
        if pin == "set_rate":
            ok, pct = _parse_float(value)
            if not ok or not math.isfinite(pct):
                return
            raw = _clamp(pct / 100.0, 0.0, 1.0) * self.max_recharge
            step = max(self.max_recharge * 0.1, 1.0)
            self.recharge_speed = _clamp(
                round(raw / step) * step, 0.0, self.max_recharge
            )


class ReactorNode(Node):
    """Reactor (`ReactorBase.cs:167-343`, `Reactor.cs:132-436`)."""

    SIGNAL_SPEED = 5.0  # ReactorBase.cs:17

    def __init__(self, spec: NodeSpec) -> None:
        """Read the saved reactor settings; fuel is a scenario input."""
        super().__init__(spec)
        self.max_power = _float_attr(self.attrs, "MaxPowerOutput", 10000.0)
        self.power_on = _bool_attr(self.attrs, "PowerOn", False)
        self.meltdown_delay = _float_attr(self.attrs, "MeltdownDelay", 120.0)
        self.fire_delay = _float_attr(self.attrs, "FireDelay", 30.0)
        self.fuel = 0.0
        self.degree_of_success = 0.0
        self.fission = 0.0
        self.turbine = 0.0
        self.target_fission = 0.0
        self.target_turbine = 0.0
        self.correct_turbine = 0.0
        self.temperature = 0.0
        self.load = 0.0
        self.output = 0.0
        self.min_out = 0.0
        self.max_out = 0.0
        self.sig_fission: float | None = None
        self.sig_turbine: float | None = None
        self.sig_fission_time = -10.0
        self.sig_turbine_time = -10.0
        self.meltdown_timer = 0.0
        self.fire_timer = 0.0
        self.fires = 0
        self.melted_down = False
        self.commands: list[tuple[str, str]] = []

    def _windows(self) -> tuple[tuple[float, float], tuple[float, float], float]:
        """Optimal turbine and temperature windows and the allowed max (`Reactor.cs:195-203`)."""
        d = self.degree_of_success
        tol = 2.5 + (10.0 - 2.5) * d
        opt_turbine = (self.correct_turbine - tol, self.correct_turbine + tol)
        opt_temp = (40.0 + (30.0 - 40.0) * d, 60.0 + (70.0 - 60.0) * d)
        allowed_max = 70.0 + (90.0 - 70.0) * d
        return opt_turbine, opt_temp, allowed_max

    def resolve_power(self, load_left: float) -> float:
        """Reactor share of the grid (`Reactor.cs:227-250`, `ReactorBase.cs:309-343`)."""
        if self.melted_down:
            self.output = 0.0
            self.load = load_left
            return 0.0
        opt_turbine, opt_temp, _ = self._windows()
        tol = 1.0
        if (
            opt_turbine[0] < self.turbine < opt_turbine[1]
            and opt_temp[0] < self.temperature < opt_temp[1]
        ):
            tol = 3.0
        temp_factor = min(self.temperature / 50.0, 1.0)
        lo = self.max_power * _clamp(
            min((self.turbine - tol) / 100.0, temp_factor), 0.0, 1.0
        )
        hi = self.max_power * min((self.turbine + tol) / 100.0, temp_factor)
        self.min_out, self.max_out = lo, hi
        if hi - lo != 0.0:
            ratio = max((load_left - lo) / (hi - lo), 0.0)
        else:
            ratio = 0.0
        out = _clamp(ratio * (hi - lo) + lo, lo, max(lo, hi))
        self.output = out
        self.load = max(load_left, 0.0)
        return out

    def update(self, sim: Simulator) -> None:
        """One reactor frame: rates, readouts, signal targets, heat, failures."""
        if self.melted_down:
            return
        prev_fuel = self.fuel
        if not self.power_on:
            self.target_fission = 0.0
            self.target_turbine = 0.0
        self.fission += (min(self.target_fission, self.fuel) - self.fission) * DT
        self.turbine += (self.target_turbine - self.turbine) * DT
        sim.send(self.item_id, "power_value_out", str(int(self.output)))
        sim.send(self.item_id, "load_value_out", str(int(self.load)))
        sim.send(self.item_id, "fuel_out", str(int(self.fuel)))
        now = sim.total_time
        if self.sig_fission is not None and self.sig_fission_time > now - 1.0:
            self.target_fission = _adjust(
                self.target_fission, self.sig_fission, DT * self.SIGNAL_SPEED
            )
        else:
            self.sig_fission = None
        if self.sig_turbine is not None and self.sig_turbine_time > now - 1.0:
            self.target_turbine = _adjust(
                self.target_turbine, self.sig_turbine, DT * self.SIGNAL_SPEED
            )
        else:
            self.sig_turbine = None
        if self.max_power > 0.0:
            diff = self.load / self.max_power * 100.0 - self.correct_turbine
            self.correct_turbine += _clamp(diff, -20.0, 20.0) * DT
        heat = self.fission * (prev_fuel / 100.0) * 2.0
        temp_diff = (heat - self.turbine) - self.temperature
        step = math.copysign(10.0 * DT, temp_diff)
        self.temperature = _clamp(
            self.temperature + _clamp(step, -abs(temp_diff), abs(temp_diff)), 0.0, 100.0
        )
        sim.send(self.item_id, "temperature_out", str(int(self.temperature * 100.0)))
        _, opt_temp, allowed_max = self._windows()
        if self.temperature > allowed_max:
            sim.send(self.item_id, "meltdown_warning", "1")
            self.meltdown_timer += DT
            if self.meltdown_timer > self.meltdown_delay:
                self.melted_down = True
                self.output = 0.0
                return
        else:
            sim.send(self.item_id, "meltdown_warning", "0")
            self.meltdown_timer = max(0.0, self.meltdown_timer - DT)
        if self.temperature > opt_temp[1]:
            self.fire_timer += DT
            if self.fire_timer >= self.fire_delay:
                self.fires += 1
                self.fire_timer = 0.0
        else:
            self.fire_timer = max(0.0, self.fire_timer - DT)

    def receive(self, pin: str, value: str, sim: Simulator) -> None:
        """set_fissionrate/set_turbineoutput while PowerOn (`Reactor.cs:414-436`)."""
        if pin not in ("set_fissionrate", "set_turbineoutput"):
            if pin == "shutdown":
                self.power_on = False
            return
        if self.record:
            self.commands.append((pin, value))
        ok, val = _parse_float(value)
        if not (self.power_on and ok):
            return
        target = val if math.isnan(val) else _clamp(val, 0.0, 100.0)
        if pin == "set_fissionrate":
            self.sig_fission = target
            self.sig_fission_time = sim.total_time
        else:
            self.sig_turbine = target
            self.sig_turbine_time = sim.total_time


def _adjust(current: float, target: float, speed: float) -> float:
    """Move toward `target` by at most `speed` (`ReactorBase.cs:293-296`)."""
    if target < current:
        return max(target, current - speed)
    return min(target, current + speed)


_FACTORIES: dict[str, Callable[[NodeSpec], Node]] = {
    "Reactor": ReactorNode,
    "PowerContainer": PowerContainerNode,
    "DockingPort": DockingPortNode,
    "Door": DoorNode,
    "Pump": PumpNode,
    "WaterDetector": WaterDetectorNode,
    "MotionSensor": MotionSensorNode,
    "RelayComponent": RelayNode,
    "PowerTransfer": PowerTransferNode,
    "Controller": ControllerNode,
    "Terminal": TerminalNode,
    "Steering": SteeringNode,
    "RegExFindComponent": RegexNode,
    "DelayComponent": DelayNode,
    "XorComponent": lambda s: BooleanNode(s, "xor"),
    "AndComponent": lambda s: BooleanNode(s, "and"),
    "OrComponent": lambda s: BooleanNode(s, "or"),
    "NotComponent": NotNode,
    "SignalCheckComponent": SignalCheckNode,
    "GreaterComponent": GreaterNode,
    "EqualsComponent": EqualsNode,
    "MemoryComponent": MemoryNode,
    "OscillatorComponent": OscillatorNode,
    "AdderComponent": lambda s: ArithmeticNode(s, "add"),
    "SubtractComponent": lambda s: ArithmeticNode(s, "sub"),
    "MultiplyComponent": lambda s: ArithmeticNode(s, "mul"),
    "DivideComponent": lambda s: ArithmeticNode(s, "div"),
}


# ---------------------------------------------------------------------------
# Rooms and the simulator
# ---------------------------------------------------------------------------


@dataclass
class HullState:
    """Water and pressure in one room."""

    spec: HullSpec
    water: float = 0.0
    lethal_pressure: float = 0.0

    @property
    def volume(self) -> float:
        """Room volume, width x height."""
        return float(self.spec.rect[2] * self.spec.rect[3])

    def percentage(self) -> int:
        """water_% as the detector reports it (`WaterDetector.cs:70-75`)."""
        if self.water * self.spec.rect[3] <= 1.0:
            return 0
        return int(_clamp(math.ceil(self.water * 100.0 - 1e-9), 0, 100))

    def surface(self) -> float:
        """Y of the water surface."""
        bottom = self.spec.rect[1] - self.spec.rect[3]
        return bottom + self.water * self.spec.rect[3]


@dataclass
class SimLog:
    """Per-frame samples a scenario asked for."""

    times: list[float] = field(default_factory=list)
    values: dict[str, list[float]] = field(default_factory=dict)


class Simulator:
    """60 fps simulation of the extracted netlist, power first, then items."""

    def __init__(self, source: str | Netlist, *, seed: int | None = 0) -> None:
        """Build fresh nodes; shuffle the update order once when `seed` is given.

        Args:
            source: Submarine XML text or a cached `Netlist`.
            seed: RNG seed for the update order, or `None` for document order.
        """
        netlist = source if isinstance(source, Netlist) else extract_netlist(source)
        self.netlist = netlist
        self.seed = seed
        self.rng = random.Random(seed if seed is not None else 0)
        self.total_time = 0.0
        self.frame = 0
        self.connections = netlist.connections
        self.nodes: dict[int, Node] = {}
        self.by_key: dict[str, Node] = {}
        for spec in netlist.specs:
            node = _FACTORIES[spec.comp_tag](spec)
            self.nodes[spec.item_id] = node
            self.by_key.setdefault(spec.key, node)
        self.hulls: dict[int, HullState] = {
            h.hull_id: HullState(h) for h in netlist.hulls
        }
        self.order: list[Node] = [n for n in self.nodes.values() if n.has_update]
        if seed is not None:
            self.rng.shuffle(self.order)
        for node in self.nodes.values():
            if isinstance(node, MotionSensorNode):
                node.timer = self.rng.uniform(0.0, node.interval)
        self._reactors = self.of_type(ReactorNode)
        self._doors = self.of_type(DoorNode)
        self._shore_ports = [
            node
            for node in self.of_type(DockingPortNode)
            if node.item_id in netlist.shore_ports
        ]
        self.grid_load = 0.0
        self.grid_power = 0.0
        self.shore_supply_kw = 0.0
        self._depth = 0
        self.injections: list[tuple[float, Callable[[Simulator], None]]] = []
        self.on_frame: list[Callable[[Simulator], None]] = []

    # -- lookup ---------------------------------------------------------
    def node(self, key: str) -> Node:
        """Return the node for an item key."""
        node = self.by_key.get(key)
        if node is None:
            raise KeyError(f"No simulated item {key}")
        return node

    def typed[T: Node](self, key: str, cls: type[T]) -> T:
        """Return the node for `key`, checking its type."""
        node = self.node(key)
        if not isinstance(node, cls):
            raise TypeError(f"{key} is {type(node).__name__}, not {cls.__name__}")
        return node

    def of_type[T: Node](self, cls: type[T]) -> list[T]:
        """Return every node of a type, in document order."""
        return [n for n in self.nodes.values() if isinstance(n, cls)]

    def fork(self) -> Simulator:
        """Return an independent copy of the current state (the netlist is shared)."""
        net = self.netlist
        memo: dict[int, object] = {id(net): net, id(net.connections): net.connections}
        for spec in net.specs:
            memo[id(spec)] = spec
        for hull in net.hulls:
            memo[id(hull)] = hull
        return copy.deepcopy(self, memo)

    # -- signals --------------------------------------------------------
    def send(self, source_id: int, pin: str, value: str) -> None:
        """Deliver `value` to every wired peer of `(source_id, pin)` in wire order.

        Raises:
            RecursionError: If one signal passes through `MAX_SIGNAL_DEPTH` parts,
                which means a wiring loop the simulator cannot follow.
        """
        recipients = self.connections.get((source_id, pin))
        if not recipients:
            return
        if self._depth >= MAX_SIGNAL_DEPTH:
            raise RecursionError(
                f"signal loop: {MAX_SIGNAL_DEPTH} parts deep at #{source_id}.{pin}"
            )
        self._depth += 1
        nodes = self.nodes
        for target_id, target_pin in recipients:
            if target_id != source_id:
                nodes[target_id].deliver(target_pin, value, self)
        self._depth -= 1

    def at_random_point(self, action: Callable[[Simulator], None]) -> None:
        """Run `action` during the next frame at a seeded random place in the update order."""
        self.injections.append((self.rng.random(), action))

    # -- stepping -------------------------------------------------------
    def _power(self) -> None:
        """Resolve the grid: the dock supplies first, then the reactor fills the rest.

        A simplification: see the module docstring.
        """
        load = self.grid_load
        docked = any(port.docked for port in self._shore_ports)
        shore = min(self.shore_supply_kw, load) if docked else 0.0
        reactor_out = 0.0
        for reactor in self._reactors:
            reactor_out += reactor.resolve_power(max(load - shore, 0.0))
        self.grid_power = shore + reactor_out

    def _water(self) -> None:
        """Move water through open doors (sea doors have one room)."""
        for node in self._doors:
            if node.open_state <= 0.0:
                continue
            rooms = [self.hulls[h] for h in node.spec.door_hulls if h in self.hulls]
            if len(rooms) == 1:
                room = rooms[0]
                room.water = min(
                    1.0, room.water + SEA_FILL_PER_S * node.open_state * DT
                )
            elif len(rooms) == 2:
                a, b = rooms
                level_a = a.surface()
                level_b = b.surface()
                if abs(level_a - level_b) < 1e-6:
                    continue
                src, dst = (a, b) if level_a > level_b else (b, a)
                moved = min(
                    src.water * src.volume,
                    ROOM_FLOW_PER_S * node.open_state * DT * src.volume,
                )
                src.water -= moved / src.volume
                dst.water = min(1.0, dst.water + moved / dst.volume)

    def step(self) -> None:
        """Advance one 60 fps frame."""
        self._power()
        injections = sorted(self.injections, key=lambda pair: pair[0])
        self.injections = []
        count = len(self.order)
        slots = [int(frac * (count + 1)) for frac, _ in injections]
        k = 0
        for index, node in enumerate(self.order):
            while k < len(injections) and slots[k] <= index:
                injections[k][1](self)
                k += 1
            node.update(self)
        while k < len(injections):
            injections[k][1](self)
            k += 1
        self._water()
        self.total_time += DT
        self.frame += 1
        for hook in self.on_frame:
            hook(self)

    def run(self, seconds: float) -> None:
        """Step for `seconds` of game time."""
        for _ in range(int(round(seconds * FPS))):
            self.step()

    def run_until(self, seconds: float, done: Callable[[Simulator], bool]) -> bool:
        """Step until `done` holds or `seconds` pass; return whether it held."""
        for _ in range(int(round(seconds * FPS))):
            self.step()
            if done(self):
                return True
        return False


def seeds(count: int = 40, base: int = 0) -> Iterable[int]:
    """Return the seeds of `count` shuffled update orders."""
    return range(base, base + count)
