"""F1: proportional reactor control in place of the bang-bang loop.

Base: greater#1946 sends 7500 when load > power, divide#1947 turns that into a
fission rate and sigchk#1945 a turbine rate, so the reactor swings between
full and nothing. Now, through relay#1570 as before:

- turbine = load / 32 (3200 kW MaxPowerOutput, so the turbine % matches the load);
- fission = turbine * 77 / fuel, built as turbine / (fuel / 77) on the reused
  divide#1947, since the sub has no multiply component to clone;
- fuel_out "0" sends fission "0" through a new signal check, because a divide by
  0 sends nothing (`DivideComponent.cs`, `ArithmeticComponent.cs`: NaN is not
  sent) and the reactor would keep its last target.
"""

from __future__ import annotations

from tools.fixes.edit import SubEdit, already_applied
from tools.xmltext import find_items

NAME = "reactor_control"
REACTOR = ("reactor1", (-880, -214, 321, 191))
RELAY = ("relaycomponent", (-864, -425, 16, 16))
GREATER = ("greatercomponent", (-896, -409, 15, 13))
DIVIDE = ("dividecomponent", (-896, -440, 15, 12))
SIGCHK = ("signalcheckcomponent", (-896, -424, 15, 13))
TURBINE_DIVISOR = "32"
FISSION_FACTOR = "77"
FULL_RANGE = {
    "DivideComponent": {"ClampMin": "-999999", "ClampMax": "999999", "TimeFrame": "0"}
}


def apply(text: str) -> str:
    """Rewire the reactor's automatic control; see the module docstring."""
    edit = SubEdit(text)
    if not find_items(edit.blocks, identifier=GREATER[0], rect=GREATER[1]):
        raise already_applied(NAME)
    reactor = edit.find(*REACTOR)
    relay = edit.find(*RELAY)
    divide = edit.find(*DIVIDE)
    edit.remove_item(edit.find(*GREATER))
    edit.remove_item(edit.find(*SIGCHK))
    edit.disconnect(reactor, "fuel_out", divide, "signal_in2")

    mem_32 = edit.add_part(
        "memorycomponent", divide, {"MemoryComponent": {"Value": TURBINE_DIVISOR}}
    )
    turbine = edit.add_part("dividecomponent", divide, FULL_RANGE)
    edit.connect(reactor, "load_value_out", turbine, "signal_in1", like=divide)
    edit.connect(mem_32, "signal_out", turbine, "signal_in2", like=divide)
    edit.connect(turbine, "signal_out", relay, "signal_in1", like=divide)
    edit.connect(turbine, "signal_out", divide, "signal_in1")

    mem_77 = edit.add_part(
        "memorycomponent", divide, {"MemoryComponent": {"Value": FISSION_FACTOR}}
    )
    fuel_scaled = edit.add_part("dividecomponent", divide, FULL_RANGE)
    edit.connect(reactor, "fuel_out", fuel_scaled, "signal_in1", like=divide)
    edit.connect(mem_77, "signal_out", fuel_scaled, "signal_in2", like=divide)
    edit.connect(fuel_scaled, "signal_out", divide, "signal_in2")

    no_fuel = edit.add_part(
        "signalcheckcomponent",
        relay,
        {
            "SignalCheckComponent": {
                "TargetSignal": "0",
                "Output": "0",
                "FalseOutput": "",
            }
        },
    )
    edit.connect(reactor, "fuel_out", no_fuel, "signal_in", like=divide)
    edit.connect(no_fuel, "signal_out", relay, "signal_in2")
    return edit.commit()
