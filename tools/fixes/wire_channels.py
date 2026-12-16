"""Right-angle wire routes along the sub's wire channels, for wires that move.

Ported from the Gladius's wire-channel fix (its routing half only). The
channels are the long horizontal and vertical segments of the sub's other
wires, which run along the hidden logic strips. A route walks the channels and
reaches them from its two ends by L-shaped stubs; a step off a channel costs
`OFF_CHANNEL_COST` times its length, so routes keep to the strips. The routing
graph of the channels is built once per `Router` and reused for every wire.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
import heapq

from tools.xmltext import ItemBlock, XmlEditError

Point = tuple[float, float]
# A horizontal channel is `(y, x_min, x_max)`, a vertical one `(x, y_min, y_max)`.
Channel = tuple[float, float, float]

CHANNEL_MIN_PX = 80.0
OFF_CHANNEL_COST = 6.0
POINT_COST = 1.0
STUB_REACH_PX = 700.0
END_STUB_REACH_PX = 900.0


def wire_points(block: ItemBlock) -> list[Point] | None:
    """Return a wire item's `nodes` as points, or `None` when it has none.

    Args:
        block: An `<Item>` block.

    Returns:
        The `(x, y)` points in node order, or `None` for a non-wire or a wire
        saved without `nodes`.

    Raises:
        XmlEditError: If `nodes` holds an odd number of values.
    """
    wire = block.elem.find("Wire")
    raw = wire.get("nodes") if wire is not None else None
    if not raw:
        return None
    values = [float(tok) for tok in raw.split(";") if tok]
    if len(values) % 2:
        raise XmlEditError(f"Wire #{block.item_id} has malformed nodes {raw!r}")
    return list(zip(values[::2], values[1::2], strict=True))


def channels(
    blocks: Sequence[ItemBlock], skip: Collection[int]
) -> tuple[list[Channel], list[Channel]]:
    """Collect the wire channels: long axis-aligned segments of the other wires.

    Args:
        blocks: The sub's `<Item>` blocks.
        skip: Item IDs of the wires being rerouted.

    Returns:
        Sorted, de-duplicated `(horizontal, vertical)` channel lists.
    """
    horizontal: set[Channel] = set()
    vertical: set[Channel] = set()
    for block in blocks:
        if block.item_id in skip:
            continue
        points = wire_points(block)
        if points is None:
            continue
        for (x0, y0), (x1, y1) in zip(points, points[1:], strict=False):
            if y0 == y1 and abs(x1 - x0) >= CHANNEL_MIN_PX:
                horizontal.add((y0, min(x0, x1), max(x0, x1)))
            if x0 == x1 and abs(y1 - y0) >= CHANNEL_MIN_PX:
                vertical.add((x0, min(y0, y1), max(y0, y1)))
    return sorted(horizontal), sorted(vertical)


def _manhattan(p: Point, q: Point) -> float:
    """Return the |dx| + |dy| distance between two points."""
    return abs(p[0] - q[0]) + abs(p[1] - q[1])


class Router:
    """Routing graph over fixed channels; `route` adds the two ends per wire."""

    def __init__(
        self, horizontal: Sequence[Channel], vertical: Sequence[Channel]
    ) -> None:
        """Build the channel graph: channel edges plus off-channel stubs.

        Args:
            horizontal: Horizontal channels `(y, x_min, x_max)`.
            vertical: Vertical channels `(x, y_min, y_max)`.
        """
        hs, vs = sorted(horizontal), sorted(vertical)
        pts: set[Point] = set()
        for y, x0, x1 in hs:
            pts |= {(x0, y), (x1, y)}
        for x, y0, y1 in vs:
            pts |= {(x, y0), (x, y1)}
        for y, x0, x1 in hs:
            for x, y0, y1 in vs:
                if x0 <= x <= x1 and y0 <= y <= y1:
                    pts.add((x, y))
        stubs: list[tuple[Point, Point]] = []
        for p in sorted(pts):
            for y, x0, x1 in hs:
                if x0 <= p[0] <= x1 and 0 < abs(p[1] - y) <= STUB_REACH_PX:
                    stubs.append((p, (p[0], y)))
            for x, y0, y1 in vs:
                if y0 <= p[1] <= y1 and 0 < abs(p[0] - x) <= STUB_REACH_PX:
                    stubs.append((p, (x, p[1])))
        pts |= {q for _, q in stubs}
        self.points: list[Point] = sorted(pts)
        self.adj: dict[Point, list[tuple[Point, float]]] = {p: [] for p in self.points}
        for y, x0, x1 in hs:
            row = [p for p in self.points if p[1] == y and x0 <= p[0] <= x1]
            for p, q in zip(row, row[1:], strict=False):
                self._add(p, q, q[0] - p[0])
        for x, y0, y1 in vs:
            col = sorted(
                (p for p in self.points if p[0] == x and y0 <= p[1] <= y1),
                key=lambda p: (p[1], p[0]),
            )
            for p, q in zip(col, col[1:], strict=False):
                self._add(p, q, q[1] - p[1])
        for p, q in stubs:
            self._add(p, q, OFF_CHANNEL_COST * _manhattan(p, q))
        for p in self.adj:
            self.adj[p].sort()

    def _add(self, p: Point, q: Point, cost: float) -> None:
        """Add an undirected edge to the base graph."""
        if p == q:
            return
        self.adj.setdefault(p, []).append((q, cost))
        self.adj.setdefault(q, []).append((p, cost))

    def _end_edges(self, a: Point, b: Point) -> dict[Point, list[tuple[Point, float]]]:
        """Return the extra edges of one route: L-shaped stubs from each end."""
        extra: dict[Point, list[tuple[Point, float]]] = {}

        def add(p: Point, q: Point, cost: float) -> None:
            if p == q:
                return
            extra.setdefault(p, []).append((q, cost))
            extra.setdefault(q, []).append((p, cost))

        for end in (a, b):
            for p in self.points:
                if p in (a, b) or _manhattan(p, end) > END_STUB_REACH_PX:
                    continue
                for corner in ((p[0], end[1]), (end[0], p[1])):
                    add(end, corner, OFF_CHANNEL_COST * _manhattan(end, corner))
                    add(corner, p, OFF_CHANNEL_COST * _manhattan(corner, p))
        if a[0] == b[0] or a[1] == b[1]:
            add(a, b, OFF_CHANNEL_COST * _manhattan(a, b))
        else:
            for corner in ((a[0], b[1]), (b[0], a[1])):
                add(a, corner, OFF_CHANNEL_COST * _manhattan(a, corner))
                add(corner, b, OFF_CHANNEL_COST * _manhattan(corner, b))
        for p in extra:
            extra[p].sort()
        return extra

    def route(self, a: Point, b: Point) -> list[Point]:
        """Return the cheapest right-angle path from `a` to `b` along the channels.

        A step along a channel costs its length, a step off a channel
        `OFF_CHANNEL_COST` times its length, and every point `POINT_COST`. Equal
        costs go to the smaller predecessor point, so the result is
        deterministic. A direct L from `a` to `b` is always available.

        Args:
            a: Start point (node 0).
            b: End point (last node).

        Returns:
            The simplified path from `a` to `b`.

        Raises:
            XmlEditError: If `b` cannot be reached from `a`.
        """
        extra = self._end_edges(a, b)
        dist: dict[Point, float] = {a: 0.0}
        prev: dict[Point, Point] = {}
        heap: list[tuple[float, Point]] = [(0.0, a)]
        done: set[Point] = set()
        while heap:
            d, p = heapq.heappop(heap)
            if p in done:
                continue
            done.add(p)
            if p == b:
                break
            for q, cost in [*self.adj.get(p, []), *extra.get(p, [])]:
                if q in done:
                    continue
                nd = d + cost + POINT_COST
                old = dist.get(q)
                if old is None or nd < old or (nd == old and p < prev[q]):
                    dist[q] = nd
                    prev[q] = p
                    heapq.heappush(heap, (nd, q))
        if b not in done:
            raise XmlEditError(f"No channel path from {a} to {b}")
        path = [b]
        while path[-1] != a:
            path.append(prev[path[-1]])
        path.reverse()
        return simplify(path)


def simplify(path: Sequence[Point]) -> list[Point]:
    """Drop repeated points and middle points in line with both neighbours.

    Args:
        path: Points in order.

    Returns:
        The path with every kept middle point a corner.
    """
    out: list[Point] = []
    for p in path:
        if out and out[-1] == p:
            continue
        while len(out) >= 2 and (
            out[-2][0] == out[-1][0] == p[0] or out[-2][1] == out[-1][1] == p[1]
        ):
            out.pop()
        if out and out[-1] == p:
            continue
        out.append(p)
    return out


def check_path(path: Sequence[Point]) -> None:
    """Raise unless every segment is axis-aligned, non-zero and a real corner.

    Args:
        path: Points in order.

    Raises:
        XmlEditError: On a diagonal or zero-length segment, or a middle point in
            line with its neighbours (which includes doubling back).
    """
    if len(path) < 2:
        raise XmlEditError(f"Path {path} has fewer than two points")
    for p, q in zip(path, path[1:], strict=False):
        if p == q:
            raise XmlEditError(f"Zero-length segment at {p}")
        if p[0] != q[0] and p[1] != q[1]:
            raise XmlEditError(f"Diagonal segment {p} -> {q}")
    for p, m, q in zip(path, path[1:], path[2:], strict=False):
        if p[0] == m[0] == q[0] or p[1] == m[1] == q[1]:
            raise XmlEditError(f"Middle point {m} is not a corner")
