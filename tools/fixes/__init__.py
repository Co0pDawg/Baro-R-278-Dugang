"""Scripted text-level fixes for the R-278 Dugang, applied in order by `tools/build.py`."""

from __future__ import annotations

from collections.abc import Callable

from tools.fixes import (
    airlock_emergency,
    airlock_pump_failure,
    airlock_reset,
    alarm_gaps,
    circuit_boxes,
    description,
    docked_hold,
    lower_hatch,
    motion_sensors,
    reactor_control,
    unused_parts,
    weapons_charge,
)

ALL_FIXES: tuple[tuple[str, Callable[[str], str]], ...] = tuple(
    (module.NAME, module.apply)
    for module in (
        reactor_control,
        docked_hold,
        weapons_charge,
        airlock_reset,
        airlock_emergency,
        airlock_pump_failure,
        lower_hatch,
        alarm_gaps,
        motion_sensors,
        unused_parts,
        description,
        circuit_boxes,
    )
)

__all__ = ["ALL_FIXES"]
