"""F6: a broken airlock pump puts the airlock into emergency mode by itself.

The pump's condition_out (an integer percent, sent every frame and also at
condition 0: `Repairable.cs:448-475`, `Item.cs:2939`) feeds a new greater whose
other input is a memory holding 10.5, so condition <= 10 sends "1" into
or#2660 (the emergency OR). A repaired pump sends "0", which the OR ignores, so
emergency ends with the lever and battery checks.
"""

from __future__ import annotations

from tools.fixes.edit import SubEdit, already_applied

NAME = "airlock_pump_failure"
PUMP = ("smallpump", (-356, 197, 110, 64))
EMERGENCY_OR = ("orcomponent", (-160, 135, 16, 16))
THRESHOLD = "10.5"


def apply(text: str) -> str:
    """Wire the pump's condition into the emergency OR."""
    edit = SubEdit(text)
    pump = edit.find(*PUMP)
    emergency = edit.find(*EMERGENCY_OR)
    if edit.links(pump, "condition_out"):
        raise already_applied(NAME)
    limit = edit.add_part(
        "memorycomponent", emergency, {"MemoryComponent": {"Value": THRESHOLD}}
    )
    broken = edit.add_part(
        "greatercomponent",
        emergency,
        {"GreaterComponent": {"Output": "1", "FalseOutput": "0", "TimeFrame": "0"}},
    )
    edit.connect(limit, "signal_out", broken, "signal_in1", like=emergency)
    edit.connect(pump, "condition_out", broken, "signal_in2", like=emergency)
    edit.connect(broken, "signal_out", emergency, "signal_in2", like=emergency)
    return edit.commit()
