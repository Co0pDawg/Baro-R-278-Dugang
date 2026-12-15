"""F8: every dry room's water detector raises both the flood and pressure alarms.

Three detectors were missing from one chain each; each joins the nearest OR of
that chain (a second wire on a Boolean input acts as OR, "0" being ignored):

- medbay waterdetector@965,-98 signal_out -> flood OR@1136,-122;
- engine room waterdetector@-1433,-291 high_pressure -> pressure OR@257,-440;
- oxygen room waterdetector@1168,-385 high_pressure -> pressure OR@513,-440.
"""

from __future__ import annotations

from tools.fixes.edit import SubEdit, already_applied

NAME = "alarm_gaps"
MEDBAY = ("waterdetector", (965, -98, 20, 14))
ENGINE = ("waterdetector", (-1433, -291, 20, 14))
OXYGEN = ("waterdetector", (1168, -385, 24, 16))
FLOOD_OR = ("orcomponent", (1136, -122, 16, 13))
PRESSURE_OR_ENGINE = ("orcomponent", (257, -440, 16, 16))
PRESSURE_OR_OXYGEN = ("orcomponent", (513, -440, 16, 16))


def apply(text: str) -> str:
    """Wire the three missing detector outputs."""
    edit = SubEdit(text)
    medbay, engine, oxygen = (edit.find(*s) for s in (MEDBAY, ENGINE, OXYGEN))
    if edit.links(engine, "high_pressure"):
        raise already_applied(NAME)
    flood_or = edit.find(*FLOOD_OR)
    edit.connect(medbay, "signal_out", flood_or, "signal_in1", like=flood_or)
    pressure_engine = edit.find(*PRESSURE_OR_ENGINE)
    edit.connect(
        engine, "high_pressure", pressure_engine, "signal_in1", like=pressure_engine
    )
    pressure_oxygen = edit.find(*PRESSURE_OR_OXYGEN)
    edit.connect(
        oxygen, "high_pressure", pressure_oxygen, "signal_in1", like=pressure_oxygen
    )
    return edit.commit()
