"""Build pipeline: determinism, what must stay unchanged, IDs, checks and packaging."""

from __future__ import annotations

import contextlib
import hashlib
import io
from pathlib import Path
from unittest import mock
import xml.etree.ElementTree as ET

import pytest

from tools import build, check, subfile
from tools.fixes import ALL_FIXES
from tools.xmltext import XmlEditError

REPO_ROOT = build.REPO_ROOT
BASE_SHA256 = "27469cf311713ba266ba1e8db84f4c5220f9c497ef82caa4e3a1086e8d26d662"
FILELIST_XML = REPO_ROOT / "R-278 #Dugang" / "filelist.xml"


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
    """`base/R-278 #Dugang 1.0.0.sub` keeps its recorded sha256."""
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
    """Only `checkval` and `description` change on the root; checkval is derived."""
    base_root = ET.fromstring(base_xml)
    built_root = ET.fromstring(built_xml)
    changed = {
        key
        for key in set(base_root.attrib) | set(built_root.attrib)
        if base_root.get(key) != built_root.get(key)
    }
    assert changed == {"checkval", "description"}
    assert built_root.get("gameversion") == "1.0.8.0"
    checkval = built_root.get("checkval") or ""
    assert checkval == build.derive_checkval(built_xml)
    assert 0 <= int(checkval) <= (1 << 31) - 1
    assert checkval != base_root.get("checkval")


def test_description_names_the_sub_and_credits_the_dugong(
    base_xml: str, built_xml: str
) -> None:
    """F11: one 'Dugong' becomes 'Dugang'; the credit to the vanilla Dugong stays."""
    before = ET.fromstring(base_xml).get("description") or ""
    after = ET.fromstring(built_xml).get("description") or ""
    assert before.count("Dugong") == 2
    assert after == before.replace("the R-278 Dugong", "the R-278 Dugang")
    assert after.count("Dugong") == 1
    assert "version of the Dugong submarine" in after


def test_line_endings_and_bom_state_kept(base_xml: str, built_xml: str) -> None:
    """The built XML keeps CRLF line endings everywhere and the base's BOM state."""
    assert built_xml.startswith("\ufeff") == base_xml.startswith("\ufeff")
    assert "\n" not in built_xml.replace("\r\n", "")
    assert built_xml.count("\r\n") == base_xml.count("\r\n") + 3602


def test_existing_ids_kept_and_new_ids_allocated(
    base_xml: str, unboxed_xml: str, built_xml: str
) -> None:
    """Every kept base entity keeps its ID; the logic fixes' new parts and wires
    get 2946 upward, and the circuit boxes the IDs after those, while packing
    the boxes removes only wires."""
    base_ids = _top_level_ids(base_xml)
    built_ids = _top_level_ids(unboxed_xml)
    assert len(base_ids) == 2945
    removed = {k for k in base_ids if k not in built_ids}
    assert {
        base_ids[k][1:] for k in removed if not base_ids[k][1].endswith("wire")
    } == {
        ("equalscomponent", "-568,136,15,13"),
        ("equalscomponent", "1152,-440,16,16"),
        ("greatercomponent", "-896,-409,15,13"),
        ("memorycomponent", "-912,152,16,16"),
        ("signalcheckcomponent", "-896,-424,15,13"),
    }
    for entity_id, (tag, identifier, rect) in base_ids.items():
        if entity_id not in removed:
            assert built_ids[entity_id] == (tag, identifier, rect)
    new = sorted(int(k) for k in built_ids if k not in base_ids)
    assert new == list(range(2946, 2946 + len(new)))
    boxed_ids = _top_level_ids(built_xml)
    unboxed_only = {k for k in built_ids if k not in boxed_ids}
    assert unboxed_only
    assert all(built_ids[k][1].endswith("wire") for k in unboxed_only)
    for entity_id in built_ids.keys() - unboxed_only:
        assert boxed_ids[entity_id] == built_ids[entity_id]
    boxes = sorted(int(k) for k in boxed_ids if k not in built_ids)
    assert boxes == list(range(new[-1] + 1, new[-1] + 20))
    assert {boxed_ids[str(k)][1] for k in boxes} == {"circuitbox"}
    assert boxes[-1] < 65531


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
    out = tmp_path / "R-278 #Dugang.sub"
    stdout = io.StringIO()
    with (
        mock.patch.object(build, "OUTPUT_SUB_PATH", out),
        mock.patch.object(check, "load_prefabs", return_value=prefabs),
        contextlib.redirect_stdout(stdout),
    ):
        assert build.main([]) == 0
    assert out.read_bytes() == build.OUTPUT_SUB_PATH.read_bytes()
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    assert stdout.getvalue() == (
        f"OK built {out} sha256={digest} items=1851 wires=800 "
        "unknown_skipped=0 mod_items=0\n"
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
    """`check_xml` passes on the build."""
    failures, stats = check.check_xml(built_xml, prefabs=prefabs)
    assert failures == []
    assert stats["items"] == 1851
    assert stats["wires"] == 800
    assert stats["mod_items"] == 0
    assert stats["unknown_prefab_items"] == 0
    assert stats["linked_subs"] == 0


def test_filelist_metadata() -> None:
    """`filelist.xml` names the sub, game version 1.15.38.1 and mod version 1.1.0."""
    raw = FILELIST_XML.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    root = ET.fromstring(raw.decode("utf-8-sig"))
    assert root.attrib == {
        "name": "R-278 #Dugang",
        "modversion": "1.1.0",
        "corepackage": "False",
        "gameversion": "1.15.38.1",
    }
    sub = root.find("Submarine")
    assert sub is not None
    assert sub.get("file") == "%ModDir%/R-278 #Dugang.sub"
