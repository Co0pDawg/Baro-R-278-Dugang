"""F7: the lower hatch closes before the lower dock opens, and stays closed.

Base: with switch#2528 on, the hatch (hatch@912,-399) only heard of an undock
through delay#695, 1 s after the press, while the dock opened at 0.6 s; and
equals#2552 -> relay#2521 -> hatch toggle could only ever send "0", which a
toggle ignores. Now and#702 (dock pressed while docked) also feeds
equals#2551.signal_in2 directly, so the hatch gets set_state "0" in the press
frame; equals#2552 and the relay#2521 toggle wire are removed.
"""

from __future__ import annotations

from tools.fixes.edit import SubEdit, already_applied
from tools.xmltext import find_items

NAME = "lower_hatch"
PRESS_AND = ("andcomponent", (1057, -421, 16, 16))
HATCH_EQUALS = ("equalscomponent", (1152, -424, 16, 16))
DEAD_EQUALS = ("equalscomponent", (1152, -440, 16, 16))
HATCH_RELAY = ("relaycomponent", (1168, -425, 16, 16))
HATCH = ("hatch", (912, -399, 128, 49))


def apply(text: str) -> str:
    """Rewire the lower hatch; see the module docstring."""
    edit = SubEdit(text)
    if not find_items(edit.blocks, identifier=DEAD_EQUALS[0], rect=DEAD_EQUALS[1]):
        raise already_applied(NAME)
    press = edit.find(*PRESS_AND)
    equals = edit.find(*HATCH_EQUALS)
    relay = edit.find(*HATCH_RELAY)
    hatch = edit.find(*HATCH)
    edit.remove_item(edit.find(*DEAD_EQUALS))
    edit.disconnect(relay, "signal_out1", hatch, "toggle")
    edit.connect(press, "signal_out", equals, "signal_in2", like=press)
    return edit.commit()
