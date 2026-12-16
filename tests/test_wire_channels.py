"""Wire router: path clean-up, path checks and routes along and off the channels."""

from __future__ import annotations

import pytest

from tools.fixes import wire_channels as wc
from tools.xmltext import XmlEditError, iter_item_blocks


def test_simplify_keeps_only_corners() -> None:
    """Repeated points, points in line and doubling back are dropped."""
    path = [(0, 0), (0, 0), (5, 0), (9, 0), (9, 4), (9, 2), (12, 2)]
    assert wc.simplify(path) == [(0, 0), (9, 0), (9, 2), (12, 2)]


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ([(0, 0)], "fewer than two points"),
        ([(0, 0), (0, 0)], "Zero-length segment"),
        ([(0, 0), (3, 4)], "Diagonal segment"),
        ([(0, 0), (5, 0), (9, 0)], "is not a corner"),
        ([(0, 0), (5, 0), (2, 0)], "is not a corner"),
    ],
)
def test_check_path_rejects(path: list[tuple[float, float]], message: str) -> None:
    """Each malformed path raises."""
    with pytest.raises(XmlEditError, match=message):
        wc.check_path(path)


def test_route_follows_a_channel_and_works_without_one() -> None:
    """A route prefers the channel beside it; with no channels it is a plain L."""
    router = wc.Router([(50.0, 0.0, 1000.0)], [])
    path = router.route((0.0, 0.0), (1000.0, 0.0))
    assert path == [(0.0, 0.0), (0.0, 50.0), (1000.0, 50.0), (1000.0, 0.0)]
    wc.check_path(path)
    plain = wc.Router([], []).route((0.0, 0.0), (30.0, 40.0))
    assert len(plain) == 3
    wc.check_path(plain)


def test_route_to_an_unreachable_point_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no edges from either end, the router raises instead of guessing."""
    router = wc.Router([], [])
    monkeypatch.setattr(router, "_end_edges", lambda _a, _b: {})
    with pytest.raises(XmlEditError, match="No channel path"):
        router.route((0.0, 0.0), (30.0, 40.0))


def test_wire_points_rejects_an_odd_node_list() -> None:
    """A wire whose `nodes` holds half a point raises."""
    xml = (
        '<Submarine name="t">\n'
        '  <Item name="" identifier="wire" ID="7" rect="0,0,16,16">\n'
        '    <Wire nodes="1;2;3" />\n'
        "  </Item>\n"
        "</Submarine>"
    )
    (block,) = iter_item_blocks(xml)
    with pytest.raises(XmlEditError, match="Wire #7 has malformed nodes"):
        wc.wire_points(block)
