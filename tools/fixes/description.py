"""F11: the sub's own name in the description reads Dugang, not Dugong.

Only "the R-278 Dugong" changes; "the Dugong submarine" names the vanilla sub
the R-278 is based on and stays.
"""

from __future__ import annotations

import re

from tools.fixes.edit import already_applied
from tools.xmltext import XmlEditError, set_attr_in_tag

NAME = "description"
OLD = "the R-278 Dugong"
NEW = "the R-278 Dugang"


def apply(text: str) -> str:
    """Correct the sub's name in the root description."""
    header = re.search(r"<Submarine\b[^>]*>", text)
    if header is None:
        raise XmlEditError("no <Submarine> tag")
    match = re.search(r'\sdescription="([^"]*)"', header.group(0))
    if match is None:
        raise XmlEditError("no description on <Submarine>")
    old = match.group(1)
    if old.count(OLD) != 1:
        if NEW in old:
            raise already_applied(NAME)
        raise XmlEditError(f"expected one {OLD!r} in the description")
    return set_attr_in_tag(
        text, "Submarine", "description", old.replace(OLD, NEW), expected_old=old
    )
