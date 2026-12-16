"""`subfile`: each `SubfileError` branch of reading and writing a `.sub`."""

from __future__ import annotations

import gzip
from pathlib import Path
from unittest import mock

import pytest

from tools import subfile


def test_read_sub_bytes_rejects_non_gzip() -> None:
    """Bytes that are not gzip fail to gunzip."""
    with pytest.raises(subfile.SubfileError, match="Failed to gunzip .sub data"):
        subfile.read_sub_bytes(b"<Submarine />")


def test_read_sub_bytes_rejects_non_utf8() -> None:
    """Gzip bytes that are not UTF-8 fail to decode."""
    with pytest.raises(subfile.SubfileError, match="Failed to decode .sub XML"):
        subfile.read_sub_bytes(gzip.compress(b"\xff\xfe<"))


def test_read_sub_rejects_missing_file(tmp_path: Path) -> None:
    """A missing `.sub` fails to read."""
    path = tmp_path / "missing.sub"
    with pytest.raises(subfile.SubfileError, match="Failed to read .*missing.sub"):
        subfile.read_sub(path)


def test_read_sub_or_xml_rejects_missing_file(tmp_path: Path) -> None:
    """A missing `.sub` or `.xml` fails to read."""
    path = tmp_path / "missing.xml"
    with pytest.raises(subfile.SubfileError, match="Failed to read .*missing.xml"):
        subfile.read_sub_or_xml(path)


def test_read_sub_or_xml_rejects_non_utf8_xml(tmp_path: Path) -> None:
    """A plain file that is not UTF-8 fails to decode."""
    path = tmp_path / "bad.xml"
    path.write_bytes(b"\xff\xfe<")
    with pytest.raises(subfile.SubfileError, match="Failed to decode .*bad.xml"):
        subfile.read_sub_or_xml(path)


def test_write_sub_failure_removes_temp_file(tmp_path: Path) -> None:
    """A failed replace raises `SubfileError` and leaves no temp file or target."""
    target = tmp_path / "out.sub"
    with mock.patch.object(subfile.os, "replace", side_effect=OSError("disk full")):
        with pytest.raises(
            subfile.SubfileError, match="Failed to write .*out.sub: disk full"
        ):
            subfile.write_sub(target, "<Submarine />")
    assert list(tmp_path.iterdir()) == []
