"""Shared fixtures: the real base sub, the committed built sub and the game's prefabs."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import Executor, ProcessPoolExecutor
import os
from pathlib import Path
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import build, check, subfile


@pytest.fixture(scope="session")
def game_dir() -> Path:
    """Return `BAROTRAUMA_DIR`, or skip the test when it is not the game folder.

    The build's check and the check tests read item prefabs from the game.
    """
    raw = os.environ.get("BAROTRAUMA_DIR", "").strip()
    if not raw or not Path(raw).is_dir():
        pytest.skip(
            "BAROTRAUMA_DIR is not set to the game folder: the build and this test "
            "read prefabs from the game"
        )
    return Path(raw)


@pytest.fixture(scope="session")
def base_xml() -> str:
    """Return the decompressed XML of the unmodified `base/R-278 #Dugang 1.0.0.sub`."""
    return subfile.read_sub(build.BASE_SUB_PATH)


@pytest.fixture(scope="session")
def built_xml() -> str:
    """Return the decompressed XML of the committed `R-278 #Dugang/R-278 #Dugang.sub`."""
    return subfile.read_sub(build.OUTPUT_SUB_PATH)


@pytest.fixture(scope="session")
def unboxed_xml(game_dir: Path, base_xml: str) -> str:
    """Return the build with `circuit_boxes` skipped: every logic fix, no boxes."""
    return build.build_xml(base_xml, skip=("circuit_boxes",))


@pytest.fixture(scope="session")
def prefabs(game_dir: Path) -> dict[str, dict[str, object]]:
    """Return the item prefabs scanned from `BAROTRAUMA_DIR`."""
    return check.load_prefabs()


DEFAULT_SIM_WORKERS = 2


def sim_workers() -> int:
    """Worker count for the simulated scenarios.

    `DUGANG_SIM_WORKERS` overrides the default of 2, capped at a quarter of the
    cores so a test run never loads the whole machine.
    """
    cap = max(1, (os.cpu_count() or 1) // 4)
    raw = os.environ.get("DUGANG_SIM_WORKERS", "").strip()
    wanted = int(raw) if raw.isdigit() and int(raw) > 0 else DEFAULT_SIM_WORKERS
    return min(wanted, cap)


@pytest.fixture(scope="session")
def pool() -> Iterator[Executor]:
    """A small process pool for the simulated scenarios (see `sim_workers`)."""
    with ProcessPoolExecutor(max_workers=sim_workers()) as executor:
        yield executor
