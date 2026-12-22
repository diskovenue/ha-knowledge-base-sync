"""Synchronize config-entry presence/load status per integration domain, not per account."""
import json
import re
import uuid
from collections import Counter, defaultdict
from rooms import (API_BASE, ProbeError, api_request, notion_request, read_rows,
                   retrieve_page, select_property, text_property, text_value, validated_page_id)

STATUS = "HA-Ladestatus"
KEY = "HA-Domain"
TITLE = "Integration"
PROPERTIES = {KEY: "rich_text", TITLE: "title", STATUS: "select"}
LOADED, PARTIAL, NOT_LOADED, DISABLED, ABSENT = (
    "Geladen", "Teilweise geladen", "Nicht geladen", "Deaktiviert", "Nicht im Register")
STATES = {LOADED, PARTIAL, NOT_LOADED, DISABLED, ABSENT}
MAX_WRITES = 60
MAX_INSERTS = 20
DOMAIN = re.compile(r"[a-z0-9_]+")


def domain_key(value):
    if not isinstance(value, str) or not DOMAIN.fullmatch(value):
        raise ProbeError("Integrationen: ungueltige HA-Domain")
    return value


def group_status(entries):
    if not isinstance(entries, list) or not entries:
        raise ProbeError("Integrationen: leeres HA-Register")
    grouped = defaultdict(list)
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ProbeError("Integrationen: ungueltiger Registereintrag")
        key, domain = entry.get("entry_id"), domain_key(entry.get("domain"))
        source, state = entry.get("source"), entry.get("state")
        if (not isinstance(key, str) or not key or key in seen
                or not isinstance(source, str) or not source
                or not isinstance(state, str) or not state
                or "disabled_by" not in entry
                or (entry["disabled_by"] is not None and
                    (not isinstance(entry["disabled_by"], str) or not entry["disabled_by"]))):
            raise ProbeError("Integrationen: unvollstaendige oder doppelte HA-Eintraege")
        seen.add(key)
        # Ignored discoveries are not configured integrations.
        if source == "ignore":
            continue
        grouped[domain].append(DISABLED if entry["disabled_by"] is not None else
                               LOADED if state == "loaded" else NOT_LOADED)
    if not grouped:
        raise ProbeError("Integrationen: keine konfigurierten HA-Eintraege")
    return {key: (DISABLED if all(s == DISABLED for s in states) else
                  LOADED if all(s == LOADED for s in states) else
                  PARTIAL if LOADED in states else NOT_LOADED)
            for key, states in grouped.items()}


def snapshot(row):
    props = row.get("properties")
    if not isinstance(props, dict):
        raise ProbeError("Integrationen: Notion-Zeile ohne Eigenschaften")
    return {KEY: text_property(props, KEY, PROPERTIES),
            TITLE: text_property(props, TITLE, PROPERTIES),
            STATUS: select_property(props, STATUS)}


def legacy_key(raw):
    # Older Notion exports can contain escaped underscores. Normalize only
    # this known representation; do not infer domains from display names.
    return domain_key(raw.strip().replace("\\_", "_"))


def plan(entries, rows, source):
    live = group_status(entries)
    indexed, manual = {}, []
    actions = []
    counts = Counter({k: 0 for k in ("domains", "existing", "manual", "create",
                    "update", "absent", "new_absent", "ambiguous", "same")})
    counts["domains"] = len(live)
    for row in rows:
        old = snapshot(row)
        page = validated_page_id(row, source)
        raw = old[KEY]
        if not raw.strip():
            if old[STATUS]:
                raise ProbeError("Integrationen: automatisch bestaetigter Status ohne HA-Domain")
            manual.append(old[TITLE])
            continue
        key = legacy_key(raw)
        if key in indexed:
            raise ProbeError("Integrationen: doppelte HA-Domain in Notion")
        indexed[key] = (page, old)
    counts["existing"], counts["manual"] = len(indexed), len(manual)
    for key, (page, old) in sorted(indexed.items()):
        status = live.get(key, ABSENT)
        if status == ABSENT:
            counts["absent"] += 1
            if old[STATUS] != ABSENT:
                counts["new_absent"] += 1
        patch = {}
        if old[STATUS] != status:
            patch[STATUS] = {"select": {"name": status}}
        if key in live and old[KEY] != key:
            patch[KEY] = text_value("rich_text", key)
        if patch:
            actions.append(("update", page, old, patch))
            counts["update"] += 1
        else:
            counts["same"] += 1
    # A missing config entry is not proof of removal of YAML configuration.
    # Large newly absent batches are more likely a failed/incomplete read.
    if counts["new_absent"] > max(2, min(5, (len(indexed) + 4) // 5)):
        raise ProbeError("Integrationen: zu viele neue fehlende Domains; Sicherheitsstopp")
    for key, status in sorted(live.items()):
        if key in indexed:
            continue
        # A previous manual page cannot be claimed by name. A clear title
        # collision is skipped, rather than producing a misleading duplicate.
        label = lambda s: re.sub(r"[^a-z0-9]", "", s.casefold())
        if any(label(title) == label(key) for title in manual):
            counts["ambiguous"] += 1
            continue
        actions.append(("create", None, None, {
            KEY: text_value("rich_text", key),
            TITLE: text_value("title", key),
            STATUS: {"select": {"name": status}},
        }))
        counts["create"] += 1
    if len(actions) > MAX_WRITES or counts["create"] > MAX_INSERTS:
        raise ProbeError("Integrationen: Sicherheitslimit fuer Aenderungen erreicht")
    return actions, counts


def check_schema(token, source):
    metadata = notion_request(token, source)
    try:
        options = metadata["properties"][STATUS]["select"]["options"]
        if not isinstance(options, list) or not STATES.issubset({o["name"] for o in options}):
            raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ProbeError("Integrationen: HA-Ladestatus fehlt oder ist unvollstaendig") from None


def write_action(token, source, action):
    operation, page, before, properties = action
    keys = set(properties)
    if operation == "create" and page is None and before is None and keys == set(PROPERTIES):
        url, method = API_BASE + "pages", "POST"
        body = {"parent": {"type": "data_source_id", "data_source_id": str(uuid.UUID(source))},
                "properties": properties}
    elif operation == "update" and page and before and keys and keys <= {KEY, STATUS}:
        current = retrieve_page(token, page, property_schema=PROPERTIES)
        if validated_page_id(current, source) != page or snapshot(current) != before:
            raise ProbeError("Integrationen: Notion-Zeile zwischenzeitlich geaendert")
        url, method = API_BASE + "pages/" + str(uuid.UUID(page)), "PATCH"
        body = {"properties": properties}
    else:
        raise ProbeError("Integrationen: ungueltige Schreiboperation")
    result = api_request(token, url, method, json.dumps(body).encode("utf-8"))
    actual = validated_page_id(result, source)
    if page and actual != page:
        raise ProbeError("Integrationen: unerwartete Seite geschrieben")


def apply(token, source, entries, actions):
    written = Counter()
    for action in actions:
        if action[0] == "create":
            fresh, _ = plan(entries, read_rows(token, source, property_schema=PROPERTIES), source)
            if action not in fresh:
                raise ProbeError("Integrationen: neuer Eintrag zwischenzeitlich geaendert")
        write_action(token, source, action)
        written[action[0]] += 1
    return written


def sync_integrations(entries):
    try:
        with open("/data/options.json", encoding="utf-8") as handle:
            options = json.load(handle)
        source = (options.get("notion_integrations_data_source_id") or "").strip()
        if not source:
            print("Integrationen: nicht konfiguriert.")
            return 0
        token = (options.get("notion_token") or "").strip()
        if not token:
            raise ProbeError("Notion-Token fehlt")
        mode = options.get("notion_integrations_sync_mode", "dry_run")
        if mode not in ("dry_run", "apply"):
            raise ProbeError("Integrationen: ungueltiger Abgleichsmodus")
        source, rows = read_rows(token, str(uuid.UUID(source)), with_source=True, property_schema=PROPERTIES)
        check_schema(token, source)
        actions, counts = plan(entries, rows, source)
        for key, label in (("domains", "Konfigurierte HA-Domains"),
                           ("existing", "Notion-Eintraege mit HA-Domain"),
                           ("manual", "Alt-/Handeintraege ohne HA-Domain"),
                           ("create", "Neue Integrationen"), ("update", "Aktualisierungen"),
                           ("absent", "Nicht im HA-Konfigurationsregister"),
                           ("ambiguous", "Mehrdeutige Titel (ausgelassen)"),
                           ("same", "Identisch")):
            print(f"Integrationen - {label}: {counts[key]}")
        if mode == "dry_run":
            print("Integrationen-Dry-Run: keine Integrationen geschrieben.")
            return 0
        written = apply(token, source, entries, actions)
        remaining, after = plan(entries, read_rows(token, source, property_schema=PROPERTIES), source)
        if remaining:
            raise ProbeError("Integrationen: Abgleich nach Schreiben nicht vollstaendig")
        print(f"Integrationen-Abgleich erfolgreich: {written['create']} neu, {written['update']} aktualisiert; "
              f"{after['domains']} HA-Domains geprueft.")
        return 0
    except ProbeError as error:
        print(f"Integrationen fehlgeschlagen: {error}")
        return 1
    except Exception as error:
        print(f"Integrationen abgebrochen: {type(error).__name__}")
        return 1
