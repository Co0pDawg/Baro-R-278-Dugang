"""Build pipeline: determinism, what must stay unchanged, IDs, checks and packaging."""

from __future__ import annotations

import contextlib
import hashlib
import io
from pathlib import Path
import re
from unittest import mock
import xml.etree.ElementTree as ET

import pytest

from tools import build, check, subfile
from tools.fixes import ALL_FIXES
from tools.xmltext import XmlEditError

REPO_ROOT = build.REPO_ROOT
BASE_SHA256 = "97d184f10ca27a88fb7df85f8a7a688c9541db4c85385abd4b5b8e22346b5e00"
FILELIST_XML = REPO_ROOT / "Gladius" / "filelist.xml"
_LINKED_SUB_RE = re.compile(
    r"^  <LinkedSubmarine\b.*?^  </LinkedSubmarine>", re.M | re.S
)


def _top_level_ids(xml_text: str) -> dict[str, tuple[str, str, str]]:
    """Map each top-level entity ID to `(tag, identifier, rect)`."""
    root = ET.fromstring(xml_text.lstrip("﻿"))
    return {
        elem.get("ID") or "": (
            elem.tag,
            elem.get("identifier") or "",
            elem.get("rect") or "",
        )
        for elem in root
        if elem.get("ID") is not None
    }


def test_base_sub_is_unchanged() -> None:
    """`base/Gladius 1.0.2.sub` keeps its recorded sha256."""
    digest = hashlib.sha256(build.BASE_SUB_PATH.read_bytes()).hexdigest()
    assert digest == BASE_SHA256


@pytest.mark.usefixtures("game_dir")
def test_committed_sub_matches_build(base_xml: str, built_xml: str) -> None:
    """The committed `.sub` equals a fresh build, as XML text and as gzip bytes."""
    rebuilt = build.build_xml(base_xml)
    assert rebuilt == built_xml
    assert build.build_xml(base_xml) == rebuilt
    assert build.OUTPUT_SUB_PATH.read_bytes() == subfile.encode_sub_bytes(rebuilt)


def test_root_header_keeps_gameversion_and_derives_checkval(
    base_xml: str, built_xml: str
) -> None:
    """Only `checkval` and `requiredcontentpackages` change on the root; checkval is derived."""
    base_root = ET.fromstring(base_xml)
    built_root = ET.fromstring(built_xml)
    changed = {
        key
        for key in set(base_root.attrib) | set(built_root.attrib)
        if base_root.get(key) != built_root.get(key)
    }
    assert changed == {"checkval", "requiredcontentpackages"}
    assert built_root.get("gameversion") == "1.0.21.0"
    checkval = built_root.get("checkval") or ""
    assert checkval == build.derive_checkval(built_xml)
    assert 0 <= int(checkval) <= (1 << 31) - 1
    assert checkval != base_root.get("checkval")


def test_line_endings_and_bom_state_kept(base_xml: str, built_xml: str) -> None:
    """The built XML keeps CRLF line endings everywhere and the base's BOM state."""
    assert built_xml.startswith("﻿") == base_xml.startswith("﻿")
    assert "\n" not in built_xml.replace("\r\n", "")
    assert built_xml.count("\r\n") == base_xml.count("\r\n") + 201


def test_embedded_drone_is_byte_identical(base_xml: str, built_xml: str) -> None:
    """The `<LinkedSubmarine>` drone (153 items) is the same text in base and build."""
    base_match = _LINKED_SUB_RE.search(base_xml)
    built_match = _LINKED_SUB_RE.search(built_xml)
    assert base_match is not None
    assert built_match is not None
    assert built_match.group(0) == base_match.group(0)
    drone = ET.fromstring(base_match.group(0))
    assert sum(1 for elem in drone if elem.tag == "Item") == 153
    # Everything after the drone is unchanged too.
    assert built_xml[built_match.end() :] == base_xml[base_match.end() :]


def test_existing_ids_kept_and_new_ids_allocated(base_xml: str, built_xml: str) -> None:
    """Every base entity keeps its ID; the valve and two circuit boxes get 1424-1426."""
    base_ids = _top_level_ids(base_xml)
    built_ids = _top_level_ids(built_xml)
    assert len(base_ids) == 1422
    for entity_id, (tag, identifier, rect) in base_ids.items():
        assert built_ids[entity_id] == (tag, identifier, rect)
    new = {k: v for k, v in built_ids.items() if k not in base_ids}
    assert new == {
        "1424": ("Item", "valve", "-415,-160,64,32"),
        "1425": ("Item", "circuitbox", "-216,44,32,32"),
        "1426": ("Item", "circuitbox", "-216,88,32,32"),
    }
    assert all(int(k) < 65000 for k in new)


@pytest.mark.usefixtures("game_dir")
def test_each_fix_rejects_a_second_run(base_xml: str) -> None:
    """Every fix raises `XmlEditError` when run again on its own output."""
    text = base_xml
    for name, fix_fn in ALL_FIXES:
        applied = fix_fn(text)
        assert applied != text, name
        with pytest.raises(XmlEditError, match=r"expected '.*', found|already applied"):
            fix_fn(applied)
        text = applied


def test_build_xml_rejects_unknown_skip(base_xml: str) -> None:
    """`build_xml` refuses a skip list naming a fix that does not exist."""
    with pytest.raises(ValueError, match="no_such_fix"):
        build.build_xml(base_xml, skip=("no_such_fix",))


def test_build_main_failure_leaves_output_unchanged(tmp_path: Path) -> None:
    """`build.main` returns 1 and leaves the output untouched when a fix raises."""

    def _boom(_text: str) -> str:
        raise RuntimeError("injected boom")

    out = tmp_path / "out.sub"
    out.write_bytes(b"sentinel")
    stderr = io.StringIO()
    with (
        mock.patch.object(build, "OUTPUT_SUB_PATH", out),
        mock.patch.object(build, "ALL_FIXES", (("broken_step", _boom),)),
        contextlib.redirect_stderr(stderr),
    ):
        assert build.main([]) == 1
    assert "broken_step: injected boom" in stderr.getvalue()
    assert out.read_bytes() == b"sentinel"


def test_build_main_writes_checked_sub(
    tmp_path: Path, prefabs: dict[str, dict[str, object]]
) -> None:
    """`build.main` writes the committed sub's bytes to its output and prints OK."""
    out = tmp_path / "Gladius.sub"
    stdout = io.StringIO()
    with (
        mock.patch.object(build, "OUTPUT_SUB_PATH", out),
        mock.patch.object(check, "load_prefabs", return_value=prefabs),
        contextlib.redirect_stdout(stdout),
    ):
        assert build.main([]) == 0
    assert (
        out.read_bytes()
        == build.REPO_ROOT.joinpath("Gladius", "Gladius.sub").read_bytes()
    )
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    assert stdout.getvalue() == (
        f"OK built {out} sha256={digest} items=667 wires=295 "
        "unknown_skipped=0 mod_items=1\n"
    )


def test_build_main_rejects_arguments() -> None:
    """`build.main` takes no arguments."""
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        assert build.main(["extra"]) == 1
    assert stderr.getvalue() == "FAIL usage: python -I tools/build.py\n"


def test_check_passes_on_built_sub(
    built_xml: str, prefabs: dict[str, dict[str, object]]
) -> None:
    """`check_xml` passes on the build, the embedded drone included."""
    failures, stats = check.check_xml(built_xml, prefabs=prefabs)
    assert failures == []
    assert stats["items"] == 667
    assert stats["mod_items"] == 1
    assert stats["unknown_prefab_items"] == 0
    assert stats["linked_subs"] == 1
    assert stats["linked_entities"] == 179
    assert stats["linked_items"] == 153
    assert stats["linked_unknown_prefab_items"] == 0
    assert stats["linked_mod_items"] == 0


def test_filelist_metadata() -> None:
    """`filelist.xml` names the sub, game version 1.15.38.1 and mod version 1.1.0."""
    raw = FILELIST_XML.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    root = ET.fromstring(raw.decode("utf-8-sig"))
    assert root.attrib == {
        "name": "Gladius",
        "modversion": "1.1.0",
        "corepackage": "False",
        "gameversion": "1.15.38.1",
    }
    sub = root.find("Submarine")
    assert sub is not None
    assert sub.get("file") == "%ModDir%/Gladius.sub"
