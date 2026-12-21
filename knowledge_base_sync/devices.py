"""Read-only inventory audit. Match only explicit IDs; never merge/create by name."""
import json
import uuid
from collections import Counter
from rooms import ProbeError, read_rows, text_property

DEVICE_PROPERTIES = {
    "HA-Geräte-ID": "rich_text",
    "Weitere HA-Geräte-IDs": "rich_text",
    "HA-Name": "rich_text",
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
        if not isinstance(live_name, str) or not live_name:
            counts["name_unavailable"] += 1
        else:
            counts["name_same" if name == live_name else "name_changed"] += 1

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


def compare_devices_with_notion(devices, config_entries):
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
        rows = read_rows(token, source, property_schema=DEVICE_PROPERTIES)
        counts = compare_devices(devices, config_entries, rows)
        print(f"Geraete-Dry-Run: {len(rows)} Inventareintraege; {counts['mapped_rows']} mit primaerer HA-ID.")
        for key, label in (
            ("mapped_registrations", "Zugeordnete HA-Registrierungen"),
            ("name_same", "Primaernamen identisch"),
            ("name_changed", "Primaernamen abweichend"),
            ("name_unavailable", "Primaernamen nicht verfuegbar"),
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
        print("Geraete-Dry-Run: keine Inventardaten geschrieben.")
        return int(bool(counts["duplicate_ids"]))
    except ProbeError as error:
        print(f"Geraete-Dry-Run fehlgeschlagen: {error}")
        return 1
    except Exception as error:
        print(f"Geraete-Dry-Run abgebrochen: {type(error).__name__}")
        return 1
