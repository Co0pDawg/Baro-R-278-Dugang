"""Read, write, and verify gzip-compressed Barotrauma `.sub` XML files."""

from __future__ import annotations

import gzip
import io
import os
from pathlib import Path
import tempfile

GZIP_MAGIC = b"\x1f\x8b"


class SubfileError(Exception):
    """Raised when reading, writing, or verifying a `.sub` file fails."""


def read_sub_bytes(data: bytes) -> str:
    """Decompress raw `.sub` gzip bytes and decode as UTF-8, preserving any BOM.

    Args:
        data: Raw gzip-compressed bytes from a `.sub` file.

    Returns:
        Decoded XML text, including any leading UTF-8 BOM (`\\ufeff`).

    Raises:
        SubfileError: If decompression or UTF-8 decoding fails.
    """
    try:
        raw_xml = gzip.decompress(data)
    except (OSError, EOFError, ValueError) as err:
        raise SubfileError(f"Failed to gunzip .sub data: {err}") from err
    try:
        return raw_xml.decode("utf-8")
    except UnicodeDecodeError as err:
        raise SubfileError(f"Failed to decode .sub XML as UTF-8: {err}") from err


def encode_sub_bytes(text: str) -> bytes:
    """Encode XML text as deterministic gzip bytes with mtime 0.

    Args:
        text: XML text to compress (UTF-8, preserving any BOM and line endings).

    Returns:
        Deterministic gzip-compressed bytes.
    """
    buf = io.BytesIO()
    raw_xml = text.encode("utf-8")
    with gzip.GzipFile(
        filename="", mode="wb", fileobj=buf, compresslevel=9, mtime=0
    ) as gz:
        gz.write(raw_xml)
    return buf.getvalue()


def read_sub(path: Path | str) -> str:
    """Read and decompress a gzip `.sub` file as UTF-8, preserving any BOM.

    Args:
        path: Path to the `.sub` file.

    Returns:
        Decoded XML text.

    Raises:
        SubfileError: If the file cannot be read, gunzipped, or decoded.
    """
    sub_path = Path(path)
    try:
        data = sub_path.read_bytes()
    except OSError as err:
        raise SubfileError(f"Failed to read {sub_path}: {err}") from err
    return read_sub_bytes(data)


def read_sub_or_xml(path: Path | str) -> str:
    """Read either a gzip `.sub` file or a plain UTF-8 `.xml` file.

    Args:
        path: Path to a `.sub` or `.xml` file.

    Returns:
        Decoded XML text, preserving any BOM.

    Raises:
        SubfileError: If reading, gunzipping, or UTF-8 decoding fails.
    """
    file_path = Path(path)
    try:
        data = file_path.read_bytes()
    except OSError as err:
        raise SubfileError(f"Failed to read {file_path}: {err}") from err
    if data.startswith(GZIP_MAGIC):
        return read_sub_bytes(data)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as err:
        raise SubfileError(f"Failed to decode {file_path} as UTF-8: {err}") from err


def write_sub(path: Path | str, text: str) -> None:
    """Write XML text to a `.sub` file atomically with deterministic gzip mtime 0.

    Args:
        path: Destination path for the `.sub` file.
        text: XML text to compress and write.

    Raises:
        SubfileError: If writing or atomic replacement fails.
    """
    target = Path(path)
    payload = encode_sub_bytes(text)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(payload)
        os.replace(tmp_path, target)
    except OSError as err:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise SubfileError(f"Failed to write {target}: {err}") from err


def round_trip_check(path: Path | str) -> bool:
    """Verify that reading and re-writing a `.sub` file preserves XML text identically.

    Args:
        path: Path to an existing `.sub` file.

    Returns:
        True if the round-tripped XML text matches byte-for-byte.

    Raises:
        SubfileError: If reading, writing, or comparing fails.
    """
    original = read_sub(path)
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_sub = Path(tmp_dir) / "roundtrip.sub"
        write_sub(tmp_sub, original)
        reloaded = read_sub(tmp_sub)
    if reloaded != original:
        raise SubfileError(f"Round-trip mismatch for {path}")
    return True
