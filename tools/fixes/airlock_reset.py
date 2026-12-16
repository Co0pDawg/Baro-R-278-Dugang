"""F4: 'Reset airlock' sets the sequencer relays to their idle states.

Base: sigchk#2743 -> relay#2749 TOGGLED nine sequencer relays, so a reset from
any state but idle scrambled them. Now relay#2749 sets them: on = 2020, 1991,
2010, 2018, 2023 (signal_out1) and 1988 (signal_out2); off = 2008, 2019, 2002
through a new signal check on signal_out2 that turns "1" into "0". The idle
states are the saved IsOn values. delay#1990 (the end of a cycle) also sets
1988, 1991 and 2020 on instead of toggling them.
"""

from __future__ import annotations

from tools.fixes.edit import SubEdit, already_applied

NAME = "airlock_reset"
RESET_RELAY = ("relaycomponent", (-448, 136, 16, 16))
CYCLE_DELAY = ("delaycomponent", (-352, 408, 16, 16))
RESET_TEXT = ("signalcheckcomponent", (-432, 120, 16, 16))
RELAY_RECTS = {
    1988: (-144, 376, 16, 16),
    1991: (-336, 408, 16, 16),
    2002: (-320, 392, 16, 16),
    2008: (-224, 392, 16, 16),
    2010: (-224, 408, 16, 16),
    2018: (-176, 400, 16, 16),
    2019: (-80, 376, 16, 16),
    2020: (-368, 408, 16, 16),
    2023: (-336, 376, 16, 16),
}
OUT1_TOGGLES = (2020, 1991, 2010, 2008, 2002)
OUT2_TOGGLES = (2023, 2018, 2019, 1988)
OUT1_ON = (2020, 1991, 2010, 2018, 2023)
OUT2_ON = (1988,)
OFF = (2008, 2019, 2002)
DELAY_ON = (1988, 1991, 2020)
OLD_TEXT = (
    "The airlock settings have been reset. Enter the command again if you see "
    "that the airlock is not working correctly"
)
NEW_TEXT = "The airlock settings have been reset."


def apply(text: str) -> str:
    """Rewire the airlock reset; see the module docstring."""
    edit = SubEdit(text)
    reset = edit.find(*RESET_RELAY)
    delay = edit.find(*CYCLE_DELAY)
    relays = {
        name: edit.find("relaycomponent", rect) for name, rect in RELAY_RECTS.items()
    }
    if edit.links(relays[2010], "set_state"):
        raise already_applied(NAME)
    for pin, names in (("signal_out1", OUT1_TOGGLES), ("signal_out2", OUT2_TOGGLES)):
        for name in names:
            edit.disconnect(reset, pin, relays[name], "toggle")
    for name in DELAY_ON:
        edit.disconnect(delay, "signal_out", relays[name], "toggle")

    for name in OUT1_ON:
        edit.connect(reset, "signal_out1", relays[name], "set_state", like=reset)
    for name in OUT2_ON:
        edit.connect(reset, "signal_out2", relays[name], "set_state", like=reset)
    to_zero = edit.add_part(
        "signalcheckcomponent",
        reset,
        {
            "SignalCheckComponent": {
                "TargetSignal": "1",
                "Output": "0",
                "FalseOutput": "",
            }
        },
    )
    edit.connect(reset, "signal_out2", to_zero, "signal_in", like=reset)
    for name in OFF:
        edit.connect(to_zero, "signal_out", relays[name], "set_state", like=reset)
    for name in DELAY_ON:
        edit.connect(delay, "signal_out", relays[name], "set_state", like=delay)

    edit.set_attr(
        edit.find(*RESET_TEXT), "SignalCheckComponent", "Output", NEW_TEXT, old=OLD_TEXT
    )
    return edit.commit()
