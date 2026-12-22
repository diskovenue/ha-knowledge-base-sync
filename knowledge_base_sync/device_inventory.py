"""Reconcile HA registration membership without guessing physical identity or deleting pages."""
import json
import math
import unicodedata
import uuid
from collections import Counter

from devices import compare_devices, device_id
from device_details import DETAIL_PROPERTIES, detail_snapshot, area_pages, check_relation_target
from rooms import (API_BASE, ProbeError, api_request, notion_request, read_rows,
                   retrieve_page, select_property, text_value, validated_page_id)

STATUS = "HA-Registrierung"
STOCK_PROPERTIES = {**DETAIL_PROPERTIES, STATUS: "select"}
REGISTERED = "Registriert"
PARTIAL = "Teilweise registriert"
DISABLED = "Deaktiviert"
MISSING = "Nicht mehr registriert"
STATES = {REGISTERED, PARTIAL, DISABLED, MISSING}
MAX_STATUS_WRITES = 60
MAX_INSERTS = 10
MAX_MISSING_CHANGES = 5


def snapshot(row):
    return {**detail_snapshot(row), STATUS: select_property(row["properties"], STATUS)}


def norm(value):
    if not isinstance(value, str):
        return ""
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def live_fields(entry, area_index):
    name = entry.get("name_by_user") or entry.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ProbeError("Geraetebestand: HA-Name fehlt")
    if "area_id" not in entry:
        raise ProbeError("Geraetebestand: HA-Bereichszuordnung fehlt")
    key = entry["area_id"]
    if key is not None and (not isinstance(key, str) or key not in area_index):
        raise ProbeError("Geraetebestand: unbekannter HA-Bereich")
    fields = {"HA-Name": name, "Gerät": name, "Bereich": (area_index[key],) if key else ()}
    for field, attr in (("Hersteller", "manufacturer"), ("Modell", "model")):
        value = entry.get(attr)
        if value is not None and (not isinstance(value, str) or (value and not value.strip())):
            raise ProbeError("Geraetebestand: ungueltiges HA-Hardwarefeld")
        fields[field] = value or ""
    return fields


def status_for(keys, index):
    present = [index[k] for k in keys if k in index]
    if not present:
        return MISSING
    if len(present) < len(keys):
        return PARTIAL
    if all(e.get("disabled_by") for e in present):
        return DISABLED
    return REGISTERED


def domain_set(entry, domains):
    linked = entry.get("config_entries")
    if (not isinstance(linked, list) or not linked
            or any(not isinstance(k, str) or k not in domains for k in linked)):
        return set()
    return {domains[k] for k in linked}


def candidate_reason(entry, domains):
    if entry.get("entry_type") == "service":
        return "services"
    if entry.get("disabled_by"):
        return "disabled"
    ds = domain_set(entry, domains)
    if not ds or entry.get("entry_type") not in (None, ""):
        return "unclassified"
    if ds == {"fritz"} and entry.get("model") == "FRITZ!Box Tracked device":
        return "network_only"
    # Hue room groups are logical even if their registry entry lacks a service flag.
    if ds == {"hue"} and norm(entry.get("model")) in {"room", "zone"}:
        return "services"
    name = entry.get("name_by_user") or entry.get("name")
    if not isinstance(name, str) or not name.strip():
        return "unclassified"
    return "candidate"


def same_model(a, b):
    return bool(norm(a["Modell"]) and norm(a["Modell"]) == norm(b["Modell"]))


def compatible_maker(a, b):
    return not norm(a["Hersteller"]) or not norm(b["Hersteller"]) or norm(a["Hersteller"]) == norm(b["Hersteller"])


def areas_compatible(a, b):
    return not a["Bereich"] or not b["Bereich"] or a["Bereich"] == b["Bereich"]


def legacy_collision(a, b):
    # A name collision is a reason to NOT create; it is not proof of identity.
    names = {norm(b["HA-Name"]), norm(b["Gerät"])} - {""}
    return norm(a["HA-Name"]) in names or (
        same_model(a, b) and compatible_maker(a, b) and areas_compatible(a, b))


def strong_legacy_match(a, b):
    # Only an explicitly recorded HA name plus exact hardware and area evidence,
    # never the generic inventory title alone. Require unique candidates/rows.
    return (bool(b["HA-Name"]) and a["HA-Name"] == b["HA-Name"]
            and same_model(a, b) and a["Bereich"] == b["Bereich"]
            and bool(norm(a["Hersteller"]))
            and (not norm(b["Hersteller"]) or norm(a["Hersteller"]) == norm(b["Hersteller"])))


def cross_domain_possible_duplicate(a, b, da, db):
    return (bool(da and db and da.isdisjoint(db)) and areas_compatible(a, b)
            and compatible_maker(a, b) and (
                same_model(a, b) or
                (norm(a["HA-Name"]) == norm(b["HA-Name"]) and
                 (not norm(a["Modell"]) or not norm(b["Modell"])))))


def properties_for_new(key, fields):
    return {
        "HA-Geräte-ID": text_value("rich_text", key),
        "Weitere HA-Geräte-IDs": text_value("rich_text", ""),
        **{field: text_value(STOCK_PROPERTIES[field], fields[field])
           for field in ("HA-Name", "Gerät", "Hersteller", "Modell")},
        "Bereich": {"relation": [{"id": v} for v in fields["Bereich"]]},
        STATUS: {"select": {"name": REGISTERED}},
    }


def plan_inventory(devices, config_entries, rows, source, area_index):
    audit = compare_devices(devices, config_entries, rows)
    if audit["duplicate_ids"]:
        raise ProbeError("Geraetebestand: mehrdeutige HA-IDs")
    if not devices or not config_entries:
        raise ProbeError("Geraetebestand: leeres HA-Register")
    index = {device_id(e["id"]): e for e in devices}
    domains = {v["entry_id"]: v["domain"] for v in config_entries}
    claims, mapped, legacy = set(), [], []
    counts = Counter({k: 0 for k in ("mapped", "manual", "status", "missing_changes",
        "registered", "partial", "missing", "deactivated", "services", "disabled",
        "unclassified", "network_only", "create", "link", "ambiguous")})
    actions = []
    for row in rows:
        old = snapshot(row)
        page = validated_page_id(row, source)
        primary = old["HA-Geräte-ID"].strip()
        if not primary:
            counts["manual"] += 1
            legacy.append((page, old))
            continue
        keys = [device_id(primary)] + [device_id(v) for v in old["Weitere HA-Geräte-IDs"].splitlines() if v.strip()]
        claims.update(keys)
        counts["mapped"] += 1
        desired = status_for(keys, index)
        counts[{REGISTERED: "registered", PARTIAL: "partial", MISSING: "missing", DISABLED: "deactivated"}[desired]] += 1
        if old[STATUS] != desired:
            counts["status"] += 1
            if desired in (PARTIAL, MISSING):
                counts["missing_changes"] += 1
            actions.append(("status", page, old, {STATUS: {"select": {"name": desired}}}))
        # A missing primary with a surviving alias is still an existing device;
        # use its saved name/model/area conservatively for duplicate checks.
        if desired != MISSING:
            live_ds = set().union(*(domain_set(index[k], domains) for k in keys if k in index))
            mapped.append((old, live_ds))

    if counts["missing_changes"] > min(MAX_MISSING_CHANGES, max(1, math.ceil(counts["mapped"] * 0.2))):
        raise ProbeError("Geraetebestand: zu viele neue fehlende Registrierungen; Sicherheitsstopp")
    if counts["status"] > MAX_STATUS_WRITES:
        raise ProbeError("Geraetebestand: Sicherheitslimit fuer Statusaenderungen erreicht")

    candidates = []
    for key, entry in sorted(index.items()):
        if key in claims:
            continue
        reason = candidate_reason(entry, domains)
        if reason != "candidate":
            counts[reason] += 1
            continue
        candidates.append((key, live_fields(entry, area_index), domain_set(entry, domains)))

    collisions = {key: [(page, old) for page, old in legacy if legacy_collision(fields, old)]
                  for key, fields, _ in candidates}
    for key, fields, ds in candidates:
        # Distinct IDs from the same integration can legitimately share name,
        # model and room. Only flag suspicious cross-integration duplicates.
        if (any(cross_domain_possible_duplicate(fields, old, ds, old_ds) for old, old_ds in mapped)
                or any(other != key and cross_domain_possible_duplicate(fields, f, ds, d)
                       for other, f, d in candidates)):
            counts["ambiguous"] += 1
            continue
        hits = collisions[key]
        if hits:
            if (len(hits) == 1 and strong_legacy_match(fields, hits[0][1])
                    and sum(any(p == hits[0][0] for p, _ in others)
                            for others in collisions.values()) == 1
                    and not any(legacy_collision(fields, old) for old, _ in mapped)):
                page, old = hits[0]
                # Attach only the stable ID and registration status. Leave
                # existing notes/fields untouched; name/details modes reconcile.
                actions.append(("link", page, old, {
                    "HA-Geräte-ID": text_value("rich_text", key),
                    STATUS: {"select": {"name": REGISTERED}},
                }))
                counts["link"] += 1
            else:
                counts["ambiguous"] += 1
            continue
        actions.append(("create", None, None, properties_for_new(key, fields)))
        counts["create"] += 1

    if counts["create"] + counts["link"] > MAX_INSERTS:
        raise ProbeError("Geraetebestand: Sicherheitslimit fuer neue Zuordnungen erreicht")
    # Keep one plan deterministic and prevalidated even when a write has not run.
    return actions, counts


def check_status_schema(token, source):
    metadata = notion_request(token, source)
    try:
        options = metadata["properties"][STATUS]["select"]["options"]
        if not isinstance(options, list) or not STATES.issubset({o["name"] for o in options}):
            raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ProbeError("Geraetebestand: Auswahleigenschaft HA-Registrierung fehlt oder ist unvollstaendig") from None


def write_action(token, source, action):
    operation, page, before, properties = action
    keys = set(properties)
    if operation == "create" and page is None and before is None and keys == set(STOCK_PROPERTIES):
        url, method = API_BASE + "pages", "POST"
        body = {"parent": {"type": "data_source_id", "data_source_id": str(uuid.UUID(source))},
                "properties": properties}
    elif operation in ("status", "link") and page and before is not None and keys == (
            {STATUS} if operation == "status" else {STATUS, "HA-Geräte-ID"}):
        current = retrieve_page(token, page, property_schema=STOCK_PROPERTIES)
        if validated_page_id(current, source) != page or snapshot(current) != before:
            raise ProbeError("Geraetebestand: Notion-Zeile zwischenzeitlich geaendert")
        url, method = API_BASE + "pages/" + str(uuid.UUID(page)), "PATCH"
        body = {"properties": properties}
    else:
        raise ProbeError("Geraetebestand: ungueltige Schreiboperation")
    result = api_request(token, url, method, json.dumps(body).encode("utf-8"))
    actual = validated_page_id(result, source)
    if page and actual != page:
        raise ProbeError("Geraetebestand: unerwartete Seite geschrieben")


def apply_inventory(token, source, actions, devices, config_entries, area_index):
    written = Counter()
    for action in actions:
        if action[0] in ("create", "link"):
            # Replan immediately before adding/claiming an ID. A previous POST
            # may have succeeded despite a timeout, or a concurrent edit may
            # have introduced a collision. Never automatically repeat POST.
            fresh, _ = plan_inventory(devices, config_entries,
                read_rows(token, source, property_schema=STOCK_PROPERTIES), source, area_index)
            if action not in fresh:
                raise ProbeError("Geraetebestand: neue Zuordnung zwischenzeitlich geaendert")
        write_action(token, source, action)
        written[action[0]] += 1
    return written


def sync_inventory(devices, config_entries, areas):
    """Return (exit status, whether membership was verified in apply mode)."""
    try:
        with open("/data/options.json", encoding="utf-8") as handle:
            options = json.load(handle)
        source = (options.get("notion_devices_data_source_id") or "").strip()
        area_source = (options.get("notion_areas_data_source_id") or "").strip()
        token = (options.get("notion_token") or "").strip()
        if not source or not area_source:
            print("Geraetebestand: nicht konfiguriert.")
            return 0, False
        mode = options.get("notion_device_inventory_mode", "dry_run")
        if mode not in ("dry_run", "apply"):
            raise ProbeError("Geraetebestand: ungueltiger Abgleichsmodus")
        if not token:
            raise ProbeError("Notion-Token fehlt")
        source, area_source = str(uuid.UUID(source)), str(uuid.UUID(area_source))
        area_source, area_rows = read_rows(token, area_source, with_source=True)
        area_index = area_pages(areas, area_rows, area_source)
        source, rows = read_rows(token, source, with_source=True, property_schema=STOCK_PROPERTIES)
        check_relation_target(token, source, area_source)
        check_status_schema(token, source)
        actions, counts = plan_inventory(devices, config_entries, rows, source, area_index)
        print(f"Geraetebestand: {counts['mapped']} zugeordnete Inventareintraege; {counts['manual']} Alt-/Handeintraege.")
        for key, label in (
            ("create", "Neue Geraeteeintraege"), ("link", "Eindeutig belegte Altzuordnungen"),
            ("status", "Statusaenderungen"), ("registered", "Registriert"),
            ("partial", "Teilweise registriert"), ("missing", "Nicht mehr registriert"),
            ("deactivated", "Deaktivierte zugeordnete Eintraege"),
            ("ambiguous", "Mehrdeutige neue Zuordnungen (unveraendert)"),
            ("network_only", "Reine Netzwerk-Tracker (ausgelassen)"),
            ("services", "Logische Dienste (ausgelassen)"), ("disabled", "Deaktivierte unzugeordnete Registrierungen (ausgelassen)"),
            ("unclassified", "Nicht klassifizierbare Registrierungen (ausgelassen)"),
        ):
            print(f"{label}: {counts[key]}")
        if mode == "dry_run":
            print("Geraetebestand-Dry-Run: keine Geraeteeintraege geschrieben.")
            return 0, False
        written = apply_inventory(token, source, actions, devices, config_entries, area_index)
        remaining, after = plan_inventory(devices, config_entries,
            read_rows(token, source, property_schema=STOCK_PROPERTIES), source, area_index)
        if remaining:
            raise ProbeError("Geraetebestand: Abgleich nach Schreiben nicht vollstaendig")
        print(f"Geraetebestand-Abgleich erfolgreich: {written['create']} neu, {written['link']} zugeordnet, "
              f"{written['status']} Status aktualisiert; {after['mapped']} zugeordnete Eintraege geprueft.")
        if after["ambiguous"] or after["unclassified"]:
            print("Hinweis: mehrdeutige oder nicht klassifizierbare Registrierungen bleiben ausserhalb des automatischen Bestands.")
        return 0, True
    except ProbeError as error:
        print(f"Geraetebestand fehlgeschlagen: {error}")
        return 1, False
    except Exception as error:
        print(f"Geraetebestand abgebrochen: {type(error).__name__}")
        return 1, False
