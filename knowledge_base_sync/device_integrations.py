"""Reconcile confirmed device-to-integration registry relationships in Notion."""
import json
import uuid
from collections import Counter
from devices import DEVICE_PROPERTIES, compare_devices, device_id
from device_inventory import STATUS as DEVICE_STATUS, status_for
from integrations import (PROPERTIES as INTEGRATION_PROPERTIES, STATUS as INTEGRATION_STATUS,
                          ABSENT, KEY, group_status, legacy_key, snapshot as integration_snapshot)
from rooms import (API_BASE, ProbeError, api_request, notion_request, read_rows,
                   retrieve_page, select_property, text_property, validated_page_id)

RELATION = "HA-Integrationen"
REVERSE = "HA-Geräte"
PROPERTIES = {**DEVICE_PROPERTIES, DEVICE_STATUS: "select", RELATION: "relation"}
MAX_WRITES = 60
MAX_REMOVAL_ROWS = 10


def relation_ids(props):
    prop = props.get(RELATION)
    if (not isinstance(prop, dict) or prop.get("type") != "relation"
            or prop.get("has_more") is not False or not isinstance(prop.get("relation"), list)):
        raise ProbeError("Geraete-Integrationen: Relation fehlt oder ist unvollstaendig")
    try:
        ids = tuple(sorted(str(uuid.UUID(item["id"])) for item in prop["relation"]))
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ProbeError("Geraete-Integrationen: ungueltige Relations-ID") from None
    if len(set(ids)) != len(ids):
        raise ProbeError("Geraete-Integrationen: doppelte Relations-ID")
    return ids


def snapshot(row):
    props = row.get("properties")
    if not isinstance(props, dict):
        raise ProbeError("Geraete-Integrationen: Notion-Zeile ohne Eigenschaften")
    return {**{name: text_property(props, name, PROPERTIES) for name in DEVICE_PROPERTIES},
            DEVICE_STATUS: select_property(props, DEVICE_STATUS), RELATION: relation_ids(props)}


def integration_pages(config_entries, rows, source):
    live = group_status(config_entries)
    mapped, seen = {}, set()
    for row in rows:
        old = integration_snapshot(row)
        page = validated_page_id(row, source)
        raw = old[KEY].strip()
        if not raw:
            if old[INTEGRATION_STATUS]:
                raise ProbeError("Geraete-Integrationen: Status ohne Integrationsdomain")
            continue
        key = legacy_key(raw)
        if key in seen:
            raise ProbeError("Geraete-Integrationen: doppelte Integrationsdomain")
        seen.add(key)
        if old[INTEGRATION_STATUS] != live.get(key, ABSENT):
            raise ProbeError("Geraete-Integrationen: Integrationsregister zuerst abgleichen")
        if key in live:
            mapped[key] = page
    if set(mapped) != set(live):
        raise ProbeError("Geraete-Integrationen: Integrationsregister in Notion unvollstaendig")
    return mapped


def check_relation_schema(token, device_source, integration_source):
    device = notion_request(token, device_source)
    integration = notion_request(token, integration_source)
    try:
        a = device["properties"][RELATION]
        b = integration["properties"][REVERSE]
        for prop, other, target, other_name in (
                (a, b, integration_source, REVERSE), (b, a, device_source, RELATION)):
            rel = prop["relation"]
            dual = rel["dual_property"]
            if (prop["type"] != "relation" or uuid.UUID(rel["data_source_id"]) != uuid.UUID(target)
                    or rel["type"] != "dual_property"
                    or dual["synced_property_id"] != other["id"]
                    or dual["synced_property_name"] != other_name):
                raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ProbeError("Geraete-Integrationen: falsche oder nicht gegenseitige Notion-Relation") from None


def plan(devices, entries, rows, source, integration_index):
    # Reject malformed or duplicate config entries and device IDs before touching Notion.
    live = group_status(entries)
    if set(live) != set(integration_index):
        raise ProbeError("Geraete-Integrationen: nicht alle Domains verknuepfbar")
    if not devices or compare_devices(devices, entries, rows)["duplicate_ids"]:
        raise ProbeError("Geraete-Integrationen: leeres Register oder mehrdeutige Geraete-IDs")
    index = {device_id(d["id"]): d for d in devices}
    config = {e["entry_id"]: e for e in entries}
    actions = []
    counts = Counter({k: 0 for k in ("mapped", "manual", "unchanged", "changed",
                    "added_links", "removed_links", "removal_rows", "multi",
                    "empty", "missing", "partial", "ignored_links", "total_links")})
    for row in rows:
        before = snapshot(row)
        page = validated_page_id(row, source)
        primary = before["HA-Geräte-ID"].strip()
        if not primary:
            if before[DEVICE_STATUS] or before[RELATION]:
                raise ProbeError("Geraete-Integrationen: automatische Zuordnung ohne Geraete-ID")
            counts["manual"] += 1
            continue
        keys = [device_id(primary)] + [device_id(v) for v in before["Weitere HA-Geräte-IDs"].splitlines() if v.strip()]
        # A stale inventory status is not permission to clear or add relationships.
        expected = status_for(keys, index)
        if before[DEVICE_STATUS] != expected:
            raise ProbeError("Geraete-Integrationen: Geraetebestand zuerst abgleichen")
        counts["mapped"] += 1
        present = [index[k] for k in keys if k in index]
        counts["missing"] += not present
        counts["partial"] += 0 < len(present) < len(keys)
        domains = set()
        for d in present:
            linked = d.get("config_entries")
            if not isinstance(linked, list) or any(
                    not isinstance(key, str) or key not in config for key in linked):
                raise ProbeError("Geraete-Integrationen: unvollstaendige HA-Integrationszuordnung")
            for key in linked:
                entry = config[key]
                if entry["source"] == "ignore":
                    counts["ignored_links"] += 1
                    continue
                domains.add(entry["domain"])
        desired = tuple(sorted(integration_index[k] for k in domains))
        if len(desired) > 25:
            raise ProbeError("Geraete-Integrationen: zu viele Relationen fuer sichere Seitenabfrage")
        counts["total_links"] += len(desired)
        counts["multi"] += len(desired) > 1
        counts["empty"] += not desired
        old = set(before[RELATION])
        new = set(desired)
        if old == new:
            counts["unchanged"] += 1
            continue
        counts["changed"] += 1
        counts["added_links"] += len(new - old)
        counts["removed_links"] += len(old - new)
        counts["removal_rows"] += bool(old - new)
        actions.append((page, before, desired))
    if len(actions) > MAX_WRITES:
        raise ProbeError("Geraete-Integrationen: Sicherheitslimit fuer Aenderungen erreicht")
    if counts["removal_rows"] > min(MAX_REMOVAL_ROWS, max(2, (counts["mapped"] + 3) // 4)):
        raise ProbeError("Geraete-Integrationen: zu viele entfallende Beziehungen; Sicherheitsstopp")
    return actions, counts


def apply(token, source, actions):
    for page, before, desired in actions:
        current = retrieve_page(token, page, property_schema=PROPERTIES)
        if validated_page_id(current, source) != page or snapshot(current) != before:
            raise ProbeError("Geraete-Integrationen: Geraetezeile zwischenzeitlich geaendert")
        body = {"properties": {RELATION: {"relation": [{"id": v} for v in desired]}}}
        result = api_request(token, API_BASE + "pages/" + str(uuid.UUID(page)),
                             "PATCH", json.dumps(body).encode("utf-8"))
        if validated_page_id(result, source) != page:
            raise ProbeError("Geraete-Integrationen: unerwartete Seite geschrieben")
    return len(actions)


def sync_device_integrations(devices, entries):
    try:
        with open("/data/options.json", encoding="utf-8") as handle:
            options = json.load(handle)
        source = (options.get("notion_devices_data_source_id") or "").strip()
        integration_source = (options.get("notion_integrations_data_source_id") or "").strip()
        if not source or not integration_source:
            print("Geraete-Integrationen: nicht konfiguriert.")
            return 0
        token = (options.get("notion_token") or "").strip()
        if not token:
            raise ProbeError("Notion-Token fehlt")
        mode = options.get("notion_device_integrations_mode", "dry_run")
        if mode not in ("dry_run", "apply"):
            raise ProbeError("Geraete-Integrationen: ungueltiger Abgleichsmodus")
        source, rows = read_rows(token, str(uuid.UUID(source)), with_source=True, property_schema=PROPERTIES)
        integration_source, integration_rows = read_rows(token, str(uuid.UUID(integration_source)),
                with_source=True, property_schema=INTEGRATION_PROPERTIES)
        check_relation_schema(token, source, integration_source)
        pages = integration_pages(entries, integration_rows, integration_source)
        actions, counts = plan(devices, entries, rows, source, pages)
        for key, label in (("mapped", "Zugeordnete Geraete"),
                           ("manual", "Alt-/Handeintraege (ausgelassen)"),
                           ("changed", "Geplante Aktualisierungen"),
                           ("added_links", "Neue Beziehungen"),
                           ("removed_links", "Entfallende Beziehungen"),
                           ("multi", "Geraete mit mehreren Integrationen"),
                           ("empty", "Ohne registrierte Integrationsbeziehung"),
                           ("partial", "Teilweise registrierte Geraete"),
                           ("missing", "Nicht mehr registrierte Geraete"),
                           ("ignored_links", "Ignorierte Entdeckungszuordnungen"),
                           ("unchanged", "Identisch")):
            print(f"Geraete-Integrationen - {label}: {counts[key]}")
        if mode == "dry_run":
            print("Geraete-Integrationen-Dry-Run: keine Beziehungen geschrieben.")
            return 0
        # Re-read the integration index just before writing, preventing stale target IDs.
        fresh = integration_pages(entries, read_rows(token, integration_source,
                                    property_schema=INTEGRATION_PROPERTIES), integration_source)
        if fresh != pages:
            raise ProbeError("Geraete-Integrationen: Integrationsseiten zwischenzeitlich geaendert")
        written = apply(token, source, actions)
        fresh = integration_pages(entries, read_rows(token, integration_source,
                                    property_schema=INTEGRATION_PROPERTIES), integration_source)
        remaining, after = plan(devices, entries, read_rows(token, source, property_schema=PROPERTIES), source, fresh)
        if remaining:
            raise ProbeError("Geraete-Integrationen: Abgleich nach Schreiben nicht vollstaendig")
        print(f"Geraete-Integrationen-Abgleich erfolgreich: {written} Geraete aktualisiert; "
              f"{after['mapped']} Geraete und {after['total_links']} Beziehungen geprueft.")
        return 0
    except ProbeError as error:
        print(f"Geraete-Integrationen fehlgeschlagen: {error}")
        return 1
    except Exception as error:
        print(f"Geraete-Integrationen abgebrochen: {type(error).__name__}")
        return 1
