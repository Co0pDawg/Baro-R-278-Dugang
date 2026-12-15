"""F5: emergency mode never opens both airlock doors.

Base: in emergency the door buttons (relay#1998.signal_out1) toggled both doors,
which could leave both open; the sequencer relays 1995/1996 were cut off
through relay#1988, which is itself toggled by the cycle, so in some phases
they kept driving the doors. Now:

- the buttons toggle only the outer door (door@-460,352);
- in emergency the inner door's set_state is NOT(outer door state), from
  not#2101 through relay#1998 signal_in2/signal_out2;
- not#1997 (NOT emergency) sets relays 1995/1996 directly.
"""

from __future__ import annotations

from tools.fixes.edit import SubEdit, already_applied

NAME = "airlock_emergency"
BUTTON_RELAY = ("relaycomponent", (-160, 399, 16, 16))
INNER_DOOR = ("door", (-236, 352, 49, 208))
OUTER_NOT = ("notcomponent", (-415, 375, 16, 16))
EMERGENCY_NOT = ("notcomponent", (-48, 400, 16, 16))
CYCLE_RELAY = ("relaycomponent", (-144, 376, 16, 16))
DOOR_RELAYS = (
    ("relaycomponent", (-384, 408, 16, 16)),
    ("relaycomponent", (-384, 392, 16, 16)),
)


def apply(text: str) -> str:
    """Rewire the emergency door control; see the module docstring."""
    edit = SubEdit(text)
    buttons = edit.find(*BUTTON_RELAY)
    inner = edit.find(*INNER_DOOR)
    outer_not = edit.find(*OUTER_NOT)
    emergency_not = edit.find(*EMERGENCY_NOT)
    cycle = edit.find(*CYCLE_RELAY)
    door_relays = [edit.find(*spec) for spec in DOOR_RELAYS]
    if edit.links(buttons, "signal_in2"):
        raise already_applied(NAME)
    edit.disconnect(buttons, "signal_out1", inner, "toggle")
    edit.connect(outer_not, "signal_out", buttons, "signal_in2", like=buttons)
    edit.connect(buttons, "signal_out2", inner, "set_state", like=buttons)
    for relay in door_relays:
        edit.disconnect(cycle, "signal_out1", relay, "set_state")
        edit.connect(emergency_not, "signal_out", relay, "set_state", like=cycle)
    return edit.commit()
