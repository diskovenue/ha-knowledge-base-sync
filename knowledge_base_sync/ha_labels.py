"""Synchronize directly assigned HA registry labels; no inherited/entity labels."""
import json
import uuid
from collections import Counter

from devices import DEVICE_PROPERTIES, compare_devices, device_id
from device_inventory import STATUS as DEVICE_STATUS, status_for
from rooms import (API_BASE, ProbeError, api_request, read_rows, registry_index,
                   retrieve_page, select_property, text_property, validated_page_id)

LABEL = "HA-Labels"
AREA_KEY = "HA-Bereich-ID"
AREA_FIELDS = {AREA_KEY: "rich_text", LABEL: "multi_select"}
DEVICE_FIELDS = {**DEVICE_PROPERTIES, DEVICE_STATUS: "select", LABEL: "multi_select"}
MAX_WRITES_PER_SCOPE = 60
MAX_TOTAL_WRITES = 120


def valid_name(value):
    # Notion multi-select values cannot contain commas; never silently transform a name.
    if (not isinstance(value, str) or not value.strip() or len(value) > 100 or
            value != value.strip() or "," in value or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ProbeError("HA-Labels: Labelname nicht als Notion-Mehrfachauswahl darstellbar")
    return value


def label_names(labels):
    index = registry_index(labels, "label_id")
    names = {key: valid_name(entry["name"]) for key, entry in index.items()}
    if len({v.casefold() for v in names.values()}) != len(names):
        raise ProbeError("HA-Labels: mehrdeutige Labelnamen")
    return names


def direct_labels(entry, names):
    ids = entry.get("labels")
    if (not isinstance(ids, list) or any(not isinstance(key, str) or key not in names for key in ids)
            or len(ids) != len(set(ids))):
        raise ProbeError("HA-Labels: direkte Labelzuordnung nicht vollstaendig lesbar")
    return {names[key] for key in ids}


def label_snapshot(row, fields):
    props = row.get("properties")
    if not isinstance(props, dict):
        raise ProbeError("HA-Labels: Notion-Zeile ohne Eigenschaften")
    result = {}
    for key, kind in fields.items():
        if kind == "multi_select":
            value = props.get(key)
            if (not isinstance(value, dict) or value.get("type") != kind or
                    not isinstance(value.get(kind), list)):
                raise ProbeError("HA-Labels: Mehrfachauswahl fehlt")
            names = [valid_name(v.get("name")) if isinstance(v, dict) else valid_name(None)
                     for v in value[kind]]
            if len({v.casefold() for v in names}) != len(names):
                raise ProbeError("HA-Labels: doppelte Notion-Labels")
            result[key] = tuple(sorted(names))
        elif kind == "select":
            result[key] = select_property(props, key)
        else:
            result[key] = text_property(props, key, fields)
    return result


def plan_rows(rows, source, fields, desired):
    actions, seen = [], set()
    counts = Counter({k: 0 for k in ("mapped", "manual", "unchanged", "changed", "cleared", "labelled")})
    for row in rows:
        page = validated_page_id(row, source)
        if page in seen:
            raise ProbeError("HA-Labels: doppelte Notion-Seite")
        seen.add(page)
        before = label_snapshot(row, fields)
        target = desired(before)
        if target is None:
            counts["manual"] += 1
            if before[LABEL]:
                raise ProbeError("HA-Labels: Labels ohne bestaetigte HA-Zuordnung")
            continue
        target = tuple(sorted(target))
        if len(target) > 100:
            raise ProbeError("HA-Labels: zu viele Labels")
        counts["mapped"] += 1
        counts["labelled"] += bool(target)
        if before[LABEL] == target:
            counts["unchanged"] += 1
            continue
        counts["changed"] += 1
        counts["cleared"] += bool(before[LABEL]) and not target
        actions.append((page, before, target))
    if (len(actions) > MAX_WRITES_PER_SCOPE or
            counts["cleared"] > min(5, max(2, (counts["mapped"] + 4) // 5))):
        raise ProbeError("HA-Labels: Sicherheitslimit fuer Aenderungen erreicht")
    return actions, counts


def plan_areas(areas, names, rows, source):
    index = registry_index(areas, "area_id")
    if not index:
        raise ProbeError("HA-Labels: leeres Bereichsregister")
    direct = {key: direct_labels(entry, names) for key, entry in index.items()}
    seen = set()

    def desired(before):
        key = before[AREA_KEY].strip()
        if not key:
            return None
        if key in seen:
            raise ProbeError("HA-Labels: doppelte Bereichs-ID")
        seen.add(key)
        return direct.get(key, set())

    result = plan_rows(rows, source, AREA_FIELDS, desired)
    if not set(index).issubset(seen):
        raise ProbeError("HA-Labels: Bereichsregister in Notion unvollstaendig")
    return result


def plan_devices(devices, entries, names, rows, source):
    if not devices or compare_devices(devices, entries, rows)["duplicate_ids"]:
        raise ProbeError("HA-Labels: leeres Geraeteregister oder mehrdeutige IDs")
    index = {device_id(d["id"]): d for d in devices}

    def desired(before):
        primary = before["HA-Geräte-ID"].strip()
        if not primary:
            if before[DEVICE_STATUS]:
                raise ProbeError("HA-Labels: Geraetestatus ohne Geraete-ID")
            return None
        keys = [device_id(primary), *(device_id(v) for v in
                before["Weitere HA-Geräte-IDs"].splitlines() if v.strip())]
        if before[DEVICE_STATUS] != status_for(keys, index):
            raise ProbeError("HA-Labels: Geraetebestand zuerst abgleichen")
        # Only currently present, explicitly linked device registrations.
        return set().union(*(direct_labels(index[key], names) for key in keys if key in index))

    return plan_rows(rows, source, DEVICE_FIELDS, desired)


def apply(token, source, fields, actions):
    for page, before, target in actions:
        current = retrieve_page(token, page, property_schema=fields)
        if validated_page_id(current, source) != page or label_snapshot(current, fields) != before:
            raise ProbeError("HA-Labels: Notion-Zeile zwischenzeitlich geaendert")
        body = {"properties": {LABEL: {"multi_select": [{"name": name} for name in target]}}}
        result = api_request(token, API_BASE + "pages/" + str(uuid.UUID(page)),
                             "PATCH", json.dumps(body).encode("utf-8"))
        if validated_page_id(result, source) != page:
            raise ProbeError("HA-Labels: unerwartete Seite geschrieben")
    return len(actions)


def sync_labels(areas, devices, entries, labels):
    try:
        with open("/data/options.json", encoding="utf-8") as handle:
            options = json.load(handle)
        mode = options.get("notion_ha_labels_mode", "dry_run")
        if mode not in ("dry_run", "apply"):
            raise ProbeError("HA-Labels: ungueltiger Modus")
        token = (options.get("notion_token") or "").strip()
        if not token:
            raise ProbeError("HA-Labels: Notion-Token fehlt")
        names = label_names(labels)
        scopes = (
            ("Bereiche", "notion_areas_data_source_id", AREA_FIELDS,
             lambda rows, source: plan_areas(areas, names, rows, source)),
            ("Geraete", "notion_devices_data_source_id", DEVICE_FIELDS,
             lambda rows, source: plan_devices(devices, entries, names, rows, source)),
        )
        plans, sources = [], set()
        for label, option, fields, planner in scopes:
            source = (options.get(option) or "").strip()
            if not source:
                continue
            source, rows = read_rows(token, str(uuid.UUID(source)), with_source=True, property_schema=fields)
            if source in sources:
                raise ProbeError("HA-Labels: Datenquellen nicht eindeutig")
            sources.add(source)
            actions, counts = planner(rows, source)
            plans.append((source, fields, planner, actions))
            print(f"HA-Labels - {label}: {counts['mapped']} zugeordnet; {counts['labelled']} mit Labels; "
                  f"{counts['changed']} Aenderungen (davon {counts['cleared']} entfallend); "
                  f"{counts['unchanged']} unveraendert; {counts['manual']} Alt-/Handeintraege ausgelassen.")
        if not plans:
            raise ProbeError("HA-Labels: keine Notion-Datenquelle konfiguriert")
        if sum(len(p[3]) for p in plans) > MAX_TOTAL_WRITES:
            raise ProbeError("HA-Labels: Sicherheitslimit fuer Gesamtplan erreicht")
        if mode == "dry_run":
            print("HA-Labels-Dry-Run: keine Labels geschrieben.")
            return 0
        written = sum(apply(token, source, fields, actions) for source, fields, _, actions in plans)
        for source, fields, planner, _ in plans:
            remaining, _ = planner(read_rows(token, source, property_schema=fields), source)
            if remaining:
                raise ProbeError("HA-Labels: Abgleich nach Schreiben nicht vollstaendig")
        print(f"HA-Labels-Abgleich erfolgreich: {written} Eintraege aktualisiert.")
        return 0
    except ProbeError as error:
        print(f"HA-Labels fehlgeschlagen: {error}")
        return 1
    except Exception as error:
        print(f"HA-Labels abgebrochen: {type(error).__name__}")
        return 1
