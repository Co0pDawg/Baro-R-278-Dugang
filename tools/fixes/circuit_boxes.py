"""Pack the Dugang's hidden logic groups into unlocked, labelled circuit boxes.

Ported from the Gladius's circuit box fix. Parts and outside pins are matched by
identifier and rect, never by ID, and every part keeps its ID and attributes.

- A wire between two parts of one box becomes the box's backing wire: its
  `nodes` are dropped, as the game saves a contained wire, and the parts link
  it at end 0 (From) and end 1 (To) (`CircuitBoxWire.cs:128-129`).
- Every other wire on a part crosses the box wall. A box input pin carries one
  outside source pin (or several that reach exactly the same part pins), and
  fans out to its parts inside the box; a box output pin carries one part
  output pin (or several that reach exactly the same outside pins). The
  flattened connection graph (`tools.circuitbox.flatten_graph`) is unchanged.
- One wire is kept per pair of joined pins (outside pin or box pin), the one
  saved first on its source pin, which the game sends along first; the others
  are removed. A pin sends a signal once per wire (`Connection.SendSignal`),
  so two wires into one box pin would deliver every signal twice to each part
  behind it. Inside an input pin, the wires to the parts are saved in the
  order the source first sent to each part.
- A kept wire is rerouted at right angles along the wire channels from its
  outside end to the box centre (or between two box centres) and hidden.

Box XML follows a game-saved box (`Content/Items/Assemblies/DockingHatchDelayed.xml`)
and the game source: the game loads a box's children in file order (`CircuitBox.cs:170-193`),
so every `<Component>` comes before the `<Wire>`s that name it,
`backingitemid` is a `slot,index` pair in the box's own container, and a pin
wire inside the box has no backing item. The Dugang's own links carry no `i`:
an end without `i` takes the wire's first free end as its item loads, in file
order, so a box (added last) holds end 1 of a wire to an outside item.
"""

from __future__ import annotations

import collections
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import re
from xml.sax.saxutils import escape as xml_escape

from tools import subnet
from tools.circuitbox import POWER_PINS, is_wire_item
from tools.fixes import wire_channels
from tools.xmltext import (
    IdAllocator,
    ItemBlock,
    XmlEditError,
    apply_replacements,
    build_wire_index,
    detect_newline,
    find_one,
    format_nodes,
    insert_items_before_closing,
    iter_item_blocks,
    remove_block_span,
    remove_pin_link,
    set_attr_in_tag,
    set_wire_nodes,
)

NAME = "circuit_boxes"

Rect = tuple[int, int, int, int]
PinKey = tuple[str, Rect, str]
Point = tuple[float, float]

BOX_WIDTH = 32
BOX_HEIGHT = 32
BOX_CLEARANCE_PX = 4
# Hulls a box may not go in: the two ballast tanks and the airlock.
EXCLUDED_ROOMS = frozenset(
    {"roomname.frontballast", "roomname.rearballast", "roomname.airlock"}
)

# Standing human, from `Content/Characters/Human/Ragdolls/HumanDefaultRagdoll.xml`:
# LimbScale and JointScale 0.5, ColliderHeightFromFloor 140, main collider
# Radius 30 and Height 110. Collider sizes scale by LimbScale
# (`PhysicsBody.cs:438-442`) and the floor gap by JointScale (`Ragdoll.cs:136`);
# a standing collider's centre sits Height/2 + Radius + ColliderHeightFromFloor
# above the floor (`Ragdoll.cs:1574, 1970`): 27.5 + 15 + 70 = 112.5 px.
HUMAN_RAGDOLL = {
    "LimbScale": 0.5,
    "JointScale": 0.5,
    "ColliderHeightFromFloor": 140.0,
    "Radius": 30.0,
    "Height": 110.0,
}
STAND_CENTRE_ABOVE_FLOOR = (
    HUMAN_RAGDOLL["Height"] * HUMAN_RAGDOLL["LimbScale"] / 2
    + HUMAN_RAGDOLL["Radius"] * HUMAN_RAGDOLL["LimbScale"]
    + HUMAN_RAGDOLL["ColliderHeightFromFloor"] * HUMAN_RAGDOLL["JointScale"]
)
# The body checked for headroom runs from the floor to the standing collider's
# top: 112.5 + 27.5 + 15 = 155 px.
BODY_HEIGHT = (
    STAND_CENTRE_ABOVE_FLOOR
    + HUMAN_RAGDOLL["Height"] * HUMAN_RAGDOLL["LimbScale"] / 2
    + HUMAN_RAGDOLL["Radius"] * HUMAN_RAGDOLL["LimbScale"]
)
BODY_HALF_WIDTH = HUMAN_RAGDOLL["Radius"] * HUMAN_RAGDOLL["LimbScale"]
# `ItemPrefab.DefaultInteractDistance` is 120 (`ItemPrefab.cs:630`), checked in
# `Character.CanInteractWith` (`Character.cs:3163-3312`); keep a 20 px margin.
MAX_REACH_PX = 100.0
MAX_WAYPOINT_DISTANCE_PX = 300.0
COMP_CONTAINER_SLOTS = 64
WIRE_CONTAINER_SLOTS = 10
WIRE_CONTAINER_STACK = 32
# The game's box has 10 pins a side; the boxes use signal_in1-8 and signal_out1-8.
MAX_BOX_PINS = 8
DEFAULT_SPRITE_DEPTH = "0.84"
MAX_OUTSIDE_WIRES_PER_PIN = 5
# Sources may share one box input pin only when they reach the same part pins
# and those are all OR inputs (a "0" is ignored) or the sources are buttons
# (one-shot signals).
SHAREABLE_SOURCES = frozenset({"button"})
SHAREABLE_TARGETS = frozenset({"orcomponent"})
SHAREABLE_TARGET_PINS = frozenset({"signal_in1", "signal_in2"})

GRID_DX = 360
GRID_DY = 320
IO_MARGIN_X = 480
LABEL_OFFSET_Y = 380

# Connection panel pin order of the game's `circuitbox` prefab
# (`Content/Items/Electricity/signalitems.xml`), as the game saves it.
_CIRCUITBOX_PANEL_PINS: tuple[tuple[str, str], ...] = (
    *(("input", f"signal_in{n}") for n in range(1, 9)),
    *(("output", f"signal_out{n}") for n in range(1, 9)),
    ("input", "signal_in0"),
    ("input", "signal_in9"),
    ("output", "signal_out0"),
    ("output", "signal_out9"),
)

_STRUCTURE_OPEN_RE = re.compile(
    r'^  <Structure\b(?:[^>"\']|"[^"]*"|\'[^\']*\')*>', re.M
)
_HULL_OPEN_RE = re.compile(r'^  <Hull\b(?:[^>"\']|"[^"]*"|\'[^\']*\')*>', re.M)
_ATTR_RE = re.compile(r'\s([\w.]+)="([^"]*)"')


@dataclass(frozen=True)
class BoxSpec:
    """Content-based specification of one circuit box to create.

    `inputs` lists, per box input pin in order, its label and the outside
    output pins that feed it; `outputs` lists, per box output pin, its label
    and the box's own part output pins that drive it. `sprite_depth` is lower
    (nearer the viewer) than the default where a decoration would hide the box.
    """

    name: str
    summary: str
    rect: Rect
    hull: Rect
    parts: tuple[tuple[str, Rect], ...]
    inputs: tuple[tuple[str, tuple[PinKey, ...]], ...]
    outputs: tuple[tuple[str, tuple[PinKey, ...]], ...]
    sprite_depth: str = DEFAULT_SPRITE_DEPTH


# The boxes themselves are `BOX_SPECS`, at the end of this module.


def _parse_rect(rect_str: str) -> Rect:
    """Parse `"x,y,w,h"` into integer bounds."""
    parts = [int(float(v)) for v in rect_str.split(",")]
    if len(parts) != 4:
        raise XmlEditError(f"Malformed rect string {rect_str!r}")
    return (parts[0], parts[1], parts[2], parts[3])


def rects_overlap(rect_a: Rect, rect_b: Rect, margin: int = 0) -> bool:
    """Return True if two Barotrauma rects `(x, top_y, w, h)` overlap within `margin` px."""
    ax, ay, aw, ah = rect_a
    bx, by, bw, bh = rect_b
    return not (
        ax + aw + margin <= bx
        or bx + bw + margin <= ax
        or ay + margin <= by - bh
        or by + margin <= ay - ah
    )


def _rect_inside(inner: Rect, outer: Rect) -> bool:
    """Return True if Barotrauma rect `inner` lies fully inside rect `outer`."""
    ix, iy, iw, ih = inner
    ox, oy, ow, oh = outer
    return ix >= ox and ix + iw <= ox + ow and iy <= oy and iy - ih >= oy - oh


def contained_ids(blocks: Sequence[ItemBlock]) -> set[int]:
    """Collect item IDs stored inside any item container."""
    contained: set[int] = set()
    for block in blocks:
        for child in block.elem:
            raw = child.get("contained")
            if not raw:
                continue
            for ref in re.split("[,;]", raw):
                if ref:
                    contained.add(int(ref))
    return contained


def solid_structures(text: str) -> list[tuple[int, str, Rect]]:
    """List the sub's solid structures as `(id, identifier, rect)`.

    A structure is solid when its prefab has a body, is not a platform, and the
    instance keeps collision on (`Structure.cs:98-100, 113-115, 122`).

    Args:
        text: Submarine XML text.

    Returns:
        Solid structures in document order.

    Raises:
        XmlEditError: If a structure's identifier has no prefab in the game.
        RuntimeError: If the game's structure prefabs cannot be loaded.
    """
    prefabs = subnet.structure_prefabs()
    solids: list[tuple[int, str, Rect]] = []
    for match in _STRUCTURE_OPEN_RE.finditer(text):
        attrs = dict(_ATTR_RE.findall(match.group(0)))
        identifier = attrs.get("identifier", "")
        prefab = prefabs.get(identifier.lower())
        if prefab is None:
            raise XmlEditError(f"No structure prefab for {identifier!r}")
        if not prefab["body"] or prefab["platform"]:
            continue
        if attrs.get("DisableCollision", "False").lower() == "true":
            continue
        solids.append((int(attrs["ID"]), identifier, _parse_rect(attrs["rect"])))
    return solids


def hulls(text: str) -> list[tuple[Rect, str]]:
    """List the sub's hulls as `(rect, lower-case RoomName)`."""
    found: list[tuple[Rect, str]] = []
    for match in _HULL_OPEN_RE.finditer(text):
        attrs = dict(_ATTR_RE.findall(match.group(0)))
        room = attrs.get("RoomName") or attrs.get("roomname") or ""
        found.append((_parse_rect(attrs["rect"]), room.lower()))
    return found


def path_waypoints(text: str) -> list[tuple[int, int, int]]:
    """List the sub's walking waypoints as `(id, x, y)`.

    Keeps top-level `<WayPoint spawn="Path">` elements that are not on a ladder.

    Args:
        text: Submarine XML text.

    Returns:
        Waypoints in document order.
    """
    points: list[tuple[int, int, int]] = []
    for match in re.finditer(r"^  <WayPoint\b[^>]*>", text, re.M):
        attrs = dict(_ATTR_RE.findall(match.group(0)))
        if attrs.get("spawn") != "Path" or attrs.get("ladders"):
            continue
        points.append((int(attrs["ID"]), int(attrs["x"]), int(attrs["y"])))
    return points


@dataclass(frozen=True)
class StandPoint:
    """Where a standing crew member reaches a box from."""

    point: tuple[float, float]
    distance: float
    hull: Rect
    waypoint: tuple[int, int, int]


def _floor_y(hull: Rect, x: float, solids: Sequence[Rect]) -> float:
    """Return the walkable floor height at `x` in `hull`.

    The floor is the top of a solid structure that the hull's bottom edge runs
    through at `x`, or the hull's bottom edge when there is none.
    """
    bottom = hull[1] - hull[3]
    tops = [
        s[1]
        for s in solids
        if s[0] <= x <= s[0] + s[2] and s[1] - s[3] <= bottom <= s[1]
    ]
    return float(max([bottom, *tops]))


def _segment_hits_rect(a: Point, b: Point, rect: Rect) -> bool:
    """Return True if segment `a`-`b` touches Barotrauma rect `(x, top, w, h)`."""
    x0, x1 = rect[0], rect[0] + rect[2]
    y0, y1 = rect[1] - rect[3], rect[1]
    lo, hi = 0.0, 1.0
    for start, delta, low, high in (
        (a[0], b[0] - a[0], x0, x1),
        (a[1], b[1] - a[1], y0, y1),
    ):
        if delta == 0:
            if not low <= start <= high:
                return False
            continue
        t0, t1 = (low - start) / delta, (high - start) / delta
        lo, hi = max(lo, min(t0, t1)), min(hi, max(t0, t1))
        if lo > hi:
            return False
    return True


def find_stand_point(
    box_rect: Rect,
    hull_rects: Sequence[Rect],
    solids: Sequence[Rect],
    waypoints: Sequence[tuple[int, int, int]],
    excluded: Sequence[Rect] = (),
) -> StandPoint | None:
    """Find the nearest point a standing crew member can open a box from.

    A stand point `(x, floor + 112.5)` qualifies when: it lies in a hull not in
    `excluded`; a body `BODY_HEIGHT` tall and `2 * BODY_HALF_WIDTH` wide on that
    floor overlaps no solid structure; it is at most `MAX_REACH_PX` from the
    box centre; the line to the box centre crosses no solid structure (the
    game's visibility check, `Character.cs:3308-3312`); and a walking waypoint
    in the same hull is within `MAX_WAYPOINT_DISTANCE_PX`.

    Args:
        box_rect: The box's rect.
        hull_rects: Every hull rect of the sub.
        solids: Rects of the solid structures.
        waypoints: Walking waypoints from `path_waypoints`.
        excluded: Hull rects a crew member does not stand in.

    Returns:
        The nearest qualifying stand point, or `None`.
    """
    centre = (box_rect[0] + box_rect[2] / 2.0, box_rect[1] - box_rect[3] / 2.0)
    best: StandPoint | None = None
    for hull in hull_rects:
        if hull in excluded:
            continue
        x_lo = max(hull[0], int(centre[0] - MAX_REACH_PX))
        x_hi = min(hull[0] + hull[2], int(centre[0] + MAX_REACH_PX))
        for x in range(x_lo, x_hi + 1):
            floor = _floor_y(hull, x, solids)
            point = (float(x), floor + STAND_CENTRE_ABOVE_FLOOR)
            if not hull[1] - hull[3] <= point[1] <= hull[1]:
                continue
            dist = ((point[0] - centre[0]) ** 2 + (point[1] - centre[1]) ** 2) ** 0.5
            if dist > MAX_REACH_PX or (best is not None and dist >= best.distance):
                continue
            body = (
                round(x - BODY_HALF_WIDTH),
                round(floor + BODY_HEIGHT),
                round(2 * BODY_HALF_WIDTH),
                round(BODY_HEIGHT),
            )
            if any(rects_overlap(body, s) for s in solids):
                continue
            if any(_segment_hits_rect(point, centre, s) for s in solids):
                continue
            near = [
                wp
                for wp in waypoints
                if hull[0] <= wp[1] <= hull[0] + hull[2]
                and hull[1] - hull[3] <= wp[2] <= hull[1]
                and ((wp[1] - x) ** 2 + (wp[2] - point[1]) ** 2) ** 0.5
                <= MAX_WAYPOINT_DISTANCE_PX
            ]
            if not near:
                continue
            nearest = min(
                near, key=lambda wp: (wp[1] - x) ** 2 + (wp[2] - point[1]) ** 2
            )
            best = StandPoint(point, dist, hull, nearest)
    return best


def placement_obstacles(
    blocks: Sequence[ItemBlock], skip: set[int]
) -> list[tuple[str, Rect]]:
    """Return `(name, rect)` of every item a box must keep clear of.

    Wires, contained items, decals and the items in `skip` are not obstacles.
    """
    contained = contained_ids(blocks)
    return [
        (f"{b.identifier}#{b.item_id}", b.rect)
        for b in blocks
        if b.item_id not in contained
        and b.item_id not in skip
        and not is_wire_item(b.elem)
        and "decal" not in b.identifier
    ]


def check_placement(
    spec: BoxSpec,
    hull_list: Sequence[tuple[Rect, str]],
    obstacles: Sequence[tuple[str, Rect]],
    solids: Sequence[tuple[int, str, Rect]],
    waypoints: Sequence[tuple[int, int, int]],
) -> None:
    """Raise unless the box sits in a crew hull, in reach, clear of items and walls.

    Raises:
        XmlEditError: On any broken placement rule.
    """
    rect = spec.rect
    label = f"Box {spec.name!r} at {rect}"
    rooms = {hull_rect: room for hull_rect, room in hull_list}
    excluded = [h for h, room in hull_list if room in EXCLUDED_ROOMS]
    if spec.hull not in rooms:
        raise XmlEditError(f"{label}: no Hull with rect {spec.hull}")
    if spec.hull in excluded:
        raise XmlEditError(f"{label}: {rooms[spec.hull]} is not a crew hull")
    if (rect[2], rect[3]) != (BOX_WIDTH, BOX_HEIGHT):
        raise XmlEditError(f"{label} is not {BOX_WIDTH}x{BOX_HEIGHT}")
    if not _rect_inside(rect, spec.hull):
        raise XmlEditError(f"{label} is not inside its hull {spec.hull}")
    for name, other in obstacles:
        if rects_overlap(rect, other, margin=BOX_CLEARANCE_PX):
            raise XmlEditError(
                f"{label} violates {BOX_CLEARANCE_PX} px clearance against {name}@{other}"
            )
    for solid_id, solid_identifier, solid_rect in solids:
        if rects_overlap(rect, solid_rect):
            raise XmlEditError(
                f"{label} overlaps solid structure "
                f"{solid_identifier}#{solid_id}@{solid_rect}"
            )
    solid_rects = [s[2] for s in solids]
    hull_rects = [h for h, _ in hull_list]
    if find_stand_point(rect, hull_rects, solid_rects, waypoints, excluded) is None:
        raise XmlEditError(
            f"{label} is out of reach: no stand point for a standing crew member"
        )


@dataclass(frozen=True)
class _End:
    """One end of a wire: the item, its pin name and kind (input or output)."""

    item_id: int
    pin: str
    kind: str


@dataclass
class _BoxPlan:
    """Resolved construction plan for one circuit box."""

    spec: BoxSpec
    box_id: int
    parts: list[ItemBlock]
    cb_id: dict[int, int]
    # Outside source pin -> box input pin; box input pin -> part input pins.
    in_pin: dict[tuple[int, str], str] = field(default_factory=dict)
    in_targets: dict[str, set[tuple[int, str]]] = field(default_factory=dict)
    in_sources: dict[str, list[tuple[int, str]]] = field(default_factory=dict)
    # Part output pin -> box output pin, and each box output pin's part pins.
    out_pin: dict[tuple[int, str], str] = field(default_factory=dict)
    out_sources: dict[str, list[tuple[int, str]]] = field(default_factory=dict)
    # (wire id, prefab, from part id, from pin, to part id, to pin).
    internal: list[tuple[int, str, int, str, int, str]] = field(default_factory=list)
    # Box pin -> kept outside wire IDs (each with the end index the box holds).
    pin_wires: dict[str, list[tuple[int, int]]] = field(
        default_factory=lambda: collections.defaultdict(list)
    )
    pin_prefab: dict[str, str] = field(default_factory=dict)

    @property
    def center(self) -> Point:
        """Return the box's centre in sub coordinates."""
        x, y, w, h = self.spec.rect
        return (x + w / 2.0, y - h / 2.0)

    def labels(self) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        """Return `(pin, label)` lists of the used input and output pins."""
        ins = [(f"signal_in{n}", lbl) for n, (lbl, _) in enumerate(self.spec.inputs, 1)]
        outs = [
            (f"signal_out{n}", lbl) for n, (lbl, _) in enumerate(self.spec.outputs, 1)
        ]
        return ins, outs


def wire_ends(blocks: Sequence[ItemBlock]) -> dict[int, list[_End]]:
    """Map each wire ID to the `_End`s that link it, in file order."""
    ends: dict[int, list[_End]] = collections.defaultdict(list)
    for block in blocks:
        panel = block.elem.find("ConnectionPanel")
        if panel is None:
            continue
        for pin in panel:
            if pin.tag not in ("input", "output"):
                continue
            for link in pin.findall("link"):
                raw_w = link.get("w")
                if raw_w is None:
                    raise XmlEditError(
                        f"{block.identifier}#{block.item_id}.{pin.get('name')} has a "
                        "link without w"
                    )
                ends[int(raw_w)].append(
                    _End(block.item_id, pin.get("name") or "", pin.tag)
                )
    return ends


def link_positions(
    blocks: Sequence[ItemBlock],
) -> dict[tuple[int, str], dict[int, int]]:
    """Map each `(item ID, pin)` to `{wire ID: position among the pin's links}`."""
    found: dict[tuple[int, str], dict[int, int]] = {}
    for block in blocks:
        panel = block.elem.find("ConnectionPanel")
        if panel is None:
            continue
        for pin in panel:
            if pin.tag in ("input", "output"):
                found[(block.item_id, pin.get("name") or "")] = {
                    int(link.get("w") or "0"): n
                    for n, link in enumerate(pin.findall("link"))
                }
    return found


def _pin_id(blocks: Sequence[ItemBlock], key: PinKey, label: str) -> tuple[int, str]:
    """Resolve a `(identifier, rect, pin)` key to `(item ID, pin)`."""
    identifier, rect, pin = key
    block = find_one(blocks, identifier=identifier, rect=rect, label=label)
    return (block.item_id, pin)


def _describe(by_id: Mapping[int, ItemBlock], end: tuple[int, str]) -> str:
    """Return `identifier@x,y.pin` for an item pin."""
    block = by_id[end[0]]
    return f"{block.identifier}@{block.rect[0]},{block.rect[1]}.{end[1]}"


def _plan_pins(
    plan: _BoxPlan,
    blocks: Sequence[ItemBlock],
    by_id: Mapping[int, ItemBlock],
    in_targets: Mapping[tuple[int, str], set[tuple[int, str]]],
    out_targets: Mapping[tuple[int, str], set[tuple[int, str]]],
) -> None:
    """Map the box's spec pins onto its crossing wires.

    Raises:
        XmlEditError: If a spec pin has no wire, a crossing wire has no spec
            pin, two sources or parts on one pin do not reach the same pins,
            a shared input pin is not shareable, or a pin limit is exceeded.
    """
    spec = plan.spec
    if len(spec.inputs) > MAX_BOX_PINS or len(spec.outputs) > MAX_BOX_PINS:
        raise XmlEditError(
            f"{spec.name} needs {len(spec.inputs)} inputs and {len(spec.outputs)} "
            f"outputs > {MAX_BOX_PINS}"
        )
    for n, (label, keys) in enumerate(spec.inputs, start=1):
        pin = f"signal_in{n}"
        targets: set[tuple[int, str]] | None = None
        for key in keys:
            source = _pin_id(blocks, key, f"{spec.name} input {label!r}")
            if source not in in_targets:
                raise XmlEditError(
                    f"{spec.name}: input {_describe(by_id, source)} has no wire "
                    "to the box"
                )
            if source in plan.in_pin:
                raise XmlEditError(
                    f"{spec.name}: input {_describe(by_id, source)} is on two pins"
                )
            if targets is not None and in_targets[source] != targets:
                raise XmlEditError(
                    f"{spec.name} pin {pin}: {_describe(by_id, source)} reaches "
                    "other part pins than the other sources on the pin"
                )
            targets = in_targets[source]
            plan.in_pin[source] = pin
            plan.in_sources.setdefault(pin, []).append(source)
        if len(keys) > 1 and targets is not None:
            shareable = all(
                by_id[source[0]].identifier in SHAREABLE_SOURCES
                for source in plan.in_sources[pin]
            ) or all(
                by_id[t[0]].identifier in SHAREABLE_TARGETS
                and t[1] in SHAREABLE_TARGET_PINS
                for t in targets
            )
            if not shareable:
                raise XmlEditError(f"{spec.name} pin {pin} may not be shared")
        plan.in_targets[pin] = set(targets or ())
    for source in sorted(in_targets):
        if source not in plan.in_pin:
            raise XmlEditError(
                f"{spec.name}: wire from unlisted {_describe(by_id, source)}"
            )

    for n, (label, keys) in enumerate(spec.outputs, start=1):
        pin = f"signal_out{n}"
        reached: set[tuple[int, str]] | None = None
        sources: list[tuple[int, str]] = []
        for key in keys:
            part_pin = _pin_id(blocks, key, f"{spec.name} output {label!r}")
            if part_pin not in out_targets:
                raise XmlEditError(
                    f"{spec.name}: output {_describe(by_id, part_pin)} has no wire "
                    "out of the box"
                )
            if part_pin in plan.out_pin:
                raise XmlEditError(
                    f"{spec.name}: output {_describe(by_id, part_pin)} is on two pins"
                )
            if reached is not None and out_targets[part_pin] != reached:
                raise XmlEditError(
                    f"{spec.name} pin {pin}: {_describe(by_id, part_pin)} reaches "
                    "other outside pins than the other parts on the pin"
                )
            reached = out_targets[part_pin]
            plan.out_pin[part_pin] = pin
            sources.append(part_pin)
        plan.out_sources[pin] = sources
    for part_pin in sorted(out_targets):
        if part_pin not in plan.out_pin:
            raise XmlEditError(
                f"{spec.name}: wire to the outside from unlisted "
                f"{_describe(by_id, part_pin)}"
            )


def _strip_holdable_attached(block_text: str) -> str:
    """Remove `Attached="..."` from a moved part's `<Holdable>`, as the game saves it."""
    holdable_re = re.compile(r"<Holdable\b(?:[^>\"']|\"[^\"]*\"|'[^']*')*>")
    matches = list(holdable_re.finditer(block_text))
    if len(matches) != 1:
        raise XmlEditError(f"Expected 1 <Holdable> tag, found {len(matches)}")
    match = matches[0]
    new_tag = re.sub(r'\sAttached="[^"]*"', "", match.group(0), count=1)
    return block_text[: match.start()] + new_tag + block_text[match.end() :]


def _rewrite_panel_links(
    block_text: str,
    pin_links: Mapping[str, Sequence[tuple[int, int]]],
    newline: str,
) -> str:
    """Replace every `<link>` in a `<ConnectionPanel>` with `pin_links`.

    Args:
        block_text: `<Item>` XML text.
        pin_links: `{pin_name: [(wire_id, end_index)]}`; other pins end up empty.
        newline: Line ending sequence.

    Returns:
        Updated `<Item>` XML text, links in the given order.

    Raises:
        XmlEditError: If the panel is missing or ambiguous.
    """
    cp_re = re.compile(r"(<ConnectionPanel\b[^>]*>)(.*?)(</ConnectionPanel>)", re.S)
    cp_matches = list(cp_re.finditer(block_text))
    if len(cp_matches) != 1:
        raise XmlEditError(f"Expected 1 <ConnectionPanel>, found {len(cp_matches)}")
    cp_match = cp_matches[0]
    pin_re = re.compile(
        r'^(?P<indent>[ \t]*)<(?P<tag>input|output)\s+name="(?P<name>[^"]+)"'
        r"(?:\s*/>|>(?P<body>.*?)</(?P=tag)>)",
        re.M | re.S,
    )

    def _replace_pin(match: re.Match[str]) -> str:
        indent, tag, name = (
            match.group("indent"),
            match.group("tag"),
            match.group("name"),
        )
        entries = pin_links.get(name, ())
        if not entries:
            return f'{indent}<{tag} name="{name}" />'
        lines = [f'{indent}  <link w="{wid}" i="{idx}" />' for wid, idx in entries]
        body = newline.join(lines)
        return f'{indent}<{tag} name="{name}">{newline}{body}{newline}{indent}</{tag}>'

    new_body = pin_re.sub(_replace_pin, cp_match.group(2))
    return block_text[: cp_match.start(2)] + new_body + block_text[cp_match.end(2) :]


def _strip_wire_nodes(block_text: str) -> str:
    """Drop the world-space `nodes` attribute from a wire that moves into a box."""
    wire_re = re.compile(r"<Wire\b(?:[^>\"']|\"[^\"]*\"|'[^']*')*>")
    matches = list(wire_re.finditer(block_text))
    if len(matches) != 1:
        raise XmlEditError(f"Expected 1 <Wire> tag, found {len(matches)}")
    match = matches[0]
    new_tag = re.sub(r'\snodes="[^"]*"', "", match.group(0))
    return block_text[: match.start()] + new_tag + block_text[match.end() :]


def _grid_layout(
    part_ids: Sequence[int],
    internal: Sequence[tuple[int, str, int, str, int, str]],
) -> tuple[dict[int, tuple[int, int]], int, int, int]:
    """Lay parts out left to right in signal order on a grid inside the box.

    Returns:
        `(positions, min_x, max_x, max_y)` with one unique point per part.
    """
    preds: dict[int, set[int]] = {pid: set() for pid in part_ids}
    succs: dict[int, set[int]] = {pid: set() for pid in part_ids}
    for _, _, src, _, dst, _ in internal:
        if src != dst:
            preds[dst].add(src)
            succs[src].add(dst)
    order = {pid: idx for idx, pid in enumerate(part_ids)}
    remaining = set(part_ids)
    column: dict[int, int] = {}
    while remaining:
        ready = sorted(
            (pid for pid in remaining if not preds[pid] & remaining),
            key=lambda pid: order[pid],
        )
        if not ready:
            ready = [
                min(
                    remaining, key=lambda pid: (len(preds[pid] & remaining), order[pid])
                )
            ]
        for pid in ready:
            placed = [column[p] for p in preds[pid] if p in column]
            column[pid] = max(placed) + 1 if placed else 0
            remaining.remove(pid)
    # Pull constant sources (memory parts) next to their consumers.
    for pid in part_ids:
        if not preds[pid] and succs[pid]:
            nearest = min(column[s] for s in succs[pid])
            if nearest > 1:
                column[pid] = nearest - 1
    columns: dict[int, list[int]] = collections.defaultdict(list)
    for pid in part_ids:
        columns[column[pid]].append(pid)
    keys = sorted(columns)
    x_offset = -((len(keys) - 1) * GRID_DX) // 2
    positions: dict[int, tuple[int, int]] = {}
    max_y = 0
    for c_idx, key in enumerate(keys):
        nodes = columns[key]
        y_top = ((len(nodes) - 1) * GRID_DY) // 2
        max_y = max(max_y, y_top)
        for r_idx, pid in enumerate(nodes):
            positions[pid] = (x_offset + c_idx * GRID_DX, y_top - r_idx * GRID_DY)
    return positions, x_offset, x_offset + (len(keys) - 1) * GRID_DX, max_y


def _contained_attr(slots: Sequence[Sequence[int]], total: int) -> str:
    """Format an `<ItemContainer contained="...">` value (`,` slots, `;` stacks)."""
    if len(slots) > total:
        raise XmlEditError(f"Container overflow: {len(slots)} slots > {total}")
    return ",".join(
        ";".join(str(iid) for iid in slots[n]) if n < len(slots) else ""
        for n in range(total)
    )


def _render_box(
    plan: _BoxPlan,
    wire_slots: Sequence[Sequence[int]],
    cb_wires: Sequence[tuple[str, str, str, str, str, str]],
    newline: str,
) -> str:
    """Render one `<Item identifier="circuitbox">` block in game-saved form.

    Args:
        plan: The box plan.
        wire_slots: Backing wire IDs per wire-container slot.
        cb_wires: `(backingitemid, prefab, from_name, from_target, to_name,
            to_target)` per `<Wire>`, in order.
        newline: Line ending sequence.

    Returns:
        The `<Item>` block text.
    """
    bx, by, bw, bh = plan.spec.rect
    part_ids = [b.item_id for b in plan.parts]
    positions, min_x, max_x, max_y = _grid_layout(part_ids, plan.internal)
    if len(set(positions.values())) != len(positions):
        raise XmlEditError(f"Box {plan.spec.name!r} has stacked components")

    lines = [
        f'  <Item name="" identifier="circuitbox" ID="{plan.box_id}" '
        f'markedfordeconstruction="false" rect="{bx},{by},{bw},{bh}" '
        'NonInteractable="False" NonPlayerTeamInteractable="False" AllowSwapping="True" '
        'Rotation="0" ImpactTolerance="0" ImpactDamage="0" ImpactDamageProbability="1" '
        'Scale="0.5" SpriteColor="255,255,255,255" InventoryIconColor="255,255,255,255" '
        'ContainerColor="255,255,255,255" OffsetOnSelectedMultiplier="1" '
        'HasBeenInstantiatedOnce="True" InvulnerableToDamage="False" Tags="smallitem" '
        'DisplaySideBySideWhenLinked="False" DisallowedUpgrades="" '
        f'SpriteDepth="{plan.spec.sprite_depth}" '
        'HiddenInGame="False" conditionpercentage="100">',
        '    <Holdable Attached="True" DisallowAttachingOverTags="" '
        'DisallowAttachingOverSize="0,0" EquipRotationDegrees="90" '
        'EquipRotationDuration="0.15" SpriteDepthWhenDropped="0.55" '
        'MsgWhenDropped="ItemMsgPickupSelect" CanBeUnheld="True" PickingTime="5" '
        'CanBePicked="True" LockGuiFramePosition="False" GuiFrameOffset="0,0" '
        'AllowInGameEditing="True" Msg="ItemMsgDetachWrench">',
        '      <requireditem items="deattachtool,wrench" type="Equipped" '
        'characterinventoryslottype="None" optional="false" ignoreineditor="false" '
        'excludebroken="true" requireempty="false" excludefullcondition="false" '
        'targetslot="-1" allowvariants="true" rotation="0" setactive="false" '
        'excludedidentifiers="multitool" />',
        "    </Holdable>",
        '    <ConnectionPanel Locked="False" PickingTime="0" CanBePicked="False" '
        'LockGuiFramePosition="False" GuiFrameOffset="0,0" AllowInGameEditing="True" '
        'Msg="ItemMsgRewireScrewdriver">',
        '      <requireditem items="screwdriver" type="Equipped" '
        'characterinventoryslottype="None" optional="false" ignoreineditor="false" '
        'excludebroken="true" requireempty="false" excludefullcondition="false" '
        'targetslot="-1" allowvariants="true" rotation="0" setactive="false" />',
    ]
    for tag, pin_name in _CIRCUITBOX_PANEL_PINS:
        links = sorted(plan.pin_wires.get(pin_name, ()))
        if not links:
            lines.append(f'      <{tag} name="{pin_name}" />')
            continue
        lines.append(f'      <{tag} name="{pin_name}">')
        lines.extend(f'        <link w="{wid}" i="{idx}" />' for wid, idx in links)
        lines.append(f"      </{tag}>")
    lines.append("    </ConnectionPanel>")
    comp_slots = [[pid] for pid in part_ids]
    for slots, total in (
        (comp_slots, COMP_CONTAINER_SLOTS),
        (wire_slots, WIRE_CONTAINER_SLOTS),
    ):
        lines.append(
            '    <ItemContainer QuickUseMovesItemsInside="False" ContainableRestrictions="" '
            'AutoFill="True" PickingTime="0" CanBePicked="False" '
            'LockGuiFramePosition="False" GuiFrameOffset="0,0" AllowInGameEditing="True" '
            f'Msg="" contained="{_contained_attr(slots, total)}" ExtraStackSize="0" />'
        )
    lines.append(
        '    <CircuitBox Locked="False" PickingTime="0" CanBePicked="False" '
        'LockGuiFramePosition="False" GuiFrameOffset="0,0" AllowInGameEditing="True" '
        'Msg="ItemMsgInteractSelect">'
    )
    lines.append(
        '      <requireditem items="idcard" type="Picked" '
        'characterinventoryslottype="None" optional="false" ignoreineditor="true" '
        'excludebroken="true" requireempty="false" excludefullcondition="false" '
        'targetslot="-1" allowvariants="true" rotation="0" setactive="false" '
        'msg="itemmsgunauthorizedaccess" />'
    )
    in_labels, out_labels = plan.labels()
    for node, x_pos, pins in (
        ("InputNode", min_x - IO_MARGIN_X, in_labels),
        ("OutputNode", max_x + IO_MARGIN_X, out_labels),
    ):
        lines.append(f'      <{node} pos="{x_pos},0">')
        lines.extend(
            f'        <ConnectionLabelOverride name="{pin}" value="{xml_escape(lbl)}" />'
            for pin, lbl in pins
        )
        lines.append(f"      </{node}>")
    # Every <Component> before every <Wire> (CircuitBox.cs:170-193).
    for slot_idx, pid in enumerate(part_ids):
        cx, cy = positions[pid]
        lines.append(
            f'      <Component id="{plan.cb_id[pid]}" position="{cx},{cy}" '
            f'backingitemid="{slot_idx},0" usedresource="fpgacircuit" />'
        )
    for wire_idx, (backing, prefab, f_name, f_tgt, t_name, t_tgt) in enumerate(
        cb_wires
    ):
        lines.append(
            f'      <Wire id="{wire_idx}" backingitemid="{backing}" prefab="{prefab}">'
        )
        lines.append(f'        <From name="{f_name}" target="{f_tgt}" />')
        lines.append(f'        <To name="{t_name}" target="{t_tgt}" />')
        lines.append("      </Wire>")
    lines.append(
        f'      <Label id="0" color="#7ED3E0" position="0,{max_y + LABEL_OFFSET_Y}" '
        f'size="1600,220" header="{xml_escape(plan.spec.name)}" '
        f'body="{xml_escape(plan.spec.summary)}" />'
    )
    lines.append("    </CircuitBox>")
    lines.append("    <itemstats />")
    lines.append("  </Item>")
    return newline.join(lines)


def _end_node(block: ItemBlock, item: ItemBlock) -> tuple[Point, str]:
    """Return the wire node at `item`'s end and its exact `nodes` text.

    The end is whichever of the first and last node is nearer the item's
    centre.

    Raises:
        XmlEditError: If the wire has fewer than two nodes.
    """
    wire = block.elem.find("Wire")
    raw = (wire.get("nodes") if wire is not None else None) or ""
    tokens = [tok for tok in raw.split(";") if tok]
    if len(tokens) < 4 or len(tokens) % 2:
        raise XmlEditError(f"Wire #{block.item_id} has malformed nodes {raw!r}")
    first = (float(tokens[0]), float(tokens[1]))
    last = (float(tokens[-2]), float(tokens[-1]))
    cx, cy = item.center
    if (first[0] - cx) ** 2 + (first[1] - cy) ** 2 <= (last[0] - cx) ** 2 + (
        last[1] - cy
    ) ** 2:
        return first, f"{tokens[0]};{tokens[1]}"
    return last, f"{tokens[-2]};{tokens[-1]}"


def apply(text: str) -> str:
    """Move every group in `BOX_SPECS` into its circuit box.

    Args:
        text: Submarine XML text after the logic fixes.

    Returns:
        Updated XML text with the new `circuitbox` items and an unchanged
        flattened connection graph.

    Raises:
        XmlEditError: If a circuit box already exists, a part is missing,
            contained or in two boxes, the wiring differs from the spec, a pin
            or container limit is exceeded, a route fails, or a box placement
            rule is broken.
    """
    nl = detect_newline(text)
    blocks = iter_item_blocks(text)
    by_id = {b.item_id: b for b in blocks}
    order = {b.item_id: n for n, b in enumerate(blocks)}
    for block in blocks:
        if block.identifier == "circuitbox":
            raise XmlEditError(f"{NAME} already applied: circuit box at {block.xy}")
    contained = contained_ids(blocks)
    wires_by_id, _ = build_wire_index(blocks)
    ends_by_wire = wire_ends(blocks)
    link_pos = link_positions(blocks)

    alloc = IdAllocator(text)
    plans: list[_BoxPlan] = []
    part_box: dict[int, _BoxPlan] = {}
    for spec in BOX_SPECS:
        parts = [
            find_one(
                blocks,
                identifier=idf,
                rect=rect,
                label=f"{spec.name} part {idf}@{rect}",
            )
            for idf, rect in spec.parts
        ]
        plan = _BoxPlan(
            spec=spec,
            box_id=alloc.next_id(),
            parts=parts,
            cb_id={b.item_id: n for n, b in enumerate(parts)},
        )
        for part in parts:
            if part.item_id in contained:
                raise XmlEditError(
                    f"{spec.name} part #{part.item_id} is already contained"
                )
            if part.item_id in part_box:
                raise XmlEditError(f"{spec.name} shares parts with another box")
            part_box[part.item_id] = plan
        plans.append(plan)

    # Classify every wire on a part: inside one box, or crossing a box wall.
    in_targets: dict[int, dict[tuple[int, str], set[tuple[int, str]]]] = {
        p.box_id: collections.defaultdict(set) for p in plans
    }
    out_targets: dict[int, dict[tuple[int, str], set[tuple[int, str]]]] = {
        p.box_id: collections.defaultdict(set) for p in plans
    }
    crossing: list[tuple[int, _End, _End]] = []
    for wid in sorted(ends_by_wire):
        ends = ends_by_wire[wid]
        boxed = [e for e in ends if e.item_id in part_box]
        if not boxed:
            continue
        owner = part_box[boxed[0].item_id].spec.name
        if len(ends) != 2 or wid not in wires_by_id:
            raise XmlEditError(f"{owner}: wire #{wid} does not have two ends")
        if any(e.pin in POWER_PINS for e in ends):
            raise XmlEditError(f"{owner}: wire #{wid} carries power")
        src, dst = sorted(ends, key=lambda e: e.kind != "output")
        if (src.kind, dst.kind) != ("output", "input"):
            raise XmlEditError(f"{owner}: wire #{wid} is not output to input")
        src_plan, dst_plan = part_box.get(src.item_id), part_box.get(dst.item_id)
        if src_plan is not None and src_plan is dst_plan:
            src_plan.internal.append(
                (
                    wid,
                    wires_by_id[wid].identifier,
                    src.item_id,
                    src.pin,
                    dst.item_id,
                    dst.pin,
                )
            )
            continue
        crossing.append((wid, src, dst))
        if dst_plan is not None:
            in_targets[dst_plan.box_id][(src.item_id, src.pin)].add(
                (dst.item_id, dst.pin)
            )
        if src_plan is not None:
            out_targets[src_plan.box_id][(src.item_id, src.pin)].add(
                (dst.item_id, dst.pin)
            )
    for plan in plans:
        _plan_pins(
            plan, blocks, by_id, in_targets[plan.box_id], out_targets[plan.box_id]
        )

    # One kept wire per pair of joined pins; a box pin stands for its parts.
    Phys = tuple[int, str]
    pairs: dict[tuple[Phys, Phys], list[tuple[int, _End, _End]]] = (
        collections.defaultdict(list)
    )
    for wid, src, dst in crossing:
        src_plan, dst_plan = part_box.get(src.item_id), part_box.get(dst.item_id)
        phys_src = (
            (src_plan.box_id, src_plan.out_pin[(src.item_id, src.pin)])
            if src_plan is not None
            else (src.item_id, src.pin)
        )
        phys_dst = (
            (dst_plan.box_id, dst_plan.in_pin[(src.item_id, src.pin)])
            if dst_plan is not None
            else (dst.item_id, dst.pin)
        )
        pairs[(phys_src, phys_dst)].append((wid, src, dst))

    plan_by_box = {p.box_id: p for p in plans}
    box_order = {p.box_id: len(blocks) + n for n, p in enumerate(plans)}
    moved_wires = {wid for wid, _, _ in crossing} | {
        w[0] for p in plans for w in p.internal
    }
    horizontal, vertical = wire_channels.channels(blocks, moved_wires)
    router = wire_channels.Router(horizontal, vertical)

    replacements: list[tuple[int, int, str]] = []
    device_text: dict[int, str] = {}
    for (phys_src, phys_dst), group in sorted(pairs.items()):
        # Keep the wire its source pin sends on first (`Connection.SendSignal`
        # walks a pin's wires in saved order).
        kept_wid, kept_src, kept_dst = min(
            group, key=lambda g: (link_pos[(g[1].item_id, g[1].pin)][g[0]], g[0])
        )
        for wid, src, dst in group:
            if wid == kept_wid:
                continue
            replacements.append(remove_block_span(text, wires_by_id[wid]))
            for end in (src, dst):
                if end.item_id not in part_box:
                    current = device_text.get(end.item_id, by_id[end.item_id].text)
                    device_text[end.item_id] = remove_pin_link(current, end.pin, wid)
        # Node 0 sits at the end that loads first (file order; boxes come last).
        route_ends: list[tuple[int, Phys, Point, str | None]] = []
        for phys, orig in ((phys_src, kept_src), (phys_dst, kept_dst)):
            if phys[0] in plan_by_box:
                route_ends.append(
                    (box_order[phys[0]], phys, plan_by_box[phys[0]].center, None)
                )
            else:
                point, token = _end_node(wires_by_id[kept_wid], by_id[orig.item_id])
                route_ends.append((order[orig.item_id], phys, point, token))
        route_ends.sort(key=lambda e: e[0])
        for index, (_, phys, _, _) in enumerate(route_ends):
            if phys[0] in plan_by_box:
                box = plan_by_box[phys[0]]
                box.pin_wires[phys[1]].append((kept_wid, index))
                box.pin_prefab.setdefault(phys[1], wires_by_id[kept_wid].identifier)
        a, b = route_ends[0][2], route_ends[1][2]
        if a == b:
            raise XmlEditError(f"Wire #{kept_wid}: both ends at {a}")
        path = router.route(a, b)
        wire_channels.check_path(path)
        if path[0] != a or path[-1] != b:
            raise XmlEditError(f"Wire #{kept_wid}: route moved an end")
        new_text = set_wire_nodes(wires_by_id[kept_wid].text, path)
        new_tokens = format_nodes(path).split(";")
        for (_, _, _, end_token), at in ((route_ends[0], 0), (route_ends[1], -2)):
            joined = ";".join(new_tokens[at : at + 2 or None])
            if end_token is not None and joined != end_token:
                raise XmlEditError(f"Wire #{kept_wid}: end node text would change")
        new_text = set_attr_in_tag(new_text, "Item", "HiddenInGame", "True")
        replacements.append(
            (wires_by_id[kept_wid].start, wires_by_id[kept_wid].end, new_text)
        )
    for item_id, new in device_text.items():
        replacements.append((by_id[item_id].start, by_id[item_id].end, new))

    for plan in plans:
        for pin in [*plan.in_targets, *plan.out_sources]:
            count = len(plan.pin_wires.get(pin, ()))
            if count > MAX_OUTSIDE_WIRES_PER_PIN:
                raise XmlEditError(
                    f"{plan.spec.name} pin {pin} needs {count} wires "
                    f"> {MAX_OUTSIDE_WIRES_PER_PIN}"
                )

    first_sent: dict[tuple[tuple[int, str], tuple[int, str]], int] = {}
    for wid, src, dst in crossing:
        key = ((src.item_id, src.pin), (dst.item_id, dst.pin))
        pos = link_pos[key[0]][wid]
        first_sent[key] = min(pos, first_sent.get(key, pos))

    hull_list = hulls(text)
    waypoints = path_waypoints(text)
    solids = solid_structures(text)
    obstacles = placement_obstacles(blocks, set(part_box))
    for n, plan in enumerate(plans):
        others = [(f"circuitbox {p.spec.name!r}", p.spec.rect) for p in plans[:n]]
        check_placement(plan.spec, hull_list, [*obstacles, *others], solids, waypoints)

    new_blocks: list[str] = []
    part_links: dict[int, dict[str, list[tuple[int, int]]]] = collections.defaultdict(
        lambda: collections.defaultdict(list)
    )
    for plan in plans:
        wire_slots: list[list[int]] = []
        slot_prefabs: list[str] = []
        cb_wires: list[tuple[str, str, str, str, str, str]] = []
        for pin, targets in plan.in_targets.items():
            # Inner wires in the order the first source sent on the loose wires.
            sources = plan.in_sources[pin]
            for t_id, t_pin in sorted(
                targets,
                key=lambda t: min(
                    (n, first_sent[(s, t)])
                    for n, s in enumerate(sources)
                    if (s, t) in first_sent
                ),
            ):
                cb_wires.append(
                    ("", plan.pin_prefab[pin], pin, "", t_pin, str(plan.cb_id[t_id]))
                )
        for wid, prefab, src_id, src_pin, dst_id, dst_pin in plan.internal:
            # A container slot stacks one identifier only (`Inventory.cs:60`).
            slot = next(
                (
                    n
                    for n, p in enumerate(slot_prefabs)
                    if p == prefab and len(wire_slots[n]) < WIRE_CONTAINER_STACK
                ),
                None,
            )
            if slot is None:
                slot = len(wire_slots)
                wire_slots.append([])
                slot_prefabs.append(prefab)
            wire_slots[slot].append(wid)
            part_links[src_id][src_pin].append((wid, 0))
            part_links[dst_id][dst_pin].append((wid, 1))
            cb_wires.append(
                (
                    f"{slot},{len(wire_slots[slot]) - 1}",
                    prefab,
                    src_pin,
                    str(plan.cb_id[src_id]),
                    dst_pin,
                    str(plan.cb_id[dst_id]),
                )
            )
            wblk = wires_by_id[wid]
            replacements.append((wblk.start, wblk.end, _strip_wire_nodes(wblk.text)))
        for pin, sources in plan.out_sources.items():
            for part_id, part_pin in sources:
                cb_wires.append(
                    (
                        "",
                        plan.pin_prefab[pin],
                        part_pin,
                        str(plan.cb_id[part_id]),
                        pin,
                        "",
                    )
                )
        new_blocks.append(_render_box(plan, wire_slots, cb_wires, nl))

    for item_id in sorted(part_box):
        blk = by_id[item_id]
        # A pin keeps its saved link order, the order it sends in.
        links: dict[str, list[tuple[int, int]]] = {}
        for pin, entries in part_links.get(item_id, {}).items():
            saved = link_pos[(item_id, pin)]
            links[pin] = sorted(entries, key=lambda e: saved[e[0]])
        updated = _strip_holdable_attached(blk.text)
        updated = _rewrite_panel_links(updated, links, nl)
        replacements.append((blk.start, blk.end, updated))

    patched = apply_replacements(text, replacements)
    return insert_items_before_closing(patched, new_blocks)


BOX_SPECS: tuple[BoxSpec, ...] = (
    BoxSpec(
        name="Reactor control",
        summary="Sets fission and turbine from the grid load and fuel; holds the reactor at 0 while docked on shore power.",
        rect=(-248, -272, BOX_WIDTH, BOX_HEIGHT),
        hull=(-264, -112, 416, 293),
        parts=(
            ("andcomponent", (-575, -440, 16, 16)),
            ("andcomponent", (-495, -440, 16, 16)),
            ("andcomponent", (-479, -440, 16, 16)),
            ("delaycomponent", (-383, -440, 16, 16)),
            ("dividecomponent", (-944, -440, 15, 12)),
            ("dividecomponent", (-896, -440, 15, 12)),
            ("dividecomponent", (-880, -440, 15, 12)),
            ("dividecomponent", (-415, -440, 15, 12)),
            ("greatercomponent", (-559, -440, 15, 13)),
            ("memorycomponent", (-928, -440, 15, 12)),
            ("memorycomponent", (-912, -440, 15, 12)),
            ("memorycomponent", (-543, -440, 15, 12)),
            ("notcomponent", (-487, -329, 15, 13)),
            ("notcomponent", (-447, -440, 15, 13)),
            ("notcomponent", (-431, -440, 15, 13)),
            ("notcomponent", (-399, -440, 15, 13)),
            ("relaycomponent", (-864, -425, 16, 16)),
            ("relaycomponent", (-463, -440, 16, 16)),
            ("signalcheckcomponent", (-880, -425, 15, 13)),
            ("signalcheckcomponent", (-591, -440, 15, 13)),
            ("signalcheckcomponent", (-527, -440, 15, 13)),
            ("signalcheckcomponent", (-511, -440, 15, 13)),
        ),
        inputs=(
            (
                "Dock supply load",
                (("junctionbox", (1303, 62, 54, 90), "load_value_out"),),
            ),
            (
                "Dock supply power",
                (("junctionbox", (1303, 62, 54, 90), "power_value_out"),),
            ),
            ("Reactor auto lever", (("lever", (-494, -322, 31, 31), "signal_out"),)),
            ("Reactor fuel", (("reactor1", (-880, -214, 321, 191), "fuel_out"),)),
            ("Grid load", (("reactor1", (-880, -214, 321, 191), "load_value_out"),)),
            (
                "Upper dock docked",
                (("signalcheckcomponent", (48, 424, 16, 16), "signal_out"),),
            ),
            ("Docked hold switch", (("switch", (-448, -327, 12, 21), "signal_out"),)),
        ),
        outputs=(
            (
                "Auto lever lamp",
                (("notcomponent", (-487, -329, 15, 13), "signal_out"),),
            ),
            (
                "Turbine output",
                (("relaycomponent", (-864, -425, 16, 16), "signal_out1"),),
            ),
            (
                "Fission rate",
                (("relaycomponent", (-864, -425, 16, 16), "signal_out2"),),
            ),
            (
                "Docked hold (0)",
                (("signalcheckcomponent", (-511, -440, 15, 13), "signal_out"),),
            ),
        ),
    ),
    BoxSpec(
        name="Reactor readouts",
        summary="Turns the reactor outputs into the fuel, load, power, temperature and condition texts.",
        rect=(-248, -312, BOX_WIDTH, BOX_HEIGHT),
        hull=(-264, -112, 416, 293),
        parts=(
            ("concatcomponent", (-896, -344, 15, 14)),
            ("concatcomponent", (-896, -328, 15, 14)),
            ("concatcomponent", (-896, -312, 15, 14)),
            ("concatcomponent", (-896, -296, 15, 14)),
            ("concatcomponent", (-896, -280, 15, 14)),
            ("dividecomponent", (-848, -328, 15, 12)),
            ("dividecomponent", (-848, -312, 15, 12)),
            ("dividecomponent", (-832, -329, 15, 12)),
            ("dividecomponent", (-832, -312, 15, 12)),
            ("memorycomponent", (-864, -346, 15, 12)),
            ("memorycomponent", (-864, -329, 15, 12)),
            ("memorycomponent", (-864, -313, 15, 12)),
            ("memorycomponent", (-864, -296, 15, 12)),
            ("memorycomponent", (-864, -282, 15, 12)),
            ("memorycomponent", (-848, -297, 15, 12)),
            ("memorycomponent", (-832, -297, 15, 12)),
            ("roundcomponent", (-880, -344, 15, 14)),
            ("roundcomponent", (-880, -328, 15, 14)),
            ("roundcomponent", (-880, -312, 15, 14)),
            ("roundcomponent", (-880, -296, 15, 14)),
            ("roundcomponent", (-880, -280, 15, 14)),
        ),
        inputs=(
            (
                "Reactor condition",
                (("reactor1", (-880, -214, 321, 191), "condition_out"),),
            ),
            (
                "Fuel left %",
                (("reactor1", (-880, -214, 321, 191), "fuel_percentage_left"),),
            ),
            ("Grid load", (("reactor1", (-880, -214, 321, 191), "load_value_out"),)),
            (
                "Reactor power",
                (("reactor1", (-880, -214, 321, 191), "power_value_out"),),
            ),
            (
                "Reactor temperature",
                (("reactor1", (-880, -214, 321, 191), "temperature_out"),),
            ),
        ),
        outputs=(
            (
                "Fuel left text",
                (("concatcomponent", (-896, -344, 15, 14), "signal_out"),),
            ),
            ("Load text", (("concatcomponent", (-896, -328, 15, 14), "signal_out"),)),
            ("Power text", (("concatcomponent", (-896, -312, 15, 14), "signal_out"),)),
            (
                "Temperature text",
                (("concatcomponent", (-896, -296, 15, 14), "signal_out"),),
            ),
            (
                "Condition text",
                (("concatcomponent", (-896, -280, 15, 14), "signal_out"),),
            ),
            ("Fuel left %", (("roundcomponent", (-880, -344, 15, 14), "signal_out"),)),
            (
                "Reactor condition %",
                (("roundcomponent", (-880, -280, 15, 14), "signal_out"),),
            ),
        ),
    ),
    BoxSpec(
        name="Reactor lamps",
        summary="Drives the fuel, temperature and condition lamps from the reactor readouts.",
        rect=(167, -232, BOX_WIDTH, BOX_HEIGHT),
        hull=(151, -112, 721, 293),
        parts=(
            ("equalscomponent", (-896, -249, 15, 13)),
            ("equalscomponent", (-848, -153, 16, 16)),
            ("equalscomponent", (-816, -153, 16, 16)),
            ("greatercomponent", (-975, -440, 15, 13)),
            ("greatercomponent", (-896, -217, 16, 16)),
            ("greatercomponent", (-847, -264, 15, 13)),
            ("greatercomponent", (-847, -249, 15, 13)),
            ("memorycomponent", (-992, -441, 15, 12)),
            ("memorycomponent", (-895, -200, 16, 16)),
            ("memorycomponent", (-831, -265, 15, 12)),
            ("memorycomponent", (-831, -249, 15, 12)),
            ("notcomponent", (-960, -441, 16, 16)),
            ("notcomponent", (-880, -184, 16, 16)),
            ("notcomponent", (-864, -264, 15, 13)),
            ("signalcheckcomponent", (-816, -169, 16, 16)),
        ),
        inputs=(
            (
                "Reactor temperature",
                (("reactor1", (-880, -214, 321, 191), "temperature_out"),),
            ),
            ("Fuel left %", (("roundcomponent", (-880, -344, 15, 14), "signal_out"),)),
            (
                "Reactor condition %",
                (("roundcomponent", (-880, -280, 15, 14), "signal_out"),),
            ),
        ),
        outputs=(
            (
                "Fuel low lamps",
                (("equalscomponent", (-896, -249, 15, 13), "signal_out"),),
            ),
            (
                "Overheat lamp",
                (("equalscomponent", (-848, -153, 16, 16), "signal_out"),),
            ),
            (
                "Temperature OK lamp",
                (("greatercomponent", (-975, -440, 15, 13), "signal_out"),),
            ),
            (
                "Fuel very low lamps",
                (("greatercomponent", (-847, -264, 15, 13), "signal_out"),),
            ),
            ("Overheat lamps", (("notcomponent", (-960, -441, 16, 16), "signal_out"),)),
            (
                "Condition low lamp",
                (("notcomponent", (-880, -184, 16, 16), "signal_out"),),
            ),
        ),
    ),
    BoxSpec(
        name="Searchlight and reactor emergency",
        summary="Spins the searchlights and lights the reactor alarm lamps on meltdown, smoke or water.",
        rect=(207, -200, BOX_WIDTH, BOX_HEIGHT),
        hull=(151, -112, 721, 293),
        parts=(
            ("addercomponent", (-768, -426, 15, 12)),
            ("greatercomponent", (-640, -424, 15, 13)),
            ("memorycomponent", (-784, -441, 15, 12)),
            ("memorycomponent", (-751, -442, 15, 12)),
            ("memorycomponent", (-608, -424, 15, 12)),
            ("orcomponent", (-656, -425, 16, 13)),
            ("orcomponent", (-624, -425, 16, 13)),
            ("oscillator", (-800, -426, 14, 13)),
            ("relaycomponent", (-337, -145, 15, 13)),
            ("signalcheckcomponent", (-752, -425, 15, 13)),
            ("subtractcomponent", (-784, -426, 15, 12)),
            ("subtractcomponent", (-768, -442, 15, 12)),
            ("wificomponent", (-736, -442, 14, 13)),
            ("wificomponent", (-736, -426, 14, 13)),
            ("wificomponent", (-350, -145, 14, 13)),
            ("wificomponent", (-323, -145, 14, 13)),
        ),
        inputs=(
            (
                "Meltdown warning",
                (("reactor1", (-880, -214, 321, 191), "meltdown_warning"),),
            ),
            (
                "Smoke reactor room",
                (("smokedetector", (-719, -160, 24, 16), "signal_out"),),
            ),
            (
                "Reactor room water %",
                (("waterdetector", (-576, -357, 20, 14), "water_%"),),
            ),
        ),
        outputs=(
            (
                "Reactor alarm lamps",
                (("orcomponent", (-624, -425, 16, 13), "signal_out"),),
            ),
            (
                "Searchlight 1 angle",
                (("relaycomponent", (-337, -145, 15, 13), "signal_out1"),),
            ),
            (
                "Searchlight 2 angle",
                (("relaycomponent", (-337, -145, 15, 13), "signal_out2"),),
            ),
            (
                "Searchlights on",
                (("relaycomponent", (-337, -145, 15, 13), "state_out"),),
            ),
        ),
    ),
    BoxSpec(
        name="Flood alarm",
        summary="ORs the flood detectors into the flood alarm buzzer and lamp.",
        rect=(287, -312, BOX_WIDTH, BOX_HEIGHT),
        sprite_depth="0.82",  # in front of opdeco_hrwindow2, 0.83
        hull=(151, -112, 721, 293),
        parts=(
            ("orcomponent", (-1680, -112, 16, 13)),
            ("orcomponent", (-1408, -320, 16, 13)),
            ("orcomponent", (-1104, -128, 16, 13)),
            ("orcomponent", (-800, -416, 16, 13)),
            ("orcomponent", (336, -426, 16, 13)),
            ("orcomponent", (368, -426, 16, 13)),
            ("orcomponent", (816, -426, 16, 13)),
        ),
        inputs=(
            ("Fore flood", (("orcomponent", (1136, -122, 16, 13), "signal_out"),)),
            ("Flood stowage", (("waterdetector", (-1705, -83, 20, 14), "signal_out"),)),
            (
                "Flood engine room",
                (("waterdetector", (-1433, -291, 20, 14), "signal_out"),),
            ),
            (
                "Flood command room",
                (("waterdetector", (-1050, -85, 20, 14), "signal_out"),),
            ),
            (
                "Flood reactor room",
                (("waterdetector", (-576, -357, 20, 14), "signal_out"),),
            ),
            (
                "Flood electrical",
                (("waterdetector", (-176, -371, 20, 14), "signal_out"),),
            ),
            (
                "Flood engineering",
                (("waterdetector", (336, -371, 20, 14), "signal_out"),),
            ),
            (
                "Flood oxygen room",
                (("waterdetector", (1168, -385, 24, 16), "signal_out"),),
            ),
        ),
        outputs=(
            ("Flood alarm", (("orcomponent", (-1104, -128, 16, 13), "signal_out"),)),
        ),
    ),
    BoxSpec(
        name="Pressure alarm",
        summary="ORs the hull pressure detectors into the pressure alarm and the alarm state.",
        rect=(327, -312, BOX_WIDTH, BOX_HEIGHT),
        hull=(151, -112, 721, 293),
        parts=(
            ("delaycomponent", (561, -440, 16, 16)),
            ("orcomponent", (321, -440, 16, 16)),
            ("orcomponent", (353, -440, 16, 16)),
            ("orcomponent", (385, -440, 16, 16)),
            ("orcomponent", (417, -440, 16, 16)),
            ("orcomponent", (449, -440, 16, 16)),
            ("orcomponent", (481, -440, 16, 16)),
            ("orcomponent", (513, -440, 16, 16)),
            ("wificomponent", (544, -440, 16, 16)),
        ),
        inputs=(
            (
                "Fore hull pressure",
                (("orcomponent", (289, -440, 16, 16), "signal_out"),),
            ),
            (
                "Pressure stowage",
                (("waterdetector", (-1705, -83, 20, 14), "high_pressure"),),
            ),
            (
                "Pressure command / oxygen room",
                (
                    ("waterdetector", (-1050, -85, 20, 14), "high_pressure"),
                    ("waterdetector", (1168, -385, 24, 16), "high_pressure"),
                ),
            ),
            (
                "Pressure reactor room",
                (("waterdetector", (-576, -357, 20, 14), "high_pressure"),),
            ),
            (
                "Pressure electrical",
                (("waterdetector", (-176, -371, 20, 14), "high_pressure"),),
            ),
            (
                "Pressure upper dock",
                (("waterdetector", (277, 158, 20, 14), "high_pressure"),),
            ),
            (
                "Pressure engineering",
                (("waterdetector", (336, -371, 20, 14), "high_pressure"),),
            ),
            (
                "Pressure medbay",
                (("waterdetector", (965, -98, 20, 14), "high_pressure"),),
            ),
        ),
        outputs=(
            (
                "Pressure alarm",
                (("delaycomponent", (561, -440, 16, 16), "signal_out"),),
            ),
        ),
    ),
    BoxSpec(
        name="Fore alarm sensors",
        summary="First OR stage of the fore flood, pressure and smoke detectors for the alarm boxes.",
        rect=(287, -200, BOX_WIDTH, BOX_HEIGHT),
        hull=(151, -112, 721, 293),
        parts=(
            ("orcomponent", (257, -440, 16, 16)),
            ("orcomponent", (289, -440, 16, 16)),
            ("orcomponent", (1136, -122, 16, 13)),
            ("orcomponent", (1152, -122, 16, 13)),
            ("orcomponent", (1232, 111, 16, 13)),
        ),
        inputs=(
            (
                "Smoke backup power",
                (("smokedetector", (1216, 99, 24, 16), "signal_out"),),
            ),
            ("Smoke armory", (("smokedetector", (1429, 99, 24, 16), "signal_out"),)),
            (
                "Pressure engine / backup power",
                (
                    ("waterdetector", (-1433, -291, 20, 14), "high_pressure"),
                    ("waterdetector", (1237, -98, 20, 14), "high_pressure"),
                ),
            ),
            (
                "Pressure sub centre",
                (("waterdetector", (145, -84, 20, 14), "high_pressure"),),
            ),
            (
                "Flood sub centre / medbay",
                (
                    ("waterdetector", (145, -84, 20, 14), "signal_out"),
                    ("waterdetector", (965, -98, 20, 14), "signal_out"),
                ),
            ),
            (
                "Flood backup power",
                (("waterdetector", (1237, -98, 20, 14), "signal_out"),),
            ),
            (
                "Pressure armory",
                (("waterdetector", (1509, -82, 20, 14), "high_pressure"),),
            ),
            ("Flood armory", (("waterdetector", (1509, -82, 20, 14), "signal_out"),)),
        ),
        outputs=(
            (
                "Fore hull pressure",
                (("orcomponent", (289, -440, 16, 16), "signal_out"),),
            ),
            ("Fore flood", (("orcomponent", (1136, -122, 16, 13), "signal_out"),)),
            ("Fore smoke", (("orcomponent", (1232, 111, 16, 13), "signal_out"),)),
        ),
    ),
    BoxSpec(
        name="Fire alarm",
        summary="ORs the smoke detectors into the fire alarm buzzer and lamp.",
        rect=(327, -200, BOX_WIDTH, BOX_HEIGHT),
        hull=(151, -112, 721, 293),
        parts=(
            ("orcomponent", (-720, -145, 16, 13)),
            ("orcomponent", (-160, 112, 16, 13)),
            ("orcomponent", (80, -145, 16, 13)),
            ("orcomponent", (368, -145, 16, 13)),
            ("orcomponent", (384, -145, 16, 13)),
            ("orcomponent", (560, 112, 16, 13)),
            ("orcomponent", (928, 111, 16, 13)),
        ),
        inputs=(
            ("Fore smoke", (("orcomponent", (1232, 111, 16, 13), "signal_out"),)),
            ("Smoke stowage", (("smokedetector", (-1423, 72, 24, 16), "signal_out"),)),
            (
                "Smoke reactor room",
                (("smokedetector", (-719, -160, 24, 16), "signal_out"),),
            ),
            (
                "Smoke command room",
                (("smokedetector", (-575, 96, 24, 16), "signal_out"),),
            ),
            (
                "Smoke electrical",
                (("smokedetector", (80, -160, 24, 16), "signal_out"),),
            ),
            (
                "Smoke engineering",
                (("smokedetector", (384, -160, 24, 16), "signal_out"),),
            ),
            ("Smoke sub centre", (("smokedetector", (560, 99, 24, 16), "signal_out"),)),
            ("Smoke medbay", (("smokedetector", (919, 99, 24, 16), "signal_out"),)),
        ),
        outputs=(
            ("Fire alarm", (("orcomponent", (-160, 112, 16, 13), "signal_out"),)),
        ),
    ),
    BoxSpec(
        name="Alarm state",
        summary="Turns the alert lever, pressure alarm and alarm battery into the alert lights and power relays.",
        rect=(599, -200, BOX_WIDTH, BOX_HEIGHT),
        hull=(151, -112, 721, 293),
        parts=(
            ("equalscomponent", (-239, -440, 16, 16)),
            ("memorycomponent", (-224, -440, 16, 16)),
            ("notcomponent", (-160, -440, 16, 16)),
            ("orcomponent", (-288, -440, 16, 16)),
            ("orcomponent", (-272, -440, 16, 16)),
            ("relaycomponent", (-256, -440, 16, 16)),
            ("relaycomponent", (-240, -424, 16, 16)),
            ("signalcheckcomponent", (-256, -425, 15, 13)),
            ("signalcheckcomponent", (-224, -425, 15, 13)),
            ("wificomponent", (-271, -425, 16, 16)),
        ),
        inputs=(
            (
                "Alarm battery charge %",
                (("battery", (-193, -422, 59, 79), "charge_%"),),
            ),
            (
                "Pressure alarm",
                (("delaycomponent", (561, -440, 16, 16), "signal_out"),),
            ),
            ("Alert lever", (("lever", (-574, -40, 31, 31), "signal_out"),)),
        ),
        outputs=(
            (
                "Alarm battery empty",
                (("equalscomponent", (-239, -440, 16, 16), "signal_out"),),
            ),
            ("Alert off", (("notcomponent", (-160, -440, 16, 16), "signal_out"),)),
            ("Alert lights A", (("orcomponent", (-272, -440, 16, 16), "signal_out"),)),
            (
                "Alert lights B",
                (("relaycomponent", (-256, -440, 16, 16), "signal_out1"),),
            ),
            (
                "Alert lights C",
                (("relaycomponent", (-240, -424, 16, 16), "signal_out1"),),
            ),
        ),
    ),
    BoxSpec(
        name="Terminal",
        summary="Runs the terminal commands, the status report and the depth readout.",
        rect=(-888, -64, BOX_WIDTH, BOX_HEIGHT),
        hull=(-1104, 144, 1169, 257),
        parts=(
            ("andcomponent", (-367, 120, 16, 16)),
            ("andcomponent", (-367, 136, 16, 16)),
            ("concatcomponent", (-1152, 152, 15, 14)),
            ("concatcomponent", (-1104, 152, 15, 14)),
            ("concatcomponent", (-1072, 119, 15, 14)),
            ("concatcomponent", (-1072, 135, 15, 14)),
            ("concatcomponent", (-1056, 119, 15, 14)),
            ("concatcomponent", (-1056, 135, 15, 14)),
            ("concatcomponent", (-1056, 152, 15, 14)),
            ("concatcomponent", (-1040, 119, 15, 14)),
            ("concatcomponent", (-1040, 135, 15, 14)),
            ("concatcomponent", (-1024, 119, 15, 14)),
            ("concatcomponent", (-1024, 135, 15, 14)),
            ("concatcomponent", (-1008, 119, 15, 14)),
            ("concatcomponent", (-944, 119, 15, 14)),
            ("concatcomponent", (-928, 119, 15, 14)),
            ("concatcomponent", (-816, 135, 15, 14)),
            ("delaycomponent", (-880, 119, 16, 16)),
            ("delaycomponent", (-448, 119, 16, 16)),
            ("delaycomponent", (-384, 136, 16, 16)),
            ("greatercomponent", (-848, 152, 16, 16)),
            ("memorycomponent", (-1151, 136, 16, 16)),
            ("memorycomponent", (-1135, 136, 16, 16)),
            ("memorycomponent", (-1120, 150, 15, 12)),
            ("memorycomponent", (-1119, 136, 16, 16)),
            ("memorycomponent", (-1103, 136, 16, 16)),
            ("memorycomponent", (-1087, 136, 16, 16)),
            ("memorycomponent", (-1072, 150, 15, 12)),
            ("memorycomponent", (-1040, 150, 15, 12)),
            ("memorycomponent", (-959, 120, 16, 16)),
            ("memorycomponent", (-880, 152, 16, 16)),
            ("memorycomponent", (-816, 151, 15, 12)),
            ("memorycomponent", (-800, 136, 16, 16)),
            ("notcomponent", (-384, 120, 16, 16)),
            ("regexcomponent", (-896, 151, 15, 13)),
            ("regexcomponent", (-784, 135, 15, 13)),
            ("relaycomponent", (-944, 152, 16, 16)),
            ("relaycomponent", (-431, 136, 16, 16)),
            ("roundcomponent", (-1136, 152, 15, 14)),
            ("roundcomponent", (-1088, 152, 15, 14)),
            ("roundcomponent", (-848, 135, 15, 14)),
            ("signalcheckcomponent", (-976, 120, 16, 16)),
            ("signalcheckcomponent", (-928, 152, 16, 16)),
            ("signalcheckcomponent", (-912, 119, 16, 16)),
            ("signalcheckcomponent", (-896, 120, 16, 16)),
            ("signalcheckcomponent", (-864, 120, 16, 16)),
            ("signalcheckcomponent", (-480, 136, 16, 16)),
            ("signalcheckcomponent", (-464, 119, 16, 16)),
            ("signalcheckcomponent", (-464, 136, 16, 16)),
            ("signalcheckcomponent", (-432, 120, 16, 16)),
            ("signalcheckcomponent", (-416, 136, 16, 16)),
            ("signalcheckcomponent", (-351, 120, 16, 16)),
            ("signalcheckcomponent", (-351, 136, 16, 16)),
            ("subtractcomponent", (-864, 136, 16, 16)),
        ),
        inputs=(
            (
                "Fuel left text",
                (("concatcomponent", (-896, -344, 15, 14), "signal_out"),),
            ),
            (
                "Condition text",
                (("concatcomponent", (-896, -280, 15, 14), "signal_out"),),
            ),
            (
                "Battery charge %",
                (("dividecomponent", (1200, -128, 15, 12), "signal_out"),),
            ),
            (
                "Engine condition",
                (("engine", (-1771, -164, 353, 167), "condition_out"),),
            ),
            (
                "Oxygen generator condition",
                (("outpostoxygenerator", (1125, -195, 180, 205), "condition_out"),),
            ),
            (
                "Airlock delay on",
                (("relaycomponent", (-288, 136, 16, 16), "state_out"),),
            ),
            (
                "Depth",
                (("shuttlenavterminal", (-829, -6, 144, 120), "current_position_y"),),
            ),
            ("Typed command", (("terminal", (-836, 42, 72, 64), "signal_out"),)),
        ),
        outputs=(
            (
                "Terminal reply",
                (
                    ("concatcomponent", (-928, 119, 15, 14), "signal_out"),
                    ("relaycomponent", (-431, 136, 16, 16), "signal_out1"),
                    ("signalcheckcomponent", (-928, 152, 16, 16), "signal_out"),
                    ("signalcheckcomponent", (-912, 119, 16, 16), "signal_out"),
                    ("signalcheckcomponent", (-864, 120, 16, 16), "signal_out"),
                ),
            ),
            ("Depth text", (("concatcomponent", (-816, 135, 15, 14), "signal_out"),)),
            (
                "Depth limit lamp",
                (("greatercomponent", (-848, 152, 16, 16), "signal_out"),),
            ),
            (
                "Weapons charge rate",
                (("regexcomponent", (-896, 151, 15, 13), "signal_out"),),
            ),
            (
                "Clear terminal",
                (("signalcheckcomponent", (-896, 120, 16, 16), "signal_out"),),
            ),
            (
                "Reset airlock command",
                (("signalcheckcomponent", (-480, 136, 16, 16), "signal_out"),),
            ),
            (
                "Airlock delay command",
                (("signalcheckcomponent", (-416, 136, 16, 16), "signal_out"),),
            ),
        ),
    ),
    BoxSpec(
        name="Guns and camera selector",
        summary="Routes the periscope triggers to the guns and sets the weapons charge rate and camera channel.",
        rect=(-928, -64, BOX_WIDTH, BOX_HEIGHT),
        hull=(-1104, 144, 1169, 257),
        parts=(
            ("addercomponent", (-992, 117, 15, 12)),
            ("delaycomponent", (-544, 120, 16, 16)),
            ("equalscomponent", (-1008, 150, 15, 13)),
            ("memorycomponent", (-992, 134, 15, 12)),
            ("memorycomponent", (-528, 120, 16, 16)),
            ("memorycomponent", (-528, 135, 16, 16)),
            ("memorycomponent", (-512, 119, 16, 16)),
            ("memorycomponent", (-512, 136, 16, 16)),
            ("notcomponent", (-544, -136, 16, 16)),
            ("notcomponent", (-480, 120, 16, 16)),
            ("orcomponent", (-784, 151, 16, 16)),
            ("relaycomponent", (-1024, 150, 15, 13)),
            ("relaycomponent", (-976, 152, 16, 16)),
            ("relaycomponent", (-960, 152, 16, 16)),
            ("relaycomponent", (-544, 135, 16, 16)),
            ("relaycomponent", (-496, 119, 16, 16)),
            ("relaycomponent", (-496, 136, 16, 16)),
            ("signalcheckcomponent", (-992, 150, 15, 13)),
            ("signalcheckcomponent", (-576, -136, 16, 16)),
            ("signalcheckcomponent", (-560, -136, 16, 16)),
            ("wificomponent", (-976, 134, 14, 13)),
            ("wificomponent", (-592, -136, 16, 16)),
        ),
        inputs=(
            (
                "Turret periscope trigger",
                (("blankperiscope", (-35, 106, 67, 101), "trigger_out"),),
            ),
            ("Alert lever", (("lever", (-574, -40, 31, 31), "signal_out"),)),
            (
                "Camera periscope aim",
                (("periscope", (-771, 106, 67, 101), "position_out"),),
            ),
            (
                "Camera periscope trigger",
                (("periscope", (-771, 106, 67, 101), "trigger_out"),),
            ),
            (
                "Coilgun periscope 1 trigger",
                (("periscope", (-435, 106, 67, 101), "trigger_out"),),
            ),
            (
                "Coilgun periscope 2 trigger",
                (("periscope", (-153, 106, 67, 101), "trigger_out"),),
            ),
            (
                "Weapons charge rate",
                (("regexcomponent", (-896, 151, 15, 13), "signal_out"),),
            ),
            ("Guns switch", (("switch", (-741, -36, 12, 21), "signal_out"),)),
        ),
        outputs=(
            (
                "Turret trigger",
                (("relaycomponent", (-976, 152, 16, 16), "signal_out1"),),
            ),
            (
                "Upper coilgun trigger",
                (("relaycomponent", (-960, 152, 16, 16), "signal_out1"),),
            ),
            (
                "Lower coilgun trigger",
                (("relaycomponent", (-960, 152, 16, 16), "signal_out2"),),
            ),
            (
                "Guns ready lights",
                (("relaycomponent", (-544, 135, 16, 16), "signal_out1"),),
            ),
            (
                "Guns text line 1",
                (
                    ("relaycomponent", (-496, 119, 16, 16), "signal_out1"),
                    ("relaycomponent", (-496, 136, 16, 16), "signal_out1"),
                ),
            ),
            (
                "Guns text line 2",
                (
                    ("relaycomponent", (-496, 119, 16, 16), "signal_out2"),
                    ("relaycomponent", (-496, 136, 16, 16), "signal_out2"),
                ),
            ),
            ("Guns lamps", (("relaycomponent", (-496, 136, 16, 16), "state_out"),)),
            (
                "Weapons charge rate",
                (("signalcheckcomponent", (-560, -136, 16, 16), "signal_out"),),
            ),
        ),
    ),
    BoxSpec(
        name="Battery gauge",
        summary="Shows the main battery charge on the gauge bars and the terminal.",
        rect=(-1088, 16, BOX_WIDTH, BOX_HEIGHT),
        hull=(-1104, 144, 1169, 257),
        parts=(
            ("addercomponent", (1184, -128, 15, 12)),
            ("dividecomponent", (1200, -128, 15, 12)),
            ("greatercomponent", (-768, 127, 15, 13)),
            ("greatercomponent", (-752, 127, 15, 13)),
            ("greatercomponent", (-736, 127, 15, 13)),
            ("greatercomponent", (-720, 127, 15, 13)),
            ("greatercomponent", (-704, 127, 15, 13)),
            ("greatercomponent", (-688, 127, 15, 13)),
            ("memorycomponent", (-768, 142, 15, 12)),
            ("memorycomponent", (-752, 142, 15, 12)),
            ("memorycomponent", (-736, 142, 15, 12)),
            ("memorycomponent", (-720, 142, 15, 12)),
            ("memorycomponent", (-704, 142, 15, 12)),
            ("memorycomponent", (-688, 142, 15, 12)),
            ("memorycomponent", (-656, 152, 16, 16)),
            ("memorycomponent", (1218, -128, 15, 12)),
            ("relaycomponent", (-672, 127, 15, 13)),
            ("relaycomponent", (-656, 136, 16, 16)),
            ("relaycomponent", (-640, 151, 16, 16)),
            ("relaycomponent", (-639, 135, 16, 16)),
            ("relaycomponent", (-624, 135, 16, 16)),
            ("relaycomponent", (-624, 151, 16, 16)),
            ("relaycomponent", (-608, 135, 16, 16)),
        ),
        inputs=(
            ("Battery 1 charge %", (("battery", (1236, -32, 59, 79), "charge_%"),)),
            ("Battery 2 charge %", (("battery", (1301, -32, 59, 79), "charge_%"),)),
            ("Battery toggle", (("orcomponent", (-816, -120, 16, 16), "signal_out"),)),
        ),
        outputs=(
            (
                "Battery charge %",
                (("dividecomponent", (1200, -128, 15, 12), "signal_out"),),
            ),
            (
                "Gauge bars 1-5 off",
                (("relaycomponent", (-640, 151, 16, 16), "signal_out1"),),
            ),
            (
                "Gauge bar 6",
                (
                    ("relaycomponent", (-640, 151, 16, 16), "signal_out2"),
                    ("relaycomponent", (-639, 135, 16, 16), "signal_out2"),
                ),
            ),
            ("Gauge bar 5", (("relaycomponent", (-639, 135, 16, 16), "signal_out1"),)),
            ("Gauge bar 1", (("relaycomponent", (-624, 135, 16, 16), "signal_out1"),)),
            ("Gauge bar 2", (("relaycomponent", (-624, 135, 16, 16), "signal_out2"),)),
            ("Gauge bar 3", (("relaycomponent", (-608, 135, 16, 16), "signal_out1"),)),
            ("Gauge bar 4", (("relaycomponent", (-608, 135, 16, 16), "signal_out2"),)),
        ),
    ),
    BoxSpec(
        name="Sirens",
        summary="Sounds the four emergency sirens from the alarm wifi channels.",
        rect=(-1088, -24, BOX_WIDTH, BOX_HEIGHT),
        hull=(-1104, 144, 1169, 257),
        parts=(
            ("andcomponent", (-650, 117, 15, 14)),
            ("andcomponent", (438, -139, 15, 14)),
            ("andcomponent", (630, 133, 15, 14)),
            ("andcomponent", (950, 133, 15, 14)),
            ("orcomponent", (-592, 119, 16, 16)),
            ("orcomponent", (-575, 120, 16, 16)),
            ("orcomponent", (480, -137, 16, 16)),
            ("orcomponent", (497, -136, 16, 16)),
            ("orcomponent", (592, 119, 16, 16)),
            ("orcomponent", (593, 136, 16, 16)),
            ("orcomponent", (992, 120, 16, 16)),
            ("orcomponent", (993, 136, 16, 16)),
            ("wificomponent", (-639, 120, 16, 16)),
            ("wificomponent", (-624, 120, 16, 16)),
            ("wificomponent", (-608, 120, 16, 16)),
            ("wificomponent", (-560, 120, 16, 16)),
            ("wificomponent", (417, -136, 16, 16)),
            ("wificomponent", (464, -136, 16, 16)),
            ("wificomponent", (464, -120, 16, 16)),
            ("wificomponent", (512, -136, 16, 16)),
            ("wificomponent", (576, 120, 16, 16)),
            ("wificomponent", (576, 136, 16, 16)),
            ("wificomponent", (608, 136, 16, 16)),
            ("wificomponent", (641, 136, 16, 16)),
            ("wificomponent", (929, 136, 16, 16)),
            ("wificomponent", (976, 120, 16, 16)),
            ("wificomponent", (976, 136, 16, 16)),
            ("wificomponent", (1008, 136, 16, 16)),
        ),
        inputs=(),
        outputs=(
            (
                "Command room siren",
                (("andcomponent", (-650, 117, 15, 14), "signal_out"),),
            ),
            (
                "Engineering siren",
                (("andcomponent", (438, -139, 15, 14), "signal_out"),),
            ),
            ("Sub centre siren", (("andcomponent", (630, 133, 15, 14), "signal_out"),)),
            ("Medbay siren", (("andcomponent", (950, 133, 15, 14), "signal_out"),)),
        ),
    ),
    BoxSpec(
        name="Airlock control",
        summary="Cycles the airlock doors and pump from the buttons, detectors and terminal commands.",
        rect=(-36, 205, BOX_WIDTH, BOX_HEIGHT),
        sprite_depth="0.65",  # in front of finadeco01, 0.66
        hull=(-212, 381, 228, 238),
        parts=(
            ("delaycomponent", (-352, 408, 16, 16)),
            ("delaycomponent", (-304, 119, 16, 16)),
            ("delaycomponent", (-240, 392, 16, 16)),
            ("greatercomponent", (-304, 376, 16, 16)),
            ("memorycomponent", (-352, 376, 16, 16)),
            ("memorycomponent", (-352, 392, 16, 16)),
            ("memorycomponent", (-288, 119, 16, 16)),
            ("memorycomponent", (-272, 119, 16, 16)),
            ("memorycomponent", (-224, 376, 16, 16)),
            ("memorycomponent", (-112, 376, 16, 16)),
            ("memorycomponent", (-96, 376, 16, 16)),
            ("notcomponent", (-415, 375, 16, 16)),
            ("notcomponent", (-384, 376, 16, 16)),
            ("notcomponent", (-304, 408, 16, 16)),
            ("notcomponent", (-288, 408, 16, 16)),
            ("notcomponent", (-256, 392, 16, 16)),
            ("notcomponent", (-48, 400, 16, 16)),
            ("relaycomponent", (-448, 136, 16, 16)),
            ("relaycomponent", (-384, 392, 16, 16)),
            ("relaycomponent", (-384, 408, 16, 16)),
            ("relaycomponent", (-368, 408, 16, 16)),
            ("relaycomponent", (-336, 376, 16, 16)),
            ("relaycomponent", (-336, 392, 16, 16)),
            ("relaycomponent", (-336, 408, 16, 16)),
            ("relaycomponent", (-320, 376, 16, 16)),
            ("relaycomponent", (-320, 392, 16, 16)),
            ("relaycomponent", (-288, 136, 16, 16)),
            ("relaycomponent", (-256, 408, 16, 16)),
            ("relaycomponent", (-240, 408, 16, 16)),
            ("relaycomponent", (-224, 392, 16, 16)),
            ("relaycomponent", (-224, 408, 16, 16)),
            ("relaycomponent", (-176, 400, 16, 16)),
            ("relaycomponent", (-160, 399, 16, 16)),
            ("relaycomponent", (-144, 376, 16, 16)),
            ("relaycomponent", (-80, 376, 16, 16)),
            ("relaycomponent", (-48, 375, 16, 16)),
            ("signalcheckcomponent", (-592, 136, 16, 16)),
            ("signalcheckcomponent", (-368, 376, 16, 16)),
            ("signalcheckcomponent", (-320, 408, 16, 16)),
            ("signalcheckcomponent", (-272, 408, 16, 16)),
            ("xorcomponent", (-272, 136, 16, 16)),
        ),
        inputs=(
            (
                "Airlock buttons",
                (
                    ("button", (-659, -33, 22, 25), "signal_out"),
                    ("button", (-491, 268, 24, 27), "signal_out"),
                    ("button", (-335, 268, 24, 27), "signal_out"),
                    ("button", (-170, 268, 24, 27), "signal_out"),
                ),
            ),
            ("Outer door open", (("door", (-460, 352, 49, 208), "state_out"),)),
            ("Inner door open", (("door", (-236, 352, 49, 208), "state_out"),)),
            (
                "Airlock emergency",
                (("orcomponent", (-160, 135, 16, 16), "signal_out"),),
            ),
            (
                "Reset airlock command",
                (("signalcheckcomponent", (-480, 136, 16, 16), "signal_out"),),
            ),
            (
                "Airlock delay command",
                (("signalcheckcomponent", (-416, 136, 16, 16), "signal_out"),),
            ),
            (
                "Airlock flooded",
                (("waterdetector", (-368, 164, 26, 23), "signal_out"),),
            ),
            ("Airlock water %", (("waterdetector", (-368, 164, 26, 23), "water_%"),)),
        ),
        outputs=(
            (
                "Pump on",
                (
                    ("notcomponent", (-415, 375, 16, 16), "signal_out"),
                    ("relaycomponent", (-176, 400, 16, 16), "signal_out1"),
                    ("relaycomponent", (-80, 376, 16, 16), "signal_out2"),
                ),
            ),
            (
                "Airlock ready lamp",
                (("notcomponent", (-304, 408, 16, 16), "signal_out"),),
            ),
            (
                "Inner door",
                (
                    ("relaycomponent", (-384, 392, 16, 16), "signal_out1"),
                    ("relaycomponent", (-384, 392, 16, 16), "signal_out2"),
                    ("relaycomponent", (-160, 399, 16, 16), "signal_out2"),
                ),
            ),
            (
                "Outer door",
                (
                    ("relaycomponent", (-384, 408, 16, 16), "signal_out1"),
                    ("relaycomponent", (-384, 408, 16, 16), "signal_out2"),
                ),
            ),
            (
                "Airlock delay on",
                (("relaycomponent", (-288, 136, 16, 16), "state_out"),),
            ),
            (
                "Outer door toggle",
                (("relaycomponent", (-160, 399, 16, 16), "signal_out1"),),
            ),
            (
                "Pump speed",
                (
                    ("relaycomponent", (-48, 375, 16, 16), "signal_out1"),
                    ("relaycomponent", (-48, 375, 16, 16), "signal_out2"),
                ),
            ),
            ("Airlock warning", (("xorcomponent", (-272, 136, 16, 16), "signal_out"),)),
        ),
    ),
    BoxSpec(
        name="Airlock pump",
        summary="Drains the airlock in an emergency or when the pump or alarm battery fails.",
        rect=(8, 0, BOX_WIDTH, BOX_HEIGHT),
        hull=(-1104, 144, 1169, 257),
        parts=(
            ("equalscomponent", (-112, 392, 16, 16)),
            ("greatercomponent", (16, 135, 16, 16)),
            ("memorycomponent", (-32, 135, 16, 16)),
            ("orcomponent", (-160, 135, 16, 16)),
            ("signalcheckcomponent", (-128, 392, 16, 16)),
            ("signalcheckcomponent", (-96, 392, 16, 16)),
        ),
        inputs=(
            ("Outer door open", (("door", (-460, 352, 49, 208), "state_out"),)),
            (
                "Alarm battery empty",
                (("equalscomponent", (-239, -440, 16, 16), "signal_out"),),
            ),
            (
                "Airlock emergency lever",
                (("lever", (-174, 213, 31, 31), "signal_out"),),
            ),
            (
                "Airlock pump condition",
                (("smallpump", (-356, 197, 110, 64), "condition_out"),),
            ),
        ),
        outputs=(
            (
                "Airlock emergency",
                (("orcomponent", (-160, 135, 16, 16), "signal_out"),),
            ),
            (
                "Pump drain speed",
                (("signalcheckcomponent", (-96, 392, 16, 16), "signal_out"),),
            ),
        ),
    ),
    BoxSpec(
        name="Engine status",
        summary="Drives the engine lever, battery and status lamps.",
        rect=(-1392, -176, BOX_WIDTH, BOX_HEIGHT),
        sprite_depth="0.79",  # in front of finapatch01, 0.798
        hull=(-1776, -112, 465, 215),
        parts=(
            ("equalscomponent", (-1344, -409, 16, 16)),
            ("equalscomponent", (-1311, -168, 16, 16)),
            ("equalscomponent", (-1296, -217, 16, 16)),
            ("greatercomponent", (-1328, -233, 16, 16)),
            ("memorycomponent", (-1327, -216, 16, 16)),
            ("notcomponent", (-1473, -204, 16, 16)),
            ("notcomponent", (-1312, -408, 16, 16)),
            ("notcomponent", (-1312, -200, 16, 16)),
            ("signalcheckcomponent", (-1328, -408, 16, 16)),
            ("signalcheckcomponent", (-1296, -408, 15, 13)),
            ("signalcheckcomponent", (-1296, -233, 16, 16)),
        ),
        inputs=(
            (
                "Engine battery charge %",
                (("battery", (-1281, -406, 59, 79), "charge_%"),),
            ),
            (
                "Engine condition",
                (("engine", (-1771, -164, 353, 167), "condition_out"),),
            ),
            ("Engine lever", (("lever", (-1526, -211, 31, 31), "signal_out"),)),
            (
                "Engine power on",
                (("relaycomponent", (-1488, -344, 16, 16), "state_out"),),
            ),
        ),
        outputs=(
            (
                "Engine battery lamp",
                (("equalscomponent", (-1344, -409, 16, 16), "signal_out"),),
            ),
            (
                "Engine status lamp",
                (("equalscomponent", (-1311, -168, 16, 16), "signal_out"),),
            ),
            ("Lever lamp", (("notcomponent", (-1473, -204, 16, 16), "signal_out"),)),
            (
                "Engine damaged lamp",
                (("notcomponent", (-1312, -200, 16, 16), "signal_out"),),
            ),
        ),
    ),
    BoxSpec(
        name="Lower dock",
        summary="Opens and seals the lower docking port and hatch, with the hatch lamp and alarm.",
        rect=(895, -264, BOX_WIDTH, BOX_HEIGHT),
        hull=(871, -112, 210, 301),
        parts=(
            ("andcomponent", (1057, -421, 16, 16)),
            ("andcomponent", (1073, -421, 16, 16)),
            ("andcomponent", (1184, -440, 16, 16)),
            ("delaycomponent", (1041, -421, 16, 16)),
            ("delaycomponent", (1106, -421, 16, 16)),
            ("equalscomponent", (1137, -424, 16, 16)),
            ("equalscomponent", (1152, -424, 16, 16)),
            ("notcomponent", (1089, -421, 15, 15)),
            ("notcomponent", (1168, -440, 16, 16)),
            ("relaycomponent", (1168, -425, 16, 16)),
            ("relaycomponent", (1184, -425, 16, 16)),
            ("signalcheckcomponent", (833, -425, 16, 16)),
            ("signalcheckcomponent", (1120, -440, 16, 16)),
            ("signalcheckcomponent", (1136, -440, 16, 16)),
        ),
        inputs=(
            ("Docked", (("dockinghatch", (912, -381, 128, 112), "state_out"),)),
            ("Hatch open", (("hatch", (912, -399, 128, 49), "state_out"),)),
            ("Hatch lever", (("lever", (1004, -315, 31, 31), "signal_out"),)),
            (
                "Dock button",
                (("navterminal", (-1019, 97, 192, 152), "toggle_docking"),),
            ),
            ("Hatch switch", (("switch", (1008, -266, 12, 21), "signal_out"),)),
        ),
        outputs=(
            (
                "Docking port",
                (
                    ("andcomponent", (1073, -421, 16, 16), "signal_out"),
                    ("delaycomponent", (1106, -421, 16, 16), "signal_out"),
                ),
            ),
            ("Hatch alarm", (("andcomponent", (1184, -440, 16, 16), "signal_out"),)),
            ("Hatch lamp", (("equalscomponent", (1137, -424, 16, 16), "signal_out"),)),
            (
                "Hatch",
                (
                    ("relaycomponent", (1168, -425, 16, 16), "signal_out2"),
                    ("relaycomponent", (1184, -425, 16, 16), "signal_out1"),
                ),
            ),
            (
                "Lower dock docked",
                (("signalcheckcomponent", (833, -425, 16, 16), "signal_out"),),
            ),
        ),
    ),
    BoxSpec(
        name="Oxygen status",
        summary="Drives the oxygen generator lever, battery and status lamps.",
        rect=(935, -280, BOX_WIDTH, BOX_HEIGHT),
        hull=(871, -112, 210, 301),
        parts=(
            ("equalscomponent", (1249, -424, 16, 16)),
            ("equalscomponent", (1264, -425, 16, 16)),
            ("equalscomponent", (1328, -424, 16, 16)),
            ("equalscomponent", (1392, -425, 16, 16)),
            ("greatercomponent", (1296, -441, 16, 16)),
            ("greatercomponent", (1360, -441, 16, 16)),
            ("memorycomponent", (1296, -409, 16, 16)),
            ("memorycomponent", (1361, -424, 16, 16)),
            ("notcomponent", (1274, -279, 16, 16)),
            ("notcomponent", (1296, -424, 16, 16)),
            ("notcomponent", (1376, -424, 16, 16)),
            ("signalcheckcomponent", (1280, -440, 16, 16)),
            ("signalcheckcomponent", (1312, -440, 16, 16)),
            ("signalcheckcomponent", (1312, -424, 15, 13)),
            ("signalcheckcomponent", (1392, -441, 16, 16)),
        ),
        inputs=(
            (
                "Oxygen battery charge %",
                (("battery", (1327, -422, 59, 79), "charge_%"),),
            ),
            ("Oxygen lever", (("lever", (1217, -267, 31, 31), "signal_out"),)),
            (
                "Oxygen generator condition",
                (("outpostoxygenerator", (1125, -195, 180, 205), "condition_out"),),
            ),
            (
                "Oxygen power on",
                (("relaycomponent", (1216, -425, 16, 16), "state_out"),),
            ),
        ),
        outputs=(
            (
                "Oxygen status lamp",
                (("equalscomponent", (1249, -424, 16, 16), "signal_out"),),
            ),
            (
                "Oxygen status lights",
                (("equalscomponent", (1328, -424, 16, 16), "signal_out"),),
            ),
            ("Lever lamp", (("notcomponent", (1274, -279, 16, 16), "signal_out"),)),
            (
                "Oxygen damaged lamp",
                (("notcomponent", (1376, -424, 16, 16), "signal_out"),),
            ),
        ),
    ),
    BoxSpec(
        name="Upper dock",
        summary="Opens and seals the upper docking port and hatch.",
        rect=(39, 273, BOX_WIDTH, BOX_HEIGHT),
        hull=(15, 401, 250, 258),
        parts=(
            ("andcomponent", (223, 400, 16, 16)),
            ("andcomponent", (239, 416, 16, 16)),
            ("delaycomponent", (207, 400, 16, 16)),
            ("delaycomponent", (208, 416, 16, 16)),
            ("notcomponent", (223, 416, 15, 15)),
            ("signalcheckcomponent", (48, 424, 16, 16)),
        ),
        inputs=(
            ("Docked", (("dockinghatch", (79, 449, 128, 112), "state_out"),)),
            (
                "Dock button",
                (("navterminal", (-1019, 97, 192, 152), "toggle_docking"),),
            ),
        ),
        outputs=(
            (
                "Hatch",
                (
                    ("andcomponent", (223, 400, 16, 16), "signal_out"),
                    ("delaycomponent", (207, 400, 16, 16), "signal_out"),
                ),
            ),
            (
                "Docking port",
                (
                    ("andcomponent", (239, 416, 16, 16), "signal_out"),
                    ("delaycomponent", (208, 416, 16, 16), "signal_out"),
                ),
            ),
            (
                "Upper dock docked",
                (("signalcheckcomponent", (48, 424, 16, 16), "signal_out"),),
            ),
        ),
    ),
)
