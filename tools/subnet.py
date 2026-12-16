"""Netlist and prefab metadata helpers for decompressed Barotrauma sub XML."""

from __future__ import annotations

import collections
import json
import os
from pathlib import Path
import xml.etree.ElementTree as ET


def load(path: Path | str) -> ET.Element:
    """Parse a decompressed UTF-8 submarine XML file into an `ElementTree` root.

    Args:
        path: Path to the decompressed XML file.

    Returns:
        Root `<Submarine>` element.
    """
    xml_text = Path(path).read_bytes().decode("utf-8-sig")
    return ET.fromstring(xml_text)


def _determine_prefab_identifier(elem: ET.Element) -> str | None:
    """Resolve an `<Item>` prefab identifier, matching `ItemPrefab.DetermineIdentifier`.

    Legacy items with no explicit `identifier` attribute receive
    `legacyitem_<name without spaces>` (`ItemPrefab.cs:1172-1190`).

    Args:
        elem: Candidate `<Item>` XML element.

    Returns:
        Identifier string, or `None` if the element is not an identifiable item prefab.
    """
    idf = elem.get("identifier")
    if idf:
        return idf
    name = elem.get("name") or ""
    if not name:
        return None
    category_tokens = {
        tok.strip().lower()
        for tok in (elem.get("category") or "").split(",")
        if tok.strip()
    }
    if "legacy" in category_tokens:
        return f"legacyitem_{name.replace(' ', '')}"
    return None


def prefabs(cache: Path | str | None = None) -> dict[str, dict[str, object]]:
    """Load item prefab metadata from a JSON cache or scan `BAROTRAUMA_DIR`.

    Args:
        cache: Optional path to a JSON prefab cache file.

    Returns:
        Mapping from lowercase item identifier to prefab metadata dictionary.

    Raises:
        RuntimeError: If no cache exists and `BAROTRAUMA_DIR` is unset or invalid,
            if any game XML file fails to parse, or if zero prefabs are discovered.
    """
    cache_path = Path(cache) if cache else None
    if cache_path is not None and cache_path.exists():
        with cache_path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        return dict(data)

    raw_game = os.environ.get("BAROTRAUMA_DIR", "").strip()
    if not raw_game:
        raise RuntimeError(
            "BAROTRAUMA_DIR is not set and no prefab cache was found; "
            "set BAROTRAUMA_DIR or PREFABS_CACHE"
        )
    game_path = Path(raw_game)
    if not game_path.is_dir():
        raise RuntimeError(
            f"BAROTRAUMA_DIR directory does not exist ({game_path}); "
            "set BAROTRAUMA_DIR or PREFABS_CACHE"
        )

    prefab_map: dict[str, dict[str, object]] = {}
    parse_errors: list[str] = []

    for sub_dir in ("Content", "DLC"):
        base = game_path / sub_dir
        if not base.is_dir():
            continue
        for xml_path in sorted(base.rglob("*.xml")):
            try:
                root = ET.parse(xml_path).getroot()
            except (ET.ParseError, OSError) as err:
                rel = xml_path.relative_to(game_path).as_posix()
                parse_errors.append(f"{rel}: {err}")
                continue
            if root.tag.lower() not in ("items", "item"):
                continue

            rel_file = xml_path.relative_to(game_path).as_posix()

            def visit(elem: ET.Element) -> None:
                idf = _determine_prefab_identifier(elem)
                if idf and (
                    elem.find("Sprite") is not None
                    or elem.find("sprite") is not None
                    or elem.get("variantof")
                ):
                    pins: dict[str, list[object]] = {}
                    for cp in elem.iter():
                        if cp.tag.lower() == "connectionpanel":
                            for pin in cp:
                                if pin.tag.lower() in ("input", "output"):
                                    pin_name = pin.get("name")
                                    if pin_name:
                                        pins[pin_name] = [
                                            pin.tag.lower(),
                                            int(pin.get("maxwires", "5")),
                                        ]
                    prefab_map[idf.lower()] = {
                        "file": rel_file,
                        "tags": elem.get("tags") or elem.get("Tags") or "",
                        "pins": pins,
                        "variantof": elem.get("variantof"),
                        "tag": elem.tag,
                        "comps": [c.tag for c in elem],
                    }
                    return
                for child in elem:
                    visit(child)

            if root.tag.lower() == "item":
                visit(root)
            else:
                for child in root:
                    visit(child)

    if parse_errors:
        sample = "; ".join(parse_errors[:5])
        more = f" (+{len(parse_errors) - 5} more)" if len(parse_errors) > 5 else ""
        raise RuntimeError(
            f"Failed to parse {len(parse_errors)} Barotrauma XML file(s): {sample}{more}"
        )

    if not prefab_map:
        raise RuntimeError(
            f"No item prefabs found under {game_path}; "
            "check BAROTRAUMA_DIR or set PREFABS_CACHE"
        )

    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        with cache_path.open("w", encoding="utf-8") as handle:
            json.dump(prefab_map, handle)
    return prefab_map


def _game_dir() -> Path:
    """Return `BAROTRAUMA_DIR` as a directory path.

    Raises:
        RuntimeError: If `BAROTRAUMA_DIR` is unset or not a directory.
    """
    raw_game = os.environ.get("BAROTRAUMA_DIR", "").strip()
    if not raw_game or not Path(raw_game).is_dir():
        raise RuntimeError(
            f"BAROTRAUMA_DIR is not set to the game folder ({raw_game!r})"
        )
    return Path(raw_game)


def _flag(elem: ET.Element, name: str) -> bool:
    """Return a prefab's boolean attribute `name`, matched case-insensitively."""
    for key, value in elem.attrib.items():
        if key.lower() == name:
            return value.strip().lower() == "true"
    return False


def structure_prefabs() -> dict[str, dict[str, bool]]:
    """Load the `body` and `platform` flags of every vanilla and DLC structure prefab.

    Reads the `<Structure file>` entries of `Content/ContentPackages/*.xml` and
    `DLC/*/filelist.xml` (`%ModDir%` is the package's folder). Both flags default
    to false (`StructurePrefab.cs:48-49, 65`).

    Returns:
        Mapping from lowercase structure identifier to `{"body", "platform"}`.

    Raises:
        RuntimeError: If `BAROTRAUMA_DIR` is invalid, a listed file fails to
            parse, or no structure prefab is found.
    """
    game_path = _game_dir()
    package_files = sorted((game_path / "Content" / "ContentPackages").glob("*.xml"))
    package_files += sorted((game_path / "DLC").glob("*/filelist.xml"))
    result: dict[str, dict[str, bool]] = {}
    for package_file in package_files:
        try:
            package_root = ET.parse(package_file).getroot()
        except (ET.ParseError, OSError) as err:
            raise RuntimeError(f"Failed to parse {package_file}: {err}") from err
        mod_dir = package_file.parent.as_posix()
        for entry in package_root:
            if entry.tag.lower() != "structure":
                continue
            rel = (entry.get("file") or "").replace("%ModDir%", mod_dir)
            path = Path(rel) if Path(rel).is_absolute() else game_path / rel
            try:
                root = ET.parse(path).getroot()
            except (ET.ParseError, OSError) as err:
                raise RuntimeError(f"Failed to parse {path}: {err}") from err
            elems = [
                child
                for top in root
                for child in (list(top) if top.tag.lower() == "override" else [top])
            ]
            for elem in elems:
                identifier = elem.get("identifier")
                if not identifier:
                    continue
                result[identifier.lower()] = {
                    "body": _flag(elem, "body"),
                    "platform": _flag(elem, "platform"),
                }
    if not result:
        raise RuntimeError(f"No structure prefabs found under {game_path}")
    return result


class Sub:
    """Lightweight read-only netlist view of a decompressed Barotrauma XML submarine."""

    def __init__(self, path: Path | str) -> None:
        self.root = load(path)
        self.byid: dict[str | None, ET.Element] = {}
        self.dups: list[str | None] = []
        for elem in self.root:
            eid = elem.get("ID")
            if eid in self.byid:
                self.dups.append(eid)
            self.byid[eid] = elem
        self.items = [elem for elem in self.root if elem.tag == "Item"]
        self.wires = {
            elem.get("ID"): elem for elem in self.items if elem.find("Wire") is not None
        }
        self.wend: dict[str | None, list[tuple[ET.Element, str | None, str]]] = (
            collections.defaultdict(list)
        )
        for elem in self.items:
            cp = elem.find("ConnectionPanel")
            if cp is None:
                continue
            for pin in cp:
                if pin.tag in ("input", "output"):
                    for lnk in pin.findall("link"):
                        self.wend[lnk.get("w")].append((elem, pin.get("name"), pin.tag))

    def name(self, elem: ET.Element) -> str:
        """Return `#ID identifier` display label for an element."""
        return f"#{elem.get('ID')} {elem.get('identifier')}"

    def peers(
        self,
        elem: ET.Element,
        pin: str | None,
    ) -> list[tuple[ET.Element | None, str | None, str | None, str | None]]:
        """Return wired peer endpoints for `pin` on `elem`."""
        out: list[tuple[ET.Element | None, str | None, str | None, str | None]] = []
        cp = elem.find("ConnectionPanel")
        if cp is None:
            return out
        for p in cp:
            if p.get("name") == pin and p.tag in ("input", "output"):
                for lnk in p.findall("link"):
                    wid = lnk.get("w")
                    for other, opin, okind in self.wend[wid]:
                        if other is elem and opin == pin:
                            continue
                        out.append((other, opin, okind, wid))
                    if len(self.wend[wid]) < 2:
                        out.append((None, "DANGLING", None, wid))
        return out


if __name__ == "__main__":
    cache_env = os.environ.get("PREFABS_CACHE")
    target_cache = cache_env or str(Path(__file__).resolve().parent / "prefabs.json")
    loaded = prefabs(target_cache)
    print(len(loaded), "prefabs")
