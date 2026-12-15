"""F3: the weapons charge-rate check sends 40 (% of 1000) when nothing overrides it.

sigchk#2467 had Output "", so the supercapacitors kept their saved
RechargeSpeed 400 of MaxRechargeSpeed 1000 only until a signal arrived. The
terminal command 'Weapons charge rate <value>' still overrides it via set_output.
"""

from __future__ import annotations

from tools.fixes.edit import SubEdit

NAME = "weapons_charge"
CHARGE_CHECK = ("signalcheckcomponent", (-560, -136, 16, 16))
DEFAULT_RATE = "40"


def apply(text: str) -> str:
    """Set the default charge rate output."""
    edit = SubEdit(text)
    check = edit.find(*CHARGE_CHECK)
    edit.set_attr(check, "SignalCheckComponent", "Output", DEFAULT_RATE, old="")
    return edit.commit()
