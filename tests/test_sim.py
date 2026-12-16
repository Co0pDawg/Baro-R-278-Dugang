"""Simulator component semantics on small hand-made netlists."""

from __future__ import annotations

import pytest

from tools import sim


def _item(item_id: int, ident: str, comp: str, attrs: str, pins: str) -> str:
    return (
        f'<Item identifier="{ident}" ID="{item_id}" rect="{item_id * 20},0,16,16">'
        f"<{comp} {attrs} /><ConnectionPanel>{pins}</ConnectionPanel></Item>"
    )


def _wire(item_id: int) -> str:
    return f'<Item identifier="wire" ID="{item_id}" rect="0,0,16,16"><Wire /></Item>'


def _sub(*items: str) -> str:
    return '<Submarine name="t">' + "".join(items) + "</Submarine>"


def test_delay_coalesces_repeats_and_resets_on_change() -> None:
    """DelayComponent: a steady input passes through after the delay; a different
    signal clears the queue (`DelayComponent.cs:97-125`)."""
    xml = _sub(
        _item(
            1,
            "memorycomponent",
            "MemoryComponent",
            'Value="1"',
            '<output name="signal_out"><link w="9" /></output>',
        ),
        _item(
            2,
            "delaycomponent",
            "DelayComponent",
            'Delay="0.5" ResetWhenSignalReceived="False" ResetWhenDifferentSignalReceived="True"',
            '<input name="signal_in"><link w="9" /></input><output name="signal_out" />',
        ),
        _wire(9),
    )
    s = sim.Simulator(xml, seed=None)
    delay = s.nodes[2]
    assert isinstance(delay, sim.DelayNode)
    s.run(1)
    assert len(delay.queue) == 1
    memory = s.nodes[1]
    assert isinstance(memory, sim.MemoryNode)
    memory.value = "2"
    s.step()
    assert [entry[0] for entry in delay.queue] == ["2"]


def test_or_input_ignores_zero_and_divide_by_zero_sends_nothing() -> None:
    """A Boolean input ignores "0"; a divide by 0 sends no value."""
    xml = _sub(
        _item(
            1,
            "memorycomponent",
            "MemoryComponent",
            'Value="0"',
            '<output name="signal_out"><link w="8" /><link w="9" /></output>',
        ),
        _item(
            2,
            "orcomponent",
            "OrComponent",
            'Output="1" FalseOutput="0" TimeFrame="0"',
            '<input name="signal_in1"><link w="8" /></input><output name="signal_out" />',
        ),
        _item(
            3,
            "dividecomponent",
            "DivideComponent",
            'ClampMin="-999999" ClampMax="999999" TimeFrame="0"',
            '<input name="signal_in1" /><input name="signal_in2"><link w="9" /></input>'
            '<output name="signal_out" />',
        ),
        _wire(8),
        _wire(9),
    )
    s = sim.Simulator(xml, seed=None)
    gate, divide = s.nodes[2], s.nodes[3]
    assert isinstance(gate, sim.BooleanNode) and isinstance(divide, sim.ArithmeticNode)
    divide.record = True
    divide.since[0] = 0.0
    s.run(0.5)
    assert gate.last_output == "0"
    assert divide.sent == []


def test_dock_locks_after_a_delay_and_undocks_at_once() -> None:
    """set_state "1" locks after `LOCK_DELAY_S`; "0" undocks immediately."""
    xml = _sub(
        _item(
            1,
            "dockingport",
            "DockingPort",
            "",
            '<input name="set_state" /><output name="state_out" />',
        )
    )
    s = sim.Simulator(xml, seed=None)
    dock = s.nodes[1]
    assert isinstance(dock, sim.DockingPortNode)
    dock.receive("set_state", "1", s)
    s.run(0.5)
    assert not dock.docked
    s.run(0.6)
    assert dock.docked
    dock.receive("set_state", "0", s)
    assert not dock.docked


def test_signal_loop_raises() -> None:
    """A loop of parts that pass a signal on at once raises instead of dropping it."""
    relay = 'IsOn="True"'
    xml = _sub(
        _item(
            1,
            "relaycomponent",
            "RelayComponent",
            relay,
            '<input name="signal_in1"><link w="8" /></input>'
            '<output name="signal_out1"><link w="9" /></output>',
        ),
        _item(
            2,
            "relaycomponent",
            "RelayComponent",
            relay,
            '<input name="signal_in1"><link w="9" /></input>'
            '<output name="signal_out1"><link w="8" /></output>',
        ),
        _wire(8),
        _wire(9),
    )
    s = sim.Simulator(xml, seed=None)
    with pytest.raises(RecursionError, match="signal loop: 64 parts deep"):
        s.nodes[1].receive("signal_in1", "1", s)


def test_fork_is_independent() -> None:
    """A forked simulator shares the netlist but not the state."""
    xml = _sub(
        _item(
            1,
            "relaycomponent",
            "RelayComponent",
            'IsOn="True"',
            '<input name="toggle" /><output name="state_out" />',
        )
    )
    s = sim.Simulator(xml, seed=3)
    other = s.fork()
    relay = other.nodes[1]
    assert isinstance(relay, sim.RelayNode)
    relay.is_on = False
    assert s.typed("relaycomponent@20,0", sim.RelayNode).is_on
    assert other.netlist is s.netlist
