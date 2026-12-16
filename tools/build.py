"""Build the patched submarine file deterministically from the tracked base sub."""

from __future__ import annotations

from collections.abc import Collection
import hashlib
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import check, subfile
from tools.fixes import ALL_FIXES
from tools.xmltext import XmlEditError, set_attr_in_tag

BASE_SUB_PATH = REPO_ROOT / "base" / "R-278 #Dugang 1.0.0.sub"
OUTPUT_SUB_PATH = REPO_ROOT / "R-278 #Dugang" / "R-278 #Dugang.sub"


def derive_checkval(xml_text: str) -> str:
    """Derive a deterministic 31-bit non-negative integer `checkval` from XML content.

    Matches Barotrauma's `Submarine.SaveToXElement` (`Submarine.cs:2120`,
    `Rand.Int(int.MaxValue)`) and `SubmarineInfo.Init` (`SubmarineInfo.cs:91,485`,
    32-bit signed `int` `EqualityCheckVal`).

    Args:
        xml_text: Submarine XML text containing a `<Submarine ... checkval="...">` header.

    Returns:
        Decimal string in `0..2147483647` derived from the first 31 bits of
        SHA-256 over the XML text with `checkval=""`.
    """
    blanked = set_attr_in_tag(xml_text, "Submarine", "checkval", "")
    digest = hashlib.sha256(blanked.encode("utf-8")).digest()
    return str(int.from_bytes(digest[:4], "big") >> 1)


def build_xml(base_xml: str, *, skip: Collection[str] = ()) -> str:
    """Apply the scripted fixes and a derived `checkval` to base XML.

    Args:
        base_xml: Unmodified submarine XML text from `BASE_SUB_PATH`.
        skip: Optional collection of fix names from `ALL_FIXES` to skip.

    Returns:
        Patched submarine XML text.

    Raises:
        ValueError: If `skip` contains an unknown fix name.
        XmlEditError: If any fix or header attribute update fails.
    """
    skip_set = set(skip)
    known_names = {name for name, _ in ALL_FIXES}
    unknown_skip = skip_set - known_names
    if unknown_skip:
        raise ValueError(f"Unknown fix name(s) in skip: {sorted(unknown_skip)}")

    text = base_xml
    for name, fix_fn in ALL_FIXES:
        if name in skip_set:
            continue
        try:
            text = fix_fn(text)
        except Exception as err:
            raise XmlEditError(f"{name}: {err}") from err
    new_checkval = derive_checkval(text)
    return set_attr_in_tag(text, "Submarine", "checkval", new_checkval)


def main(argv: list[str] | None = None) -> int:
    """Build, check, and write the updated `.sub` file.

    Args:
        argv: Optional CLI argument list (expects no arguments).

    Returns:
        0 on success, 1 on any expected build/subfile error or check failure.
    """
    args = sys.argv[1:] if argv is None else argv
    if args:
        print("FAIL usage: python -I tools/build.py", file=sys.stderr)
        return 1

    try:
        base_xml = subfile.read_sub(BASE_SUB_PATH)
        built_xml = build_xml(base_xml)
    except (XmlEditError, subfile.SubfileError) as err:
        print(f"FAIL build: {err}", file=sys.stderr)
        return 1

    failures, stats = check.check_xml(built_xml)
    for reason in failures:
        print(f"FAIL {reason}", file=sys.stderr)
    if failures:
        return 1

    try:
        subfile.write_sub(OUTPUT_SUB_PATH, built_xml)
        subfile.round_trip_check(OUTPUT_SUB_PATH)
    except subfile.SubfileError as err:
        print(f"FAIL build: {err}", file=sys.stderr)
        return 1

    digest = hashlib.sha256(OUTPUT_SUB_PATH.read_bytes()).hexdigest()
    try:
        display_path = OUTPUT_SUB_PATH.relative_to(REPO_ROOT)
    except ValueError:
        display_path = OUTPUT_SUB_PATH
    print(
        f"OK built {display_path} "
        f"sha256={digest} items={stats['items']} wires={stats['wires']} "
        f"unknown_skipped={stats['unknown_prefab_items']} "
        f"mod_items={stats['mod_items']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
