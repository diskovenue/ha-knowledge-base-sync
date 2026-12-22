"""ID-based device name synchronization; never merge/create/delete inventory rows."""
import json
import uuid
from collections import Counter
from rooms import (API_BASE, MAX_WRITES, ProbeError, api_request, read_rows,
                   retrieve_page, text_property, text_value, validated_page_id)

DEVICE_PROPERTIES = {
    "HA-Geräte-ID": "rich_text",
    "Weitere HA-Geräte-IDs": "rich_text",
    "HA-Name": "rich_text",
    "Gerät": "title",
}


def device_id(value):
    if not isinstance(value, str) or not value.strip():
        raise ProbeError("Ungueltige Geraete-ID")
    try:
        return uuid.UUID(value.strip()).hex
    except (ValueError, AttributeError):
        raise ProbeError("Ungueltige Geraete-ID") from None


def compare_devices(devices, config_entries, rows):
    index = {}
    for entry in devices:
        if not isinstance(entry, dict):
            raise ProbeError("Ungueltiger HA-Geraeteeintrag")
        key = device_id(entry.get("id"))
        if key in index:
            raise ProbeError("Doppelte HA-Geraete-ID")
        index[key] = entry
    domains = {}
    for entry in config_entries:
        if not isinstance(entry, dict):
            raise ProbeError("Ungueltiger HA-Integrationseintrag")
        key, domain = entry.get("entry_id"), entry.get("domain")
        if not isinstance(key, str) or not isinstance(domain, str) or not key or not domain or key in domains:
            raise ProbeError("Ungueltige oder doppelte HA-Integrations-ID")
        domains[key] = domain

    counts = Counter({key: 0 for key in (
        "mapped_rows", "name_same", "name_changed", "name_unavailable",
        "title_changed", "rows_needing_update",
        "manual_rows", "primary_missing", "secondary_missing",
        "mapped_registrations", "duplicate_ids", "network_only", "services",
        "disabled", "unclassified", "candidates")})
    claims = Counter()
    for row in rows:
        props = row.get("properties")
        if not isinstance(props, dict):
            raise ProbeError("Notion-Geraet ohne Eigenschaften")
        raw = text_property(props, "HA-Geräte-ID", DEVICE_PROPERTIES).strip()
        aliases = text_property(props, "Weitere HA-Geräte-IDs", DEVICE_PROPERTIES)
        name = text_property(props, "HA-Name", DEVICE_PROPERTIES)
        title = text_property(props, "Gerät", DEVICE_PROPERTIES)
        secondary = [device_id(v) for v in aliases.splitlines() if v.strip()]
        if not raw:
            if secondary:
                raise ProbeError("Zusaetzliche IDs ohne primaere Geraete-ID")
            counts["manual_rows"] += 1
            continue
        key = device_id(raw)
        claims.update([key, *secondary])
        counts["mapped_rows"] += 1
        counts["secondary_missing"] += sum(k not in index for k in secondary)
        if key not in index:
            counts["primary_missing"] += 1
            continue
        entry = index[key]
        live_name = entry.get("name_by_user") or entry.get("name")
        if not isinstance(live_name, str) or not live_name.strip():
            counts["name_unavailable"] += 1
        else:
            counts["name_same" if name == live_name else "name_changed"] += 1
            counts["title_changed"] += title != live_name
            counts["rows_needing_update"] += (name != live_name or title != live_name)

    counts["duplicate_ids"] = sum(n > 1 for n in claims.values())
    counts["mapped_registrations"] = len(index.keys() & claims.keys())
    # Unmatched registry entries are never assumed to represent new physical
    # equipment. The buckets are mutually exclusive and only diagnostic.
    for key, entry in index.items():
        if key in claims:
            continue
        linked = entry.get("config_entries")
        if entry.get("entry_type") == "service":
            counts["services"] += 1
        elif entry.get("disabled_by"):
            counts["disabled"] += 1
        elif (not isinstance(linked, list) or not linked
              or any(not isinstance(v, str) or v not in domains for v in linked)):
            counts["unclassified"] += 1
        elif {domains[v] for v in linked} == {"fritz"} and entry.get("model") == "FRITZ!Box Tracked device":
            counts["network_only"] += 1
        else:
            counts["candidates"] += 1
    return counts


def device_snapshot(row):
    props = row.get("properties")
    if not isinstance(props, dict):
        raise ProbeError("Notion-Geraet ohne Eigenschaften")
    return {name: text_property(props, name, DEVICE_PROPERTIES)
            for name in DEVICE_PROPERTIES}


def plan_device_names(devices, config_entries, rows, source):
    """Validate the entire plan, preserving all properties except the two HA-owned names."""
    counts = compare_devices(devices, config_entries, rows)
    if counts["duplicate_ids"]:
        raise ProbeError("Geraete-Schreibabgleich gestoppt: mehrdeutige IDs")
    index = {device_id(d["id"]): d for d in devices}
    actions = []
    for row in rows:
        before = device_snapshot(row)
        if not before["HA-Geräte-ID"].strip():
            continue
        key = device_id(before["HA-Geräte-ID"])
        if key not in index:
            continue
        entry = index[key]
        live_name = entry.get("name_by_user") or entry.get("name")
        if not isinstance(live_name, str) or not live_name.strip():
            continue
        page_id = validated_page_id(row, source)
        changed = {field: text_value(DEVICE_PROPERTIES[field], live_name)
                   for field in ("HA-Name", "Gerät") if before[field] != live_name}
        if changed:
            actions.append((page_id, before, changed))
    if len(actions) > MAX_WRITES:
        raise ProbeError("Geraete-Schreibabgleich gestoppt: Sicherheitslimit erreicht")
    return actions


def apply_device_names(token, source, actions):
    for page_id, before, properties in actions:
        if not properties or not set(properties).issubset({"HA-Name", "Gerät"}):
            raise ProbeError("Ungueltige Geraete-Schreiboperation")
        current = retrieve_page(token, page_id, property_schema=DEVICE_PROPERTIES)
        if validated_page_id(current, source) != page_id or device_snapshot(current) != before:
            raise ProbeError("Geraete-Schreibabgleich gestoppt: Zeile zwischenzeitlich geaendert")
        url = API_BASE + "pages/" + str(uuid.UUID(page_id))
        result = api_request(token, url, "PATCH", json.dumps({"properties": properties}).encode("utf-8"))
        if validated_page_id(result, source) != page_id:
            raise ProbeError("Notion meldet eine unerwartete geaenderte Seite")
    return len(actions)


def compare_devices_with_notion(devices, config_entries, missing_managed=False):
    try:
        with open("/data/options.json", encoding="utf-8") as handle:
            options = json.load(handle)
        source = (options.get("notion_devices_data_source_id") or "").strip()
        token = (options.get("notion_token") or "").strip()
        if not source:
            print("Geraete-Dry-Run nicht konfiguriert.")
            return 0
        if not token:
            raise ProbeError("Notion-Token fehlt")
        try:
            source = str(uuid.UUID(source))
        except ValueError:
            raise ProbeError("Ungueltige Notion-Geraete-Datenquellen-ID") from None
        mode = options.get("notion_devices_sync_mode", "dry_run")
        if mode not in ("dry_run", "apply"):
            raise ProbeError("Ungueltiger Geraete-Abgleichsmodus")
        source, rows = read_rows(token, source, with_source=True, property_schema=DEVICE_PROPERTIES)
        counts = compare_devices(devices, config_entries, rows)
        print(f"Geraete-Dry-Run: {len(rows)} Inventareintraege; {counts['mapped_rows']} mit primaerer HA-ID.")
        for key, label in (
            ("mapped_registrations", "Zugeordnete HA-Registrierungen"),
            ("name_same", "Primaernamen identisch"),
            ("name_changed", "Primaernamen abweichend"),
            ("name_unavailable", "Primaernamen nicht verfuegbar"),
            ("title_changed", "Sichtbare Geraetenamen abweichend"),
            ("rows_needing_update", "Eintraege mit Namensaenderung"),
            ("manual_rows", "Manuelle Eintraege ohne HA-ID"),
            ("primary_missing", "Primaere HA-IDs nicht gefunden"),
            ("secondary_missing", "Weitere HA-IDs nicht gefunden"),
            ("duplicate_ids", "Mehrfach beanspruchte HA-IDs"),
            ("network_only", "Nicht zugeordnete reine FRITZ-Netzwerk-Tracker"),
            ("services", "Nicht zugeordnete logische Dienste"),
            ("disabled", "Nicht zugeordnete deaktivierte Registrierungen"),
            ("unclassified", "Nicht klassifizierbare Registrierungen"),
            ("candidates", "Weitere Registrierungen zur Pruefung"),
        ):
            print(f"{label}: {counts[key]}")
        actions = plan_device_names(devices, config_entries, rows, source)
        print(f"Geraete-Namensabgleich: {len(actions)} geplante Aktualisierungen.")
        if mode == "dry_run":
            print("Geraete-Dry-Run: keine Inventardaten geschrieben.")
            return 0
        written = apply_device_names(token, source, actions)
        after = compare_devices(devices, config_entries,
                                read_rows(token, source, property_schema=DEVICE_PROPERTIES))
        if after["rows_needing_update"] or after["duplicate_ids"]:
            raise ProbeError("Geraete-Namensabgleich nach Schreiben nicht vollstaendig")
        print(f"Geraete-Namensabgleich erfolgreich: {written} aktualisiert; "
              f"{after['mapped_rows'] - after['primary_missing'] - after['name_unavailable']} Namen abgeglichen.")
        if after["name_unavailable"] or ((after["primary_missing"] or after["secondary_missing"]) and not missing_managed):
            print("Hinweis: fehlende Registrierungen oder Namen bleiben unveraendert; Bestand nicht vollstaendig.")
            return 1
        return 0
    except ProbeError as error:
        print(f"Geraete-Abgleich fehlgeschlagen: {error}")
        return 1
    except Exception as error:
        print(f"Geraete-Abgleich abgebrochen: {type(error).__name__}")
        return 1
