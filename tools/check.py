"""Integrity, pin-limit, and power-link checker for Barotrauma `.sub`/`.xml` files.

The checks run on the main sub and again, as a sub of its own, on each embedded
`<LinkedSubmarine>` (its entity IDs are a separate ID space).
"""

from __future__ import annotations

import collections
import json
import os
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import circuitbox, subfile, subnet

MAX_VALID_ID = 65530
CIRCUITBOX_COMP_CAPACITY = 64
CIRCUITBOX_WIRE_SLOTS = 10
CIRCUITBOX_WIRE_STACK = 32
# Legacy items without an explicit `identifier` attribute receive
# `legacyitem_<name without spaces>` in Barotrauma (`ItemPrefab.DetermineIdentifier`
# and `ItemPrefab.GenerateLegacyIdentifier`, `ItemPrefab.cs:1172-1190`).
LEGACY_ITEM_PREFIX = "legacyitem_"
# Wired items whose prefab identifier is intentionally allowed to be absent from the
# loaded prefab map. Empty today because legacy items resolve via `ItemPrefab.cs:1172-1190`.
ALLOWED_UNKNOWN_WIRED_IDENTIFIERS: frozenset[str] = frozenset()
# Items from Workshop mods (absent from the game's own prefabs), keyed by lowercase
# identifier, with the content package that provides them and their pins in the
# prefab-map form `{pin_name: [kind, maxwires]}`. Such an item passes only when its
# sub's `requiredcontentpackages` names that package; the game splits that
# attribute on ',' and trims each name (`SubmarineInfo.cs:592`,
# `XMLExtensions.cs:316-333`) and matches names case-insensitively
# (`ContentPackage.cs:546-547`, `Identifier.cs:87-88`). Its pins get the same
# name, kind and wire-limit checks as a game item's.
MOD_ITEM_PACKAGES: dict[str, tuple[str, dict[str, list[object]]]] = {
    # Workshop item 3854510115, `items.xml`: `<input name="power_in">` with no
    # `maxwires`, so the default of 5 applies (as `subnet.prefabs` reads it).
    "exodivingsuitlocker": (
        "Exosuit Platform - H&H Updated",
        {"power_in": ["input", 5]},
    ),
}


def load_prefabs(
    prefabs_path: Path | str | None = None,
) -> dict[str, dict[str, object]]:
    """Load Barotrauma item prefab metadata from cache or game install.

    Args:
        prefabs_path: Optional explicit path to a prefabs JSON cache.

    Returns:
        Mapping from lowercase item identifier to prefab info dictionary.
    """
    cache_env = os.environ.get("PREFABS_CACHE")
    chosen = (
        Path(prefabs_path)
        if prefabs_path is not None
        else (Path(cache_env) if cache_env else None)
    )
    if chosen is not None and chosen.exists():
        with chosen.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        return dict(data)
    return dict(subnet.prefabs(cache=None))


def _has_jb_or_dock_tag(elem: ET.Element) -> bool:
    """Return True if an `<Item>` is tagged `junctionbox` or `dock`."""
    raw = (elem.get("Tags") or elem.get("tags") or "").lower()
    tags = {t.strip() for t in raw.split(",") if t.strip()}
    return "junctionbox" in tags or "dock" in tags


def _linked_ids(elem: ET.Element) -> list[str]:
    """Return non-empty entity IDs listed in an element's `linked` attribute."""
    return [ref for ref in (elem.get("linked") or "").split(",") if ref]


def _is_pump_item(elem: ET.Element) -> bool:
    """Return True if an `<Item>` is an actual pump (not a pipe weak point)."""
    if elem.tag != "Item":
        return False
    idf = (elem.get("identifier") or "").lower()
    if idf.startswith("pipeweakpoint"):
        return False
    return elem.find("Pump") is not None or idf in ("pump", "smallpump")


def _resolve_prefab_key(
    identifier: str,
    prefabs: dict[str, dict[str, object]],
) -> str | None:
    """Resolve `identifier` to a key in `prefabs`, handling legacy item prefixes.

    Barotrauma generates `legacyitem_<name without spaces>` for legacy prefabs
    (`ItemPrefab.cs:1172-1190`) and falls back to alias/base lookup in
    `ItemPrefab.Find` (`ItemPrefab.cs:1745-1756`). If a prefab cache omitted
    legacy entries, fall back to the stripped base identifier when present.
    """
    key = identifier.lower()
    if key in prefabs:
        return key
    if key.startswith(LEGACY_ITEM_PREFIX):
        stripped = key[len(LEGACY_ITEM_PREFIX) :]
        if stripped and stripped in prefabs:
            return stripped
    return None


def _resolve_prefab_pins(
    identifier: str,
    prefabs: dict[str, dict[str, object]],
) -> dict[str, list[object]] | None:
    """Resolve prefab pin definitions, following `variantof` chains."""
    key = _resolve_prefab_key(identifier, prefabs)
    if key is None:
        return None
    seen: set[str] = set()
    cur = key
    while cur in prefabs and cur not in seen:
        seen.add(cur)
        entry = prefabs[cur]
        pins = entry.get("pins")
        if isinstance(pins, dict) and pins:
            return pins
        parent = entry.get("variantof")
        if not isinstance(parent, str) or not parent:
            break
        cur = parent.lower()
    entry = prefabs.get(key, {})
    pins = entry.get("pins")
    return pins if isinstance(pins, dict) else {}


def _resolve_prefab_tags(
    identifier: str,
    prefabs: dict[str, dict[str, object]],
) -> set[str] | None:
    """Resolve prefab tag set (lowercase, stripped) following `variantof` chains."""
    key = _resolve_prefab_key(identifier, prefabs)
    if key is None:
        return None
    tags: set[str] = set()
    seen: set[str] = set()
    cur = key
    while cur in prefabs and cur not in seen:
        seen.add(cur)
        entry = prefabs[cur]
        raw_tags = entry.get("tags")
        if isinstance(raw_tags, str):
            for tok in raw_tags.split(","):
                tok = tok.strip().lower()
                if tok:
                    tags.add(tok)
        parent = entry.get("variantof")
        if not isinstance(parent, str) or not parent:
            break
        cur = parent.lower()
    return tags


def _item_panel_pins(elem: ET.Element) -> dict[str, str]:
    """Return `{pin_name: pin_tag}` for all `<input>`/`<output>` pins on an item."""
    cp = elem.find("ConnectionPanel")
    if cp is None:
        return {}
    return {
        (pin.get("name") or ""): pin.tag
        for pin in cp
        if pin.tag in ("input", "output") and pin.get("name")
    }


def _find_link(elem: ET.Element, pin_name: str, wire_id: int) -> ET.Element | None:
    """Return the `<link w="wire_id">` on an item's named pin, if any."""
    cp = elem.find("ConnectionPanel")
    if cp is None:
        return None
    for pin in cp:
        if pin.tag in ("input", "output") and pin.get("name") == pin_name:
            for link in pin.findall("link"):
                if link.get("w") == str(wire_id):
                    return link
    return None


def _check_circuit_boxes(
    root: ET.Element,
    by_id: dict[str, ET.Element],
    wires: dict[str, ET.Element],
    wire_ends: dict[str, list[tuple[ET.Element, str, str]]],
    prefab_map: dict[str, dict[str, object]],
    failures: list[str],
) -> int:
    """Validate all `<Item identifier="circuitbox">` elements in `root`."""
    boxes = circuitbox.parse_circuit_boxes(root)
    for box in boxes:
        box_label = f"circuitbox #{box.box_id} ({box.name})"
        box_elem = by_id.get(str(box.box_id))
        if box_elem is None:
            continue
        cb_elem = box_elem.find("CircuitBox")
        if cb_elem is None:
            failures.append(f"{box_label}: missing <CircuitBox> element")
            continue

        # A detached box cannot be opened (`CircuitBox.cs:702-703`); a locked one
        # can only be viewed.
        holdable = box_elem.find("Holdable")
        if holdable is None or holdable.get("Attached") != "True":
            failures.append(f"{box_label}: not attached to a wall (cannot be opened)")
        panel_elem = box_elem.find("ConnectionPanel")
        for locked_elem in (cb_elem, panel_elem):
            if locked_elem is not None and locked_elem.get("Locked") == "True":
                failures.append(f"{box_label}: <{locked_elem.tag}> is locked")

        containers = box_elem.findall("ItemContainer")
        if len(containers) < 2:
            failures.append(
                f"{box_label}: expected 2 <ItemContainer> elements, found {len(containers)}"
            )
        if len(box.comp_slots) > CIRCUITBOX_COMP_CAPACITY:
            failures.append(
                f"{box_label}: component container has {len(box.comp_slots)} slots > {CIRCUITBOX_COMP_CAPACITY}"
            )
        for s_idx, stack in enumerate(box.comp_slots):
            if len(stack) > 1:
                failures.append(
                    f"{box_label}: component container slot {s_idx} has stack size {len(stack)} > 1"
                )
        if len(box.wire_slots) > CIRCUITBOX_WIRE_SLOTS:
            failures.append(
                f"{box_label}: wire container has {len(box.wire_slots)} slots > {CIRCUITBOX_WIRE_SLOTS}"
            )
        for s_idx, stack in enumerate(box.wire_slots):
            if len(stack) > CIRCUITBOX_WIRE_STACK:
                failures.append(
                    f"{box_label}: wire container slot {s_idx} has stack size {len(stack)} > {CIRCUITBOX_WIRE_STACK}"
                )
            slot_idfs = {
                (by_id[str(wid)].get("identifier") or "").lower()
                for wid in stack
                if str(wid) in by_id
            }
            if len(slot_idfs) > 1:
                failures.append(
                    f"{box_label}: wire container slot {s_idx} mixes wire prefabs {sorted(slot_idfs)}"
                )

        # Load order: every <Component> must precede every <Wire> (CircuitBox.cs:170-193).
        seen_wire = False
        for tag in box.child_tags:
            t_low = tag.lower()
            if t_low == "wire":
                seen_wire = True
            elif t_low == "component" and seen_wire:
                failures.append(
                    f"{box_label}: <Wire> appears before <Component> inside <CircuitBox>"
                )
                break

        # Validate <Component> entries and backingitemid resolution.
        comp_by_cb_id: dict[str, circuitbox.BoxComponent] = {}
        seen_comp_slots: set[tuple[int, int]] = set()
        referenced_comp_ids: set[int] = set()
        for comp in box.components:
            if not comp.cb_id:
                failures.append(f"{box_label}: <Component> missing id attribute")
            elif comp.cb_id in comp_by_cb_id:
                failures.append(f"{box_label}: duplicate <Component id={comp.cb_id!r}>")
            comp_by_cb_id[comp.cb_id] = comp

            if comp.backing_slot is None or comp.backing_index is None:
                failures.append(
                    f"{box_label}: <Component id={comp.cb_id!r}> invalid backingitemid={comp.backing_raw!r}"
                )
                continue
            slot_pair = (comp.backing_slot, comp.backing_index)
            if slot_pair in seen_comp_slots:
                failures.append(
                    f"{box_label}: duplicate component backingitemid={comp.backing_raw!r}"
                )
            seen_comp_slots.add(slot_pair)
            if comp.item_id is None or str(comp.item_id) not in by_id:
                failures.append(
                    f"{box_label}: <Component id={comp.cb_id!r}> backingitemid={comp.backing_raw!r} "
                    "does not resolve to a contained item"
                )
                continue
            referenced_comp_ids.add(comp.item_id)
            backing_elem = by_id[str(comp.item_id)]
            if prefab_map:
                tags = _resolve_prefab_tags(
                    backing_elem.get("identifier") or "", prefab_map
                )
                if tags is None or "circuitboxcomponent" not in tags:
                    failures.append(
                        f"{box_label}: contained component #{comp.item_id} ({backing_elem.get('identifier')}) "
                        "lacks circuitboxcomponent prefab tag"
                    )

        for cid in sorted(box.contained_comp_ids - referenced_comp_ids):
            failures.append(
                f"{box_label}: contained component #{cid} has no <Component> entry"
            )

        # No contained part may retain a loose <link>.
        for cid in sorted(box.contained_comp_ids):
            comp_elem = by_id.get(str(cid))
            if comp_elem is None:
                continue
            cp = comp_elem.find("ConnectionPanel")
            if cp is None:
                continue
            for pin in cp:
                if pin.tag not in ("input", "output"):
                    continue
                pin_name = pin.get("name") or ""
                for lnk in pin.findall("link"):
                    wid_str = lnk.get("w") or ""
                    if (
                        not wid_str.isdigit()
                        or int(wid_str) not in box.contained_wire_ids
                    ):
                        failures.append(
                            f"{box_label}: contained part #{cid} ({comp_elem.get('identifier')}).{pin_name} "
                            f"has loose <link w={wid_str!r}>"
                        )

        box_pins = _item_panel_pins(box_elem)
        box_ext_pins: set[str] = set()
        box_cp = box_elem.find("ConnectionPanel")
        if box_cp is not None:
            for pin in box_cp:
                if pin.tag in ("input", "output") and pin.findall("link"):
                    pin_name = pin.get("name") or ""
                    if pin_name:
                        box_ext_pins.add(pin_name)

        # Validate <Wire> entries.
        seen_wire_ids: set[str] = set()
        seen_wire_slots: set[tuple[int, int]] = set()
        referenced_wire_ids: set[int] = set()
        box_int_pins: set[str] = set()

        for bw in box.wires:
            if not bw.wire_id:
                failures.append(f"{box_label}: <Wire> missing id attribute")
            elif bw.wire_id in seen_wire_ids:
                failures.append(f"{box_label}: duplicate <Wire id={bw.wire_id!r}>")
            seen_wire_ids.add(bw.wire_id)

            from_is_ext = bw.from_target == ""
            to_is_ext = bw.to_target == ""

            # Validate <From> pin.
            from_item_id: int | None = None
            if from_is_ext:
                box_int_pins.add(bw.from_name)
                if box_pins.get(bw.from_name) != "input":
                    failures.append(
                        f'{box_label}: <Wire id={bw.wire_id!r}> <From name={bw.from_name!r} target=""> '
                        "does not name an existing box input pin"
                    )
            else:
                from_comp = comp_by_cb_id.get(bw.from_target)
                if from_comp is None or from_comp.item_id is None:
                    failures.append(
                        f"{box_label}: <Wire id={bw.wire_id!r}> <From target={bw.from_target!r}> "
                        "does not resolve to a component"
                    )
                else:
                    from_item_id = from_comp.item_id
                    comp_elem = by_id.get(str(from_item_id))
                    comp_pins = (
                        _item_panel_pins(comp_elem) if comp_elem is not None else {}
                    )
                    if comp_pins.get(bw.from_name) != "output":
                        failures.append(
                            f"{box_label}: <Wire id={bw.wire_id!r}> <From name={bw.from_name!r} target={bw.from_target!r}> "
                            f"does not name an existing output pin on #{from_item_id}"
                        )

            # Validate <To> pin.
            to_item_id: int | None = None
            if to_is_ext:
                box_int_pins.add(bw.to_name)
                if box_pins.get(bw.to_name) != "output":
                    failures.append(
                        f'{box_label}: <Wire id={bw.wire_id!r}> <To name={bw.to_name!r} target=""> '
                        "does not name an existing box output pin"
                    )
            else:
                to_comp = comp_by_cb_id.get(bw.to_target)
                if to_comp is None or to_comp.item_id is None:
                    failures.append(
                        f"{box_label}: <Wire id={bw.wire_id!r}> <To target={bw.to_target!r}> "
                        "does not resolve to a component"
                    )
                else:
                    to_item_id = to_comp.item_id
                    comp_elem = by_id.get(str(to_item_id))
                    comp_pins = (
                        _item_panel_pins(comp_elem) if comp_elem is not None else {}
                    )
                    if comp_pins.get(bw.to_name) != "input":
                        failures.append(
                            f"{box_label}: <Wire id={bw.wire_id!r}> <To name={bw.to_name!r} target={bw.to_target!r}> "
                            f"does not name an existing input pin on #{to_item_id}"
                        )

            # Validate backingitemid for external vs internal component-to-component wires.
            if from_is_ext or to_is_ext:
                if bw.backing_raw != "":
                    failures.append(
                        f"{box_label}: <Wire id={bw.wire_id!r}> touches box I/O pin but has backingitemid={bw.backing_raw!r}"
                    )
            else:
                if bw.backing_slot is None or bw.backing_index is None:
                    failures.append(
                        f"{box_label}: <Wire id={bw.wire_id!r}> invalid backingitemid={bw.backing_raw!r}"
                    )
                    continue
                slot_pair = (bw.backing_slot, bw.backing_index)
                if slot_pair in seen_wire_slots:
                    failures.append(
                        f"{box_label}: duplicate wire backingitemid={bw.backing_raw!r}"
                    )
                seen_wire_slots.add(slot_pair)
                if bw.item_id is None or str(bw.item_id) not in wires:
                    failures.append(
                        f"{box_label}: <Wire id={bw.wire_id!r}> backingitemid={bw.backing_raw!r} "
                        "does not resolve to a contained wire item"
                    )
                    continue
                referenced_wire_ids.add(bw.item_id)
                if from_item_id is not None and to_item_id is not None:
                    actual_ends = {
                        (int(e.get("ID") or "0"), p_name)
                        for e, p_name, _ in wire_ends.get(str(bw.item_id), ())
                    }
                    expected_ends = {
                        (from_item_id, bw.from_name),
                        (to_item_id, bw.to_name),
                    }
                    if actual_ends != expected_ends:
                        failures.append(
                            f"{box_label}: <Wire id={bw.wire_id!r}> backing wire #{bw.item_id} "
                            f"links {sorted(actual_ends)} != expected {sorted(expected_ends)}"
                        )
                    # The game connects a backing wire From at end 0 and To at
                    # end 1 (`CircuitBoxWire.cs:128-129`).
                    for end_id, end_pin, want_i in (
                        (from_item_id, bw.from_name, "0"),
                        (to_item_id, bw.to_name, "1"),
                    ):
                        end_elem = by_id.get(str(end_id))
                        if end_elem is None:
                            failures.append(
                                f"{box_label}: <Wire id={bw.wire_id!r}> backing wire "
                                f"#{bw.item_id} ends on missing entity #{end_id}"
                            )
                            continue
                        link = _find_link(end_elem, end_pin, bw.item_id)
                        if link is None:
                            continue
                        got_i = link.get("i")
                        if got_i is None:
                            failures.append(
                                f"{box_label}: <Wire id={bw.wire_id!r}> backing wire "
                                f"#{bw.item_id} has a link with no i on "
                                f"#{end_id}.{end_pin}, expected {want_i}"
                            )
                        elif got_i != want_i:
                            failures.append(
                                f"{box_label}: <Wire id={bw.wire_id!r}> backing wire "
                                f"#{bw.item_id} has i={got_i} on #{end_id}.{end_pin}, "
                                f"expected {want_i}"
                            )

        for wid in sorted(box.contained_wire_ids - referenced_wire_ids):
            failures.append(f"{box_label}: contained wire #{wid} has no <Wire> entry")

        # No box pin without a wire on both sides.
        for pin_name in sorted(box_ext_pins - box_int_pins):
            failures.append(
                f"{box_label}: box pin {pin_name!r} has outside wire(s) but no inside <Wire>"
            )
        for pin_name in sorted(box_int_pins - box_ext_pins):
            failures.append(
                f"{box_label}: box pin {pin_name!r} has inside <Wire>(s) but no outside wire"
            )

    return len(boxes)


def required_packages(root: ET.Element) -> set[str]:
    """Return the lowercase package names in a sub element's `requiredcontentpackages`.

    Args:
        root: A `<Submarine>` or `<LinkedSubmarine>` element.

    Returns:
        Set of trimmed, lowercased package names (empty names dropped).
    """
    raw = root.get("requiredcontentpackages") or ""
    return {name.strip().lower() for name in raw.split(",") if name.strip()}


def check_xml(
    xml_text: str,
    *,
    prefabs: dict[str, dict[str, object]] | None = None,
) -> tuple[list[str], dict[str, int]]:
    """Run integrity, prefab pin-limit, and power-link checks on submarine XML.

    The main sub and each embedded `<LinkedSubmarine>` are checked separately;
    failures inside an embedded sub are prefixed with `LinkedSubmarine '<name>': `.

    Args:
        xml_text: Decompressed submarine XML text.
        prefabs: Optional pre-loaded prefab dictionary.

    Returns:
        Tuple `(failures, stats)` where `failures` is a list of failure reasons
        and `stats` holds summary counts for the main sub, plus `linked_subs`
        and the summed `linked_entities`, `linked_items`, `linked_wires`,
        `linked_unknown_prefab_items` and `linked_mod_items`.
    """
    try:
        root = ET.fromstring(xml_text.lstrip("\ufeff"))
    except ET.ParseError as err:
        return ([f"XML parse error: {err}"], {})

    prefab_map = prefabs if prefabs is not None else load_prefabs()
    failures, stats = _check_tree(root, prefab_map)
    linked = [elem for elem in root if elem.tag == "LinkedSubmarine"]
    stats["linked_subs"] = len(linked)
    summed = ("entities", "items", "wires", "unknown_prefab_items", "mod_items")
    for key in summed:
        stats[f"linked_{key}"] = 0
    for sub_elem in linked:
        sub_failures, sub_stats = _check_tree(sub_elem, prefab_map)
        prefix = f"LinkedSubmarine {sub_elem.get('name')!r}: "
        failures.extend(prefix + reason for reason in sub_failures)
        for key in summed:
            stats[f"linked_{key}"] += sub_stats[key]
    return failures, stats


def _check_tree(
    root: ET.Element,
    prefab_map: dict[str, dict[str, object]],
) -> tuple[list[str], dict[str, int]]:
    """Run every check on the direct children of one sub element.

    Args:
        root: A `<Submarine>` or `<LinkedSubmarine>` element.
        prefab_map: Loaded prefab dictionary (may be empty).

    Returns:
        Tuple `(failures, stats)` for this sub alone.
    """
    failures: list[str] = []
    by_id: dict[str, ET.Element] = {}
    for elem in root:
        raw_id = elem.get("ID")
        if raw_id is None:
            continue
        if raw_id in by_id:
            failures.append(f"duplicate ID {raw_id}")
        by_id[raw_id] = elem
        try:
            num_id = int(raw_id)
        except ValueError:
            failures.append(f"non-integer ID {raw_id!r} on <{elem.tag}>")
        else:
            if num_id <= 0 or num_id > MAX_VALID_ID:
                failures.append(f"ID {num_id} out of valid range 1..{MAX_VALID_ID}")

    ids = set(by_id)
    items = [e for e in root if e.tag == "Item"]

    # Reference integrity: linked, contained, waypoint refs.
    contained_counts: collections.Counter[str] = collections.Counter()
    for elem in root:
        elem_label = f"#{elem.get('ID')} {elem.get('identifier') or elem.tag}"
        for ref in (elem.get("linked") or "").split(","):
            if ref and ref not in ids:
                failures.append(f"bad linked ref {ref} on {elem_label}")
        if elem.tag == "WayPoint":
            for attr, val in elem.attrib.items():
                if (
                    (attr.startswith("linkedto") or attr in ("ladders", "gap"))
                    and val != "0"
                    and val not in ids
                ):
                    failures.append(f"bad WayPoint #{elem.get('ID')} {attr}={val}")
        for child in elem:
            contained_raw = child.get("contained")
            if contained_raw is not None:
                for ref in re.split("[,;]", contained_raw):
                    if not ref:
                        continue
                    if ref not in ids:
                        failures.append(f"bad contained ref {ref} on {elem_label}")
                    contained_counts[ref] += 1

    for cid, count in sorted(contained_counts.items()):
        if count > 1:
            failures.append(f"item #{cid} contained in {count} containers")

    # Wires and <link w="..."> references.
    wires: dict[str, ET.Element] = {
        e.get("ID") or "": e for e in items if circuitbox.is_wire_item(e)
    }
    wire_ends: dict[str, list[tuple[ET.Element, str, str]]] = collections.defaultdict(
        list
    )
    for item in items:
        cp = item.find("ConnectionPanel")
        if cp is None:
            continue
        for pin in cp:
            if pin.tag not in ("input", "output"):
                continue
            pin_name = pin.get("name") or ""
            for link in pin.findall("link"):
                wid = link.get("w")
                if wid is None:
                    failures.append(
                        f"missing w attribute on link in #{item.get('ID')} {item.get('identifier')}.{pin_name}"
                    )
                    continue
                if wid not in wires:
                    failures.append(
                        f"link w={wid} on #{item.get('ID')} {item.get('identifier')}.{pin_name} "
                        "does not resolve to a wire"
                    )
                wire_ends[wid].append((item, pin_name, pin.tag))

    spare_wires = 0
    for wid, wire_elem in wires.items():
        end_count = len(wire_ends.get(wid, ()))
        if end_count == 2:
            continue
        if end_count == 0 and contained_counts[wid] > 0:
            spare_wires += 1
            continue
        failures.append(
            f"wire #{wid} ({wire_elem.get('identifier')}) has {end_count} end(s) "
            f"({'contained' if contained_counts[wid] else 'loose'})"
        )

    # Pin limits against prefab maxwires.
    unknown_ids: collections.Counter[str] = collections.Counter()
    mod_items = 0
    sub_packages = required_packages(root)
    if not prefab_map:
        failures.append("prefabs unavailable: set BAROTRAUMA_DIR or PREFABS_CACHE")
    else:
        for item in items:
            idf = item.get("identifier") or ""
            pins = _resolve_prefab_pins(idf, prefab_map)
            cp = item.find("ConnectionPanel")
            if pins is None and idf.lower() in MOD_ITEM_PACKAGES:
                package, pins = MOD_ITEM_PACKAGES[idf.lower()]
                if package.lower() in sub_packages:
                    mod_items += 1
                else:
                    failures.append(
                        f"mod item #{item.get('ID')} {idf} needs content package "
                        f"{package!r} in requiredcontentpackages"
                    )
            if pins is None:
                is_wired = cp is not None and any(
                    pin.tag in ("input", "output") and pin.findall("link") for pin in cp
                )
                if is_wired and idf.lower() not in ALLOWED_UNKNOWN_WIRED_IDENTIFIERS:
                    failures.append(
                        f"unknown prefab for wired item #{item.get('ID')} {idf}"
                    )
                else:
                    unknown_ids[idf.lower()] += 1
                continue
            if cp is None:
                continue
            for pin in cp:
                if pin.tag not in ("input", "output"):
                    continue
                pin_name = pin.get("name") or ""
                link_count = len(pin.findall("link"))
                if pin_name not in pins:
                    if link_count > 0:
                        failures.append(
                            f"pin {pin_name!r} not in prefab for #{item.get('ID')} {idf} ({link_count} wires)"
                        )
                    continue
                expected_kind, max_wires = pins[pin_name]
                if expected_kind != pin.tag:
                    failures.append(
                        f"pin kind mismatch on #{item.get('ID')} {idf}.{pin_name}: "
                        f"expected {expected_kind}, got {pin.tag}"
                    )
                if isinstance(max_wires, int) and link_count > max_wires:
                    failures.append(
                        f"pin #{item.get('ID')} {idf}.{pin_name} has {link_count} wires > maxwires {max_wires}"
                    )

    # Power-link rule: power wire joins output to input unless one end is tagged junctionbox or dock.
    for wid, ends in wire_ends.items():
        if len(ends) != 2:
            continue
        (item_a, pin_a, kind_a), (item_b, pin_b, kind_b) = ends
        a_power = pin_a in circuitbox.POWER_PINS
        b_power = pin_b in circuitbox.POWER_PINS
        if a_power or b_power:
            if not (a_power and b_power):
                failures.append(
                    f"power<->signal wire #{wid}: #{item_a.get('ID')} {item_a.get('identifier')}.{pin_a} "
                    f"<-> #{item_b.get('ID')} {item_b.get('identifier')}.{pin_b}"
                )
                continue
            if kind_a == kind_b and not (
                _has_jb_or_dock_tag(item_a) or _has_jb_or_dock_tag(item_b)
            ):
                failures.append(
                    f"invalid power link wire #{wid}: #{item_a.get('ID')} {item_a.get('identifier')}.{pin_a}({kind_a}) "
                    f"<-> #{item_b.get('ID')} {item_b.get('identifier')}.{pin_b}({kind_b})"
                )

    # Pipe valve and weak-point linking rule:
    # every `valve` links to at least one pump, every `pipeweakpoint*` links to
    # exactly one `valve`, and each valve <-> weak-point and valve <-> pump link
    # is present on both ends.
    for item in items:
        item_id = item.get("ID") or ""
        idf = (item.get("identifier") or "").lower()
        links = _linked_ids(item)
        if idf == "valve":
            linked_targets = [by_id[ref] for ref in links if ref in by_id]
            if not any(_is_pump_item(target) for target in linked_targets):
                failures.append(
                    f"valve #{item_id} does not link to any pump (linked={item.get('linked')!r})"
                )
            for ref in links:
                target = by_id.get(ref)
                if target is None:
                    continue
                t_idf = (target.get("identifier") or "").lower()
                if t_idf.startswith("pipeweakpoint") and item_id not in _linked_ids(
                    target
                ):
                    failures.append(
                        f"valve #{item_id} links to {t_idf} #{ref}, but #{ref} does not link back"
                    )
                if _is_pump_item(target) and item_id not in _linked_ids(target):
                    failures.append(
                        f"valve #{item_id} links to pump #{ref}, but pump #{ref} does not link back"
                    )
        elif idf.startswith("pipeweakpoint"):
            linked_valves = [
                ref
                for ref in links
                if ref in by_id
                and (by_id[ref].get("identifier") or "").lower() == "valve"
            ]
            if len(linked_valves) != 1:
                failures.append(
                    f"{idf} #{item_id} must link to exactly 1 valve, found {len(linked_valves)} "
                    f"(linked={item.get('linked')!r})"
                )
            else:
                valve_id = linked_valves[0]
                if item_id not in _linked_ids(by_id[valve_id]):
                    failures.append(
                        f"{idf} #{item_id} links to valve #{valve_id}, but valve #{valve_id} does not link back"
                    )
        elif _is_pump_item(item):
            for ref in links:
                target = by_id.get(ref)
                if target is None:
                    continue
                t_idf = (target.get("identifier") or "").lower()
                if t_idf == "valve" and item_id not in _linked_ids(target):
                    failures.append(
                        f"pump #{item_id} links to valve #{ref}, but valve #{ref} does not link back"
                    )

    box_count = _check_circuit_boxes(
        root,
        by_id,
        wires,
        wire_ends,
        prefab_map,
        failures,
    )

    stats = {
        "entities": len(by_id),
        "items": len(items),
        "wires": len(wires),
        "spare_wires": spare_wires,
        "unknown_prefab_items": sum(unknown_ids.values()),
        "mod_items": mod_items,
        "circuit_boxes": box_count,
    }
    return failures, stats


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for `tools/check.py <sub or xml>`.

    Args:
        argv: Optional CLI argument list (defaults to `sys.argv[1:]`).

    Returns:
        0 if all checks pass, 1 on any failure.
    """
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("FAIL usage: python -I tools/check.py <sub or xml>", file=sys.stderr)
        return 1
    target = Path(args[0])
    try:
        xml_text = subfile.read_sub_or_xml(target)
    except subfile.SubfileError as err:
        print(f"FAIL {err}")
        return 1

    failures, stats = check_xml(xml_text)
    for reason in failures:
        print(f"FAIL {reason}")
    if failures:
        return 1
    print(
        f"OK {target} (entities={stats['entities']}, items={stats['items']}, "
        f"wires={stats['wires']}, spare_wires={stats['spare_wires']}, "
        f"unknown_skipped={stats['unknown_prefab_items']}, "
        f"mod_items={stats['mod_items']}, circuit_boxes={stats['circuit_boxes']}; "
        f"linked_subs={stats['linked_subs']} "
        f"(entities={stats['linked_entities']}, items={stats['linked_items']}, "
        f"wires={stats['linked_wires']}, "
        f"unknown_skipped={stats['linked_unknown_prefab_items']}, "
        f"mod_items={stats['linked_mod_items']}))"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
