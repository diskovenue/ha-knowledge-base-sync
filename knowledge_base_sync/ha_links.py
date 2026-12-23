"""Generate Notion deep links from validated live HA registry identities."""
import ipaddress
import json
import re
import uuid
from collections import Counter
from urllib.parse import quote, urlsplit

from devices import DEVICE_PROPERTIES, compare_devices, device_id
from device_inventory import STATUS as DEVICE_STATUS, status_for
from device_integrations import integration_pages
from integrations import PROPERTIES as INTEGRATION_PROPERTIES, KEY, legacy_key
from rooms import (API_BASE, ProbeError, api_request, read_rows, registry_index,
                   retrieve_page, select_property, text_property, validated_page_id)

LINK = "HA-Link"
AREA_KEY = "HA-Bereich-ID"
AREA_FIELDS = {AREA_KEY: "rich_text", "Bereich": "title", LINK: "url"}
DEVICE_FIELDS = {**DEVICE_PROPERTIES, DEVICE_STATUS: "select", LINK: "url"}
INTEGRATION_FIELDS = {**INTEGRATION_PROPERTIES, LINK: "url"}
MAX_WRITES_PER_SCOPE = 60
MAX_TOTAL_WRITES = 120


def origin(value):
    """Allow an explicit HTTP(S) origin only, not credentials or URL parameters."""
    error = ProbeError("HA-Links: Basis-URL muss eine HTTP(S)-Adresse ohne Pfad oder Zugangsdaten sein")
    if (not isinstance(value, str) or not value or
            any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value) or
            any(c in value for c in ("?", "#", "\\"))):
        raise error
    try:
        p = urlsplit(value)
        if (p.scheme not in ("https", "http") or not p.hostname or p.username is not None
                or p.password is not None or p.path not in ("", "/")
                or p.netloc.endswith(":") or (p.port is not None and not 1 <= p.port <= 65535)):
            raise ValueError
        host = p.hostname
        if ":" in host:
            if "%" in host:
                raise ValueError
            ipaddress.IPv6Address(host)
        else:
            labels = host.removesuffix(".").split(".")
            if len(host) > 253 or not all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", s)
                                          for s in labels):
                raise ValueError
        # Reject malformed bracket/port representations not caught by urlsplit.
        expected = ("[" + host + "]" if ":" in host else host)
        if p.port is not None:
            expected += ":" + str(p.port)
        if p.netloc.lower() != expected.lower():
            raise ValueError
        return p.scheme + "://" + expected
    except (ValueError, UnicodeError):
        raise error from None


def snapshot(row, fields):
    props = row.get("properties")
    if not isinstance(props, dict):
        raise ProbeError("HA-Links: Notion-Zeile ohne Eigenschaften")
    result = {}
    for key, kind in fields.items():
        if kind == "url":
            p = props.get(key)
            if (not isinstance(p, dict) or p.get("type") != "url" or "url" not in p
                    or (p["url"] is not None and not isinstance(p["url"], str))):
                raise ProbeError("HA-Links: URL-Eigenschaft unvollstaendig")
            result[key] = p["url"]
        elif kind == "select":
            result[key] = select_property(props, key)
        else:
            result[key] = text_property(props, key, fields)
    return result


def segment(key):
    if not isinstance(key, str) or not key or key in (".", "..") or any(
            c in key for c in ("/", "\\", "?", "#", "%")) or any(c.isspace() or ord(c) < 32 for c in key):
        raise ProbeError("HA-Links: ungueltiger Registry-Pfad")
    return quote(key, safe="")


def plan_rows(rows, source, fields, desired):
    actions, seen = [], set()
    counts = Counter({k: 0 for k in ("mapped", "manual", "unchanged", "changed", "cleared", "linked")})
    for row in rows:
        page = validated_page_id(row, source)
        if page in seen:
            raise ProbeError("HA-Links: doppelte Notion-Seite")
        seen.add(page)
        before = snapshot(row, fields)
        managed, target = desired(before)
        if not managed:
            if before[LINK] is not None:
                raise ProbeError("HA-Links: Link ohne bestaetigte HA-Zuordnung")
            counts["manual"] += 1
            continue
        counts["mapped"] += 1
        counts["linked"] += target is not None
        if before[LINK] == target:
            counts["unchanged"] += 1
            continue
        counts["changed"] += 1
        counts["cleared"] += target is None
        actions.append((page, before, target))
    if (len(actions) > MAX_WRITES_PER_SCOPE
            or counts["cleared"] > min(5, max(2, (counts["mapped"] + 4) // 5))):
        raise ProbeError("HA-Links: Sicherheitslimit fuer Aenderungen erreicht")
    return actions, counts


def plan_areas(base, areas, rows, source):
    index = registry_index(areas, "area_id")
    if not index:
        raise ProbeError("HA-Links: leeres Bereichsregister")
    # Validate all live path components before planning.
    for key in index:
        segment(key)
    seen = set()

    def desired(before):
        key = before[AREA_KEY].strip()
        if not key:
            return False, None
        if key in seen:
            raise ProbeError("HA-Links: doppelte Bereichs-ID")
        seen.add(key)
        return True, base + "/config/areas/area/" + segment(key) if key in index else None

    result = plan_rows(rows, source, AREA_FIELDS, desired)
    if not set(index).issubset(seen):
        raise ProbeError("HA-Links: Bereichsregister in Notion unvollstaendig")
    return result


def plan_devices(base, devices, entries, rows, source):
    if not devices or compare_devices(devices, entries, rows)["duplicate_ids"]:
        raise ProbeError("HA-Links: leeres Geraeteregister oder mehrdeutige IDs")
    index = {device_id(d["id"]): d for d in devices}

    def desired(before):
        primary = before["HA-Geräte-ID"].strip()
        if not primary:
            if before[DEVICE_STATUS]:
                raise ProbeError("HA-Links: Geraetestatus ohne Geraete-ID")
            return False, None
        key = device_id(primary)
        aliases = sorted(device_id(v) for v in before["Weitere HA-Geräte-IDs"].splitlines() if v.strip())
        if before[DEVICE_STATUS] != status_for([key, *aliases], index):
            raise ProbeError("HA-Links: Geraetebestand zuerst abgleichen")
        chosen = next((v for v in [key, *aliases] if v in index), None)
        return True, base + "/config/devices/device/" + segment(chosen) if chosen else None

    return plan_rows(rows, source, DEVICE_FIELDS, desired)


def plan_integrations(base, entries, rows, source):
    pages = integration_pages(entries, rows, source)

    def desired(before):
        raw = before[KEY].strip()
        if not raw:
            return False, None
        key = legacy_key(raw)
        return True, base + "/config/integrations/integration/" + segment(key) if key in pages else None

    return plan_rows(rows, source, INTEGRATION_FIELDS, desired)


def apply(token, source, fields, actions):
    for page, before, target in actions:
        current = retrieve_page(token, page, property_schema=fields)
        if validated_page_id(current, source) != page or snapshot(current, fields) != before:
            raise ProbeError("HA-Links: Notion-Zeile zwischenzeitlich geaendert")
        body = {"properties": {LINK: {"url": target}}}
        result = api_request(token, API_BASE + "pages/" + str(uuid.UUID(page)),
                             "PATCH", json.dumps(body).encode("utf-8"))
        if validated_page_id(result, source) != page:
            raise ProbeError("HA-Links: unerwartete Seite geschrieben")
    return len(actions)


def sync_ha_links(areas, devices, entries):
    try:
        with open("/data/options.json", encoding="utf-8") as handle:
            options = json.load(handle)
        raw_base = options.get("home_assistant_base_url") or ""
        if not raw_base:
            print("HA-Links: Basis-URL nicht konfiguriert.")
            return 0
        base = origin(raw_base)
        mode = options.get("notion_ha_links_mode", "dry_run")
        if mode not in ("dry_run", "apply"):
            raise ProbeError("HA-Links: ungueltiger Modus")
        token = (options.get("notion_token") or "").strip()
        if not token:
            raise ProbeError("HA-Links: Notion-Token fehlt")
        scopes = (
            ("Bereiche", "notion_areas_data_source_id", AREA_FIELDS, lambda rows, source: plan_areas(base, areas, rows, source)),
            ("Geraete", "notion_devices_data_source_id", DEVICE_FIELDS, lambda rows, source: plan_devices(base, devices, entries, rows, source)),
            ("Integrationen", "notion_integrations_data_source_id", INTEGRATION_FIELDS, lambda rows, source: plan_integrations(base, entries, rows, source)),
        )
        plans = []
        sources = set()
        for label, option, fields, planner in scopes:
            source = (options.get(option) or "").strip()
            if not source:
                continue
            source, rows = read_rows(token, str(uuid.UUID(source)), with_source=True, property_schema=fields)
            if source in sources:
                raise ProbeError("HA-Links: Datenquellen nicht eindeutig")
            sources.add(source)
            actions, counts = planner(rows, source)
            plans.append((source, fields, planner, actions))
            print(f"HA-Links - {label}: {counts['linked']} aktuelle Links; "
                  f"{counts['changed']} Aenderungen (davon {counts['cleared']} entfallend); "
                  f"{counts['unchanged']} unveraendert; {counts['manual']} Alt-/Handeintraege ausgelassen.")
        if not plans:
            raise ProbeError("HA-Links: keine Notion-Datenquelle konfiguriert")
        if sum(len(p[3]) for p in plans) > MAX_TOTAL_WRITES:
            raise ProbeError("HA-Links: Sicherheitslimit fuer Gesamtplan erreicht")
        if mode == "dry_run":
            print("HA-Links-Dry-Run: keine Links geschrieben.")
            return 0
        # All scopes must pass preflight before writing.
        written = sum(apply(token, source, fields, actions) for source, fields, _, actions in plans)
        for source, fields, planner, _ in plans:
            remaining, _ = planner(read_rows(token, source, property_schema=fields), source)
            if remaining:
                raise ProbeError("HA-Links: Abgleich nach Schreiben nicht vollstaendig")
        print(f"HA-Links-Abgleich erfolgreich: {written} Links aktualisiert.")
        return 0
    except ProbeError as error:
        print(f"HA-Links fehlgeschlagen: {error}")
        return 1
    except Exception as error:
        print(f"HA-Links abgebrochen: {type(error).__name__}")
        return 1
