"""Shared fixtures: the real base sub, the committed built sub and the game's prefabs."""

from __future__ import annotations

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

    The build and every test that builds or loads prefabs need the game: the
    fixes read structure prefabs from it, and `PREFABS_CACHE` does not hold them.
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
    """Return the decompressed XML of the unmodified `base/Gladius 1.0.2.sub`."""
    return subfile.read_sub(build.BASE_SUB_PATH)


@pytest.fixture(scope="session")
def built_xml() -> str:
    """Return the decompressed XML of the committed `Gladius/Gladius.sub`."""
    return subfile.read_sub(build.OUTPUT_SUB_PATH)


@pytest.fixture(scope="session")
def prefabs(game_dir: Path) -> dict[str, dict[str, object]]:
    """Return the item prefabs scanned from `BAROTRAUMA_DIR`."""
    return check.load_prefabs()
