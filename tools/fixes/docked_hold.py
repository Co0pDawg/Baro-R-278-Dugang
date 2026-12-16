"""F2: hold the reactor at 0 while docked, with a latched fallback.

Base: and#2694 (dock state AND switch#2695) sends "0" to set_fissionrate only,
while relay#1570 keeps sending the automatic rates, so the two fight.

Now and#2694 sends "0" while holding and "1" otherwise (FalseOutput "" -> "1"):

- relay#1570.set_state = lever#840 AND (not holding OR hold released), through
  a new AND whose second input takes both and#2694 and NOT(latch); a Boolean
  input ignores "0", so two wires on it act as OR;
- while holding, and#2694's "0" passes the latch relay to a signal check that
  sends "0" to set_fissionrate and set_turbineoutput;
- fallback: while holding, unless grid power (jb#1765) is above 80% of the load,
  5 s without it turn the latch relay off until the hold ends (undocked or
  switch#2695 off), which turns it back on. A NOT with ContinuousOutput sends
  "1" when no reading arrives, so a broken box, which sends no power or load
  value (`PowerTransfer.cs`), also releases the hold. An overloaded box keeps
  sending both until it breaks.
"""

from __future__ import annotations

from tools.fixes.edit import SubEdit, already_applied

NAME = "docked_hold"
REACTOR = ("reactor1", (-880, -214, 321, 191))
RELAY = ("relaycomponent", (-864, -425, 16, 16))
HOLD_AND = ("andcomponent", (-479, -440, 16, 16))
LEVER = ("lever", (-494, -322, 31, 31))
JUNCTION_BOX = ("junctionbox", (1303, 62, 54, 90))
RELEASE_DELAY_S = "5"
# The dock counts as supplying the sub above load / 1.25 = 80% of the load.
LOAD_DIVISOR = "1.25"


def apply(text: str) -> str:
    """Rewire the docked hold; see the module docstring."""
    edit = SubEdit(text)
    reactor = edit.find(*REACTOR)
    relay = edit.find(*RELAY)
    hold = edit.find(*HOLD_AND)
    lever = edit.find(*LEVER)
    jbox = edit.find(*JUNCTION_BOX)
    if edit.links(jbox, "power_value_out"):
        raise already_applied(NAME)
    edit.set_attr(hold, "AndComponent", "FalseOutput", "1", old="")
    edit.disconnect(hold, "signal_out", reactor, "set_fissionrate")
    edit.disconnect(lever, "signal_out", relay, "set_state")

    def gate(identifier: str, tag: str, **attrs: str) -> int:
        return edit.add_part(identifier, hold, {tag: attrs})

    auto = gate(
        "andcomponent", "AndComponent", Output="1", FalseOutput="0", TimeFrame="0"
    )
    latch = gate("relaycomponent", "RelayComponent", IsOn="True")
    zero = gate(
        "signalcheckcomponent",
        "SignalCheckComponent",
        TargetSignal="0",
        Output="0",
        FalseOutput="",
    )
    not_latch = gate("notcomponent", "NotComponent", ContinuousOutput="False")
    reset = gate(
        "signalcheckcomponent",
        "SignalCheckComponent",
        TargetSignal="1",
        Output="1",
        FalseOutput="",
    )
    not_hold = gate("notcomponent", "NotComponent", ContinuousOutput="False")
    divisor = gate("memorycomponent", "MemoryComponent", Value=LOAD_DIVISOR)
    enough = gate(
        "dividecomponent",
        "DivideComponent",
        ClampMin="-999999",
        ClampMax="999999",
        TimeFrame="0",
    )
    supplied = gate(
        "greatercomponent",
        "GreaterComponent",
        Output="1",
        FalseOutput="0",
        TimeFrame="0",
    )
    short = gate("notcomponent", "NotComponent", ContinuousOutput="True")
    short_holding = gate(
        "andcomponent", "AndComponent", Output="1", FalseOutput="0", TimeFrame="0"
    )
    wait = gate(
        "delaycomponent",
        "DelayComponent",
        Delay=RELEASE_DELAY_S,
        ResetWhenSignalReceived="False",
        ResetWhenDifferentSignalReceived="True",
    )
    release = gate(
        "signalcheckcomponent",
        "SignalCheckComponent",
        TargetSignal="1",
        Output="0",
        FalseOutput="",
    )

    # relay#1570 follows the lever unless the hold is on and not released.
    edit.connect(lever, "signal_out", auto, "signal_in1", like=hold)
    edit.connect(hold, "signal_out", auto, "signal_in2")
    edit.connect(not_latch, "signal_out", auto, "signal_in2", like=hold)
    edit.connect(auto, "signal_out", relay, "set_state", like=hold)
    edit.connect(latch, "state_out", not_latch, "signal_in", like=hold)
    # While holding and not released, both reactor pins get "0".
    edit.connect(hold, "signal_out", latch, "signal_in1")
    edit.connect(latch, "signal_out1", zero, "signal_in", like=hold)
    edit.connect(zero, "signal_out", reactor, "set_fissionrate", like=hold)
    edit.connect(zero, "signal_out", reactor, "set_turbineoutput", like=hold)
    # The hold ending re-arms the latch.
    edit.connect(hold, "signal_out", reset, "signal_in")
    edit.connect(reset, "signal_out", latch, "set_state", like=hold)
    # Too little power, or no reading, for 5 s while holding releases the latch.
    edit.connect(jbox, "load_value_out", enough, "signal_in1", like=hold)
    edit.connect(divisor, "signal_out", enough, "signal_in2", like=hold)
    edit.connect(jbox, "power_value_out", supplied, "signal_in1", like=hold)
    edit.connect(enough, "signal_out", supplied, "signal_in2", like=hold)
    edit.connect(supplied, "signal_out", short, "signal_in", like=hold)
    edit.connect(short, "signal_out", short_holding, "signal_in1", like=hold)
    edit.connect(hold, "signal_out", not_hold, "signal_in")
    edit.connect(not_hold, "signal_out", short_holding, "signal_in2", like=hold)
    edit.connect(short_holding, "signal_out", wait, "signal_in", like=hold)
    edit.connect(wait, "signal_out", release, "signal_in", like=hold)
    edit.connect(release, "signal_out", latch, "set_state", like=hold)
    return edit.commit()
