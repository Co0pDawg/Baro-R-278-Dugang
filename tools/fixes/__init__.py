"""Scripted text-level fixes for the R-278 Dugang, applied in order by `tools/build.py`."""

from __future__ import annotations

from collections.abc import Callable

ALL_FIXES: tuple[tuple[str, Callable[[str], str]], ...] = ()

__all__ = ["ALL_FIXES"]
