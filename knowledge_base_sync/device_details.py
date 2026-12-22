"""Synchronize confirmed device metadata and area relations using stable registry IDs."""
import json
import uuid
from collections import Counter
from devices import DEVICE_PROPERTIES, compare_devices, device_id
from rooms import (API_BASE, ProbeError, api_request, notion_request, read_rows,
                   retrieve_page, text_property, text_value, validated_page_id,
                   registry_index)

DETAIL_PROPERTIES = {**DEVICE_PROPERTIES, "Hersteller": "rich_text",
                     "Modell": "rich_text", "Bereich": "relation"}
MANAGED = {"Hersteller", "Modell", "Bereich"}
MAX_DETAIL_WRITES = 30


def relation_value(props, name):
    prop = props.get(name)
    if (not isinstance(prop, dict) or prop.get("type") != "relation"
            or prop.get("has_more") is not False or not isinstance(prop.get("relation"), list)):
        raise ProbeError("Notion-Bereichsrelation fehlt oder ist unvollstaendig")
    try:
        ids = tuple(sorted(str(uuid.UUID(item["id"])) for item in prop["relation"]))
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ProbeError("Ungueltige Notion-Bereichsrelation") from None
    if len(set(ids)) != len(ids):
        raise ProbeError("Doppelte Notion-Bereichsrelation")
    return ids


def detail_snapshot(row):
    props = row.get("properties")
    if not isinstance(props, dict):
        raise ProbeError("Notion-Geraet ohne Eigenschaften")
    return {name: relation_value(props, name) if kind == "relation"
            else text_property(props, name, DETAIL_PROPERTIES)
            for name, kind in DETAIL_PROPERTIES.items()}


def area_pages(areas, rows, area_source):
    live = registry_index(areas, "area_id")
    index = {}
    for row in rows:
        key = text_property(row.get("properties", {}), "HA-Bereich-ID").strip()
        if not key:
            continue
        if key in index:
            raise ProbeError("Geraete-Details: doppelte Notion-Bereichs-ID")
        index[key] = validated_page_id(row, area_source)
    if set(live) - set(index):
        raise ProbeError("Geraete-Details: HA-Bereiche noch nicht vollstaendig in Notion")
    return {k: index[k] for k in live}


def check_relation_target(token, source, area_source):
    metadata = notion_request(token, source)
    try:
        target = metadata["properties"]["Bereich"]["relation"]["data_source_id"]
        if uuid.UUID(target) != uuid.UUID(area_source):
            raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ProbeError("Geraete-Details: Bereichsrelation verweist nicht auf konfigurierte Raum-Datenquelle") from None


def plan_details(devices, config_entries, rows, source, area_index):
    audit = compare_devices(devices, config_entries, rows)
    if audit["duplicate_ids"]:
        raise ProbeError("Geraete-Details: mehrdeutige Geraete-IDs")
    index = {device_id(d["id"]): d for d in devices}
    domains = {v["entry_id"]: v["domain"] for v in config_entries}
    counts = Counter({"mapped": 0, "tracker": 0, "manufacturer": 0, "model": 0,
                      "unknown_manufacturer": 0, "unknown_model": 0,
                      "area": 0, "area_clear": 0, "area_missing": 0})
    actions = []
    for row in rows:
        props = row.get("properties", {})
        primary = text_property(props, "HA-Geräte-ID", DETAIL_PROPERTIES).strip()
        if not primary or device_id(primary) not in index:
            continue
        before = detail_snapshot(row)
        entry = index[device_id(primary)]
        page_id = validated_page_id(row, source)
        changed = {}
        counts["mapped"] += 1
        # A FRITZ-only network tracker reports the tracker itself, not the
        # physical device manufacturer/model. Do not replace known hardware
        # information with the network integration's generic description.
        linked = entry.get("config_entries")
        tracker = (isinstance(linked, list) and bool(linked)
                   and {domains.get(k) for k in linked} == {"fritz"}
                   and entry.get("model") == "FRITZ!Box Tracked device")
        if tracker:
            counts["tracker"] += 1
        else:
            for field, attr in (("Hersteller", "manufacturer"), ("Modell", "model")):
                value = entry.get(attr)
                if value is None or value == "":
                    counts["unknown_" + attr] += 1
                    continue
                if not isinstance(value, str) or not value.strip():
                    raise ProbeError("Geraete-Details: ungueltiges HA-Hardwarefeld")
                if before[field] != value:
                    changed[field] = text_value("rich_text", value)
                    counts[attr] += 1
        if "area_id" not in entry:
            raise ProbeError("Geraete-Details: HA-Bereichszuordnung fehlt")
        key = entry["area_id"]
        if key is None:
            desired = ()
            counts["area_missing"] += 1
        elif isinstance(key, str) and key in area_index:
            desired = (area_index[key],)
        else:
            raise ProbeError("Geraete-Details: ungueltige oder unbekannte HA-Bereichs-ID")
        if before["Bereich"] != desired:
            # Empty means HA explicitly has no area; never invent an assignment.
            changed["Bereich"] = {"relation": [{"id": id_} for id_ in desired]}
            counts["area"] += 1
            if not desired:
                counts["area_clear"] += 1
        if changed:
            actions.append((page_id, before, changed))
    if len(actions) > MAX_DETAIL_WRITES:
        raise ProbeError("Geraete-Details: Sicherheitslimit fuer Aenderungen erreicht")
    return actions, counts


def apply_details(token, source, actions):
    for page_id, before, properties in actions:
        if not properties or not set(properties).issubset(MANAGED):
            raise ProbeError("Geraete-Details: ungueltige Schreiboperation")
        current = retrieve_page(token, page_id, property_schema=DETAIL_PROPERTIES)
        if validated_page_id(current, source) != page_id or detail_snapshot(current) != before:
            raise ProbeError("Geraete-Details: Zeile zwischenzeitlich geaendert")
        result = api_request(token, API_BASE + "pages/" + str(uuid.UUID(page_id)),
                             "PATCH", json.dumps({"properties": properties}).encode("utf-8"))
        if validated_page_id(result, source) != page_id:
            raise ProbeError("Notion meldet eine unerwartete geaenderte Seite")
    return len(actions)


def sync_device_details(devices, config_entries, areas):
    try:
        with open("/data/options.json", encoding="utf-8") as handle:
            options = json.load(handle)
        source = (options.get("notion_devices_data_source_id") or "").strip()
        area_source = (options.get("notion_areas_data_source_id") or "").strip()
        token = (options.get("notion_token") or "").strip()
        if not source or not area_source:
            print("Geraete-Details: nicht konfiguriert.")
            return 0
        if not token:
            raise ProbeError("Notion-Token fehlt")
        mode = options.get("notion_device_details_mode", "dry_run")
        if mode not in ("dry_run", "apply"):
            raise ProbeError("Geraete-Details: ungueltiger Abgleichsmodus")
        try:
            source, area_source = str(uuid.UUID(source)), str(uuid.UUID(area_source))
        except ValueError:
            raise ProbeError("Geraete-Details: ungueltige Notion-Datenquellen-ID") from None
        area_source, area_rows = read_rows(token, area_source, with_source=True)
        area_index = area_pages(areas, area_rows, area_source)
        source, rows = read_rows(token, source, with_source=True, property_schema=DETAIL_PROPERTIES)
        check_relation_target(token, source, area_source)
        actions, counts = plan_details(devices, config_entries, rows, source, area_index)
        print(f"Geraete-Details: {counts['mapped']} zugeordnete Geraete; {len(actions)} geplante Aktualisierungen.")
        for key, label in (
            ("manufacturer", "Hersteller abweichend"), ("model", "Modell abweichend"),
            ("area", "Bereich abweichend"), ("area_clear", "Bereich in HA nicht mehr zugewiesen (zu leeren)"),
            ("area_missing", "Ohne HA-Bereich"), ("tracker", "Reine Netzwerk-Tracker ohne Hardwareabgleich"),
            ("unknown_manufacturer", "Hersteller in HA nicht verfuegbar"),
            ("unknown_model", "Modell in HA nicht verfuegbar"),
        ):
            print(f"{label}: {counts[key]}")
        if mode == "dry_run":
            print("Geraete-Details-Dry-Run: keine Geraetedetails geschrieben.")
            return 0
        written = apply_details(token, source, actions)
        remaining, _ = plan_details(devices, config_entries,
                                    read_rows(token, source, property_schema=DETAIL_PROPERTIES),
                                    source, area_index)
        if remaining:
            raise ProbeError("Geraete-Details: Abgleich nach Schreiben nicht vollstaendig")
        print(f"Geraete-Details-Abgleich erfolgreich: {written} aktualisiert; {counts['mapped']} zugeordnete Geraete geprueft.")
        return 0
    except ProbeError as error:
        print(f"Geraete-Details fehlgeschlagen: {error}")
        return 1
    except Exception as error:
        print(f"Geraete-Details abgebrochen: {type(error).__name__}")
        return 1
