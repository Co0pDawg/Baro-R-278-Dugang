"""`SubEdit` guards: each edit the helper must refuse on the real base sub."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from tools.fixes.edit import SubEdit
from tools.xmltext import XmlEditError

HOLD_AND = ("andcomponent", (-479, -440, 16, 16))
LEVER = ("lever", (-494, -322, 31, 31))


def _no_such_item(edit: SubEdit, hold: int, _lever: int) -> None:
    edit.find(HOLD_AND[0], (0, 0, 1, 1))


def _no_such_pin(edit: SubEdit, hold: int, _lever: int) -> None:
    edit.links(hold, "bogus")


def _wrong_old_value(edit: SubEdit, hold: int, _lever: int) -> None:
    edit.set_attr(hold, "AndComponent", "FalseOutput", "1", old="7")


def _no_such_wire(edit: SubEdit, hold: int, lever: int) -> None:
    edit.disconnect(hold, "signal_out", lever, "signal_out")


def _read_removed_item(edit: SubEdit, hold: int, _lever: int) -> None:
    edit.remove_item(hold)
    edit.block_text(hold)


def _unknown_part(edit: SubEdit, hold: int, _lever: int) -> None:
    edit.add_part("bogus", hold)


def _remove_new_item(edit: SubEdit, hold: int, _lever: int) -> None:
    edit.remove_item(edit.add_part("notcomponent", hold))


def _remove_item_with_new_wire(edit: SubEdit, hold: int, lever: int) -> None:
    edit.connect(lever, "signal_out", hold, "signal_in1")
    edit.remove_item(hold)


@pytest.mark.parametrize(
    ("action", "message"),
    [
        (_no_such_item, r"andcomponent@\(0, 0, 1, 1\)"),
        (_no_such_pin, "has no pin 'bogus'"),
        (_wrong_old_value, "FalseOutput"),
        (_no_such_wire, "expected 1 wire .*, found 0"),
        (_read_removed_item, "was removed"),
        (_unknown_part, "no bogus in the sub to clone"),
        (_remove_new_item, "was added by this fix"),
        (_remove_item_with_new_wire, "has new wire"),
    ],
)
def test_sub_edit_refuses(
    base_xml: str, action: Callable[[SubEdit, int, int], None], message: str
) -> None:
    """Each bad edit raises `XmlEditError` naming the problem."""
    edit = SubEdit(base_xml)
    with pytest.raises(XmlEditError, match=message):
        action(edit, edit.find(*HOLD_AND), edit.find(*LEVER))


def test_commit_without_edits_changes_nothing(base_xml: str) -> None:
    """A session with no edits writes the text back unchanged."""
    assert SubEdit(base_xml).commit() == base_xml
