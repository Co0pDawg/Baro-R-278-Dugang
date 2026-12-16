"""F10: remove two parts with no wires (equalscomponent@-568,136, memorycomponent@-912,152)."""

from __future__ import annotations

from tools.fixes.edit import SubEdit, already_applied
from tools.xmltext import XmlEditError, find_items

NAME = "unused_parts"
PARTS = (
    ("equalscomponent", (-568, 136, 15, 13)),
    ("memorycomponent", (-912, 152, 16, 16)),
)


def apply(text: str) -> str:
    """Remove the unwired parts."""
    edit = SubEdit(text)
    if not find_items(edit.blocks, identifier=PARTS[0][0], rect=PARTS[0][1]):
        raise already_applied(NAME)
    for identifier, rect in PARTS:
        item_id = edit.find(identifier, rect)
        if any(edit.elem(item_id).iter("link")):
            raise XmlEditError(f"{identifier}@{rect} is wired")
        edit.remove_item(item_id)
    return edit.commit()
