"""F9: every motion detector ignores dead bodies (IgnoreDead=True).

A moving corpse in a door sensor's range kept the door open
(`MotionSensor.cs:346`: with IgnoreDead a dead character is skipped).
"""

from __future__ import annotations

from tools.fixes.edit import SubEdit
from tools.xmltext import find_items

NAME = "motion_sensors"
EXPECTED = 13


def apply(text: str) -> str:
    """Set IgnoreDead on all 13 motion detectors."""
    edit = SubEdit(text)
    sensors = find_items(
        edit.blocks,
        identifier="motiondetector",
        expected=EXPECTED,
        label="motiondetector",
    )
    for sensor in sensors:
        edit.set_attr(sensor.item_id, "MotionSensor", "IgnoreDead", "True", old="False")
    return edit.commit()
