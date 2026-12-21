"""Compare and optionally synchronize HA areas with one configured Notion data source."""

import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import Counter

API_BASE = "https://api.notion.com/v1/"
API_VERSION = "2026-12-01"
_last_request = 0.0
PROPERTIES = {
    "HA-Bereich-ID": "rich_text",
    "HA-Name": "rich_text",
    "HA-Etagen-ID": "rich_text",
    "Etage": "select",
    "Bereich": "title",
}


class ProbeError(Exception):
    """Fixed, non-sensitive message for the local log."""


class NotionHttpError(ProbeError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def notion_request(token, source_id, query=None, resource="data_sources", property_schema=PROPERTIES):
    """Only GET metadata and POST query (read); no mutation endpoints."""
    if resource not in ("data_sources", "databases") or (resource == "databases" and query is not None):
        raise ProbeError("Ungueltige Notion-Leseoperation")
    url = API_BASE + resource + "/" + str(uuid.UUID(source_id))
    data = None
    if query is not None:
        # Since 2026-12-01, list responses contain only the title by default.
        # Explicitly request only the fields we read, using repeated URL parameters.
        url += "/query?" + urllib.parse.urlencode(
            [("filter_properties", name) for name in property_schema]
        )
        data = json.dumps(query).encode("utf-8")
    return api_request(token, url, "GET" if query is None else "POST", data)


def api_request(token, url, method, data=None):
    # Stay below Notion's average rate limit, including post-write checks.
    global _last_request
    delay = 0.4 - (time.monotonic() - _last_request)
    if delay > 0:
        time.sleep(delay)
    _last_request = time.monotonic()
    request = urllib.request.Request(
        url, data=data,
        headers={
            "Authorization": "Bearer " + token,
            "Notion-Version": API_VERSION,
            "Content-Type": "application/json",
        },
        method=method,
    )
    try:
        # Keep credentials at the expected host; never follow redirects.
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=30) as response:
            result = json.load(response)
    except urllib.error.HTTPError as error:
        hints = {
            401: "Token ungueltig oder abgelaufen",
            403: "Berechtigung fehlt (Lesen, Aktualisieren oder Einfuegen pruefen)",
            404: "Datenquellen-ID oder Seitenfreigabe pruefen",
            429: "API-Limit erreicht; spaeter erneut versuchen",
        }
        raise NotionHttpError(
            error.code, f"Notion HTTP {error.code}: {hints.get(error.code, 'Abruf fehlgeschlagen')}"
        ) from None
    if not isinstance(result, dict):
        raise ProbeError("Unerwartete Notion-Antwort")
    return result


def read_rows(token, source_id, with_source=False, property_schema=PROPERTIES):
    try:
        metadata = notion_request(token, source_id)
    except NotionHttpError as error:
        if error.status != 404:
            raise
        # Accept a database UUID as well as a data source UUID. Resolve only
        # the configured database, never search the workspace or guess a source.
        try:
            database = notion_request(token, source_id, resource="databases")
        except NotionHttpError as db_error:
            if db_error.status == 404:
                raise ProbeError("Notion HTTP 404: Datenbank/Datenquelle nicht erreichbar; Freigabe und Workspace pruefen") from None
            raise
        sources = database.get("data_sources")
        if database.get("object") != "database" or not isinstance(sources, list) or len(sources) != 1:
            raise ProbeError("Notion-Datenbank hat keine eindeutige Datenquelle; bitte deren UUID angeben")
        try:
            source_id = str(uuid.UUID(sources[0]["id"]))
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ProbeError("Notion-Datenbank liefert keine gueltige Datenquellen-ID") from None
        metadata = notion_request(token, source_id)
        print("Notion-Datenquelle aus Datenbank aufgeloest.")
    properties = metadata.get("properties", {})
    if not isinstance(properties, dict) or any(
        not isinstance(properties.get(name), dict)
        or properties[name].get("type") != kind
        for name, kind in property_schema.items()
    ):
        raise ProbeError("Notion-Datenquelle hat nicht das erwartete Schema")
    rows = []
    cursor = None
    seen = set()
    for _ in range(100):
        body = {"page_size": 100}
        if cursor:
            body["start_cursor"] = cursor
        result = notion_request(token, source_id, body, property_schema=property_schema)
        entries = result.get("results")
        if (result.get("object") != "list" or not isinstance(entries, list)
                or not isinstance(result.get("has_more"), bool)
                or (result.get("request_status") or {}).get("type") == "incomplete"):
            raise ProbeError("Notion-Abfrage unvollstaendig")
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("object") != "page":
                raise ProbeError("Unerwarteter Datensatz in Notion")
            if not entry.get("archived") and not entry.get("is_archived") and not entry.get("in_trash"):
                rows.append(entry)
        if not result["has_more"]:
            return (source_id, rows) if with_source else rows
        cursor = result.get("next_cursor")
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise ProbeError("Notion-Seitennavigation unvollstaendig")
        seen.add(cursor)
    raise ProbeError("Notion-Sicherheitslimit fuer Seitenabfragen erreicht")


def text_property(properties, name, property_schema=PROPERTIES):
    kind = property_schema[name]
    prop = properties.get(name)
    if not isinstance(prop, dict) or prop.get("type") != kind:
        raise ProbeError("Notion-Datensatz hat ein abweichendes Bereichsschema")
    parts = prop.get(kind)
    if not isinstance(parts, list) or any(
        not isinstance(part, dict) or not isinstance(part.get("plain_text"), str)
        for part in parts
    ):
        raise ProbeError("Unerwartetes Notion-Textfeld")
    return "".join(part["plain_text"] for part in parts)


def select_property(properties, name):
    prop = properties.get(name)
    if not isinstance(prop, dict) or prop.get("type") != "select":
        raise ProbeError("Notion-Datensatz hat ein abweichendes Bereichsschema")
    if "select" not in prop:
        raise ProbeError("Notion-Auswahlfeld fehlt")
    value = prop["select"]
    if value is None:
        return ""
    if not isinstance(value, dict) or not isinstance(value.get("name"), str):
        raise ProbeError("Unerwartetes Notion-Auswahlfeld")
    return value["name"]


def registry_index(entries, id_key):
    indexed = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ProbeError("Unerwarteter HA-Registereintrag")
        key, name = entry.get(id_key), entry.get("name")
        if not isinstance(key, str) or not key or not isinstance(name, str) or key in indexed:
            raise ProbeError("HA-Register enthaelt ungueltige oder doppelte IDs")
        indexed[key] = entry
    return indexed


def compare(floors, areas, rows):
    floor_index = registry_index(floors, "floor_id")
    area_index = registry_index(areas, "area_id")
    notion_index = {}
    manual = 0
    for row in rows:
        properties = row.get("properties")
        if not isinstance(properties, dict):
            raise ProbeError("Notion-Datensatz ohne Eigenschaften")
        key = text_property(properties, "HA-Bereich-ID").strip()
        if not key:
            manual += 1
            continue
        notion_index.setdefault(key, []).append({
            "name": text_property(properties, "HA-Name"),
            "floor_id": text_property(properties, "HA-Etagen-ID"),
            "floor_name": select_property(properties, "Etage"),
        })
    counts = Counter({"identisch": 0, "abweichend": 0, "neu": 0,
                      "nur_notion": 0, "doppelte_ids": 0, "manuell": manual})
    counts["doppelte_ids"] = sum(len(items) > 1 for items in notion_index.values())
    counts["nur_notion"] = sum(key not in area_index for key in notion_index)
    for key, entry in area_index.items():
        floor_id = entry.get("floor_id") or ""
        if not isinstance(floor_id, str) or (floor_id and floor_id not in floor_index):
            raise ProbeError("HA-Bereich hat eine unbekannte Etagen-ID")
        floor_name = floor_index[floor_id]["name"] if floor_id else "Unbekannt"
        items = notion_index.get(key, [])
        if not items:
            counts["neu"] += 1
        elif len(items) == 1:
            expected = {"name": entry["name"], "floor_id": floor_id, "floor_name": floor_name}
            counts["identisch" if items[0] == expected else "abweichend"] += 1
        # Ambiguous matches are excluded from normal counts and reported separately.
    return counts


MAX_WRITES = 20


def snapshot(row):
    props = row.get("properties")
    if not isinstance(props, dict):
        raise ProbeError("Notion-Datensatz ohne Eigenschaften")
    return {
        "key": text_property(props, "HA-Bereich-ID"),
        "name": text_property(props, "HA-Name"),
        "floor_id": text_property(props, "HA-Etagen-ID"),
        "floor_name": select_property(props, "Etage"),
        "title": text_property(props, "Bereich"),
    }


def validated_page_id(row, source_id):
    try:
        # Never modify an unrelated or moved page, an archived page, or a partial response.
        page_id = str(uuid.UUID(row["id"]))
        parent = row["parent"]
        if (row.get("object") != "page" or parent.get("type") != "data_source_id"
                or str(uuid.UUID(parent["data_source_id"])) != str(uuid.UUID(source_id))
                or row.get("archived") or row.get("is_archived") or row.get("in_trash")):
            raise ValueError
        return page_id
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ProbeError("Notion-Seite ist nicht eindeutig der Zieldatenquelle zugeordnet") from None


def text_value(kind, value):
    if not isinstance(value, str) or len(value) > 2000:
        raise ProbeError("Textfeld zu lang oder ungueltig")
    return {kind: [{"text": {"content": value}}] if value else []}


def floor_value(name):
    if not isinstance(name, str) or not name or len(name) > 100 or "," in name:
        raise ProbeError("Etagenname fuer Notion-Auswahl ungueltig")
    return {"select": {"name": name}}


def plan_sync(floors, areas, rows, source_id):
    """Build the whole plan before allowing any mutation. Preserve unmanaged fields."""
    floor_index = registry_index(floors, "floor_id")
    area_index = registry_index(areas, "area_id")
    counts = compare(floors, areas, rows)
    if counts["doppelte_ids"]:
        raise ProbeError("Schreibabgleich gestoppt: doppelte Bereichs-IDs")
    indexed, manual_titles = {}, set()
    for row in rows:
        old = snapshot(row)
        key = old["key"].strip()
        if key:
            indexed[key] = (validated_page_id(row, source_id), old)
        elif old["title"].strip():
            manual_titles.add(old["title"].strip().casefold())
    actions = []
    for key, entry in sorted(area_index.items()):
        name = entry["name"]
        floor_id = entry.get("floor_id") or ""
        floor_name = floor_index[floor_id]["name"] if floor_id else "Unbekannt"
        if not name.strip():
            raise ProbeError("HA-Bereich ohne Namen")
        target = {
            "HA-Name": text_value("rich_text", name),
            "HA-Etagen-ID": text_value("rich_text", floor_id),
            "Etage": floor_value(floor_name),
        }
        if key not in indexed:
            if name.strip().casefold() in manual_titles:
                raise ProbeError("Schreibabgleich gestoppt: neuer HA-Bereich kollidiert mit manuellem Ort")
            # Only create a new page if no ID match exists. Never claim a manual row.
            actions.append(("create", None, None, {
                **target,
                "HA-Bereich-ID": text_value("rich_text", key),
                "Bereich": text_value("title", name),
            }))
            continue
        page_id, old = indexed[key]
        changed = {}
        for label, value, old_key in (
            ("HA-Name", name, "name"),
            ("HA-Etagen-ID", floor_id, "floor_id"),
            ("Etage", floor_name, "floor_name"),
        ):
            if old[old_key] != value:
                changed[label] = target[label]
        # Preserve custom display titles, even when HA changes the technical name.
        if old["name"] != name and old["title"] == old["name"] and old["title"]:
            changed["Bereich"] = text_value("title", name)
        if changed:
            actions.append(("update", page_id, old, changed))
    if len(actions) > MAX_WRITES:
        raise ProbeError("Schreibabgleich gestoppt: Sicherheitslimit fuer Aenderungen erreicht")
    return actions


def retrieve_page(token, page_id, property_schema=PROPERTIES):
    url = API_BASE + "pages/" + str(uuid.UUID(page_id)) + "?" + urllib.parse.urlencode(
        [("filter_properties", name) for name in property_schema]
    )
    return api_request(token, url, "GET")


def write_page(token, source_id, operation, page_id, properties):
    """Only allow creation or property updates; never delete, archive or edit content."""
    allowed = set(PROPERTIES)
    if not properties or not set(properties).issubset(allowed):
        raise ProbeError("Ungueltige Notion-Schreiboperation")
    if operation == "create" and page_id is None and set(properties) == allowed:
        url, method = API_BASE + "pages", "POST"
        body = {"parent": {"type": "data_source_id", "data_source_id": str(uuid.UUID(source_id))},
                "properties": properties}
    elif operation == "update" and page_id and "HA-Bereich-ID" not in properties:
        url, method = API_BASE + "pages/" + str(uuid.UUID(page_id)), "PATCH"
        body = {"properties": properties}
    else:
        raise ProbeError("Ungueltige Notion-Schreiboperation")
    result = api_request(token, url, method, json.dumps(body).encode("utf-8"))
    actual_id = validated_page_id(result, source_id)
    if page_id and actual_id != page_id:
        raise ProbeError("Notion meldet eine unerwartete geaenderte Seite")
    return actual_id


def guarded_update(token, source_id, page_id, before, properties):
    current = retrieve_page(token, page_id)
    if validated_page_id(current, source_id) != page_id or snapshot(current) != before:
        raise ProbeError("Schreibabgleich gestoppt: Notion-Zeile wurde zwischenzeitlich geaendert")
    return write_page(token, source_id, "update", page_id, properties)


def apply_plan(token, source_id, actions):
    for operation, page_id, before, properties in actions:
        if operation == "update":
            guarded_update(token, source_id, page_id, before, properties)
        elif operation == "create":
            # Recheck the live source before creating. If a prior request timed out
            # after commit, a later run will find the ID and never retry blindly.
            rows = read_rows(token, source_id)
            desired_key = properties["HA-Bereich-ID"]["rich_text"][0]["text"]["content"]
            desired_title = properties["Bereich"]["title"][0]["text"]["content"]
            for row in rows:
                old = snapshot(row)
                if old["key"].strip() == desired_key or (
                    not old["key"].strip() and old["title"].strip().casefold() == desired_title.strip().casefold()
                ):
                    raise ProbeError("Schreibabgleich gestoppt: neuer Eintrag ist inzwischen vorhanden")
            write_page(token, source_id, "create", None, properties)
        else:
            raise ProbeError("Ungueltige geplante Notion-Operation")
    return Counter(operation for operation, _, _, _ in actions)


def verify_write(token, source_id, rows, areas, actions):
    if actions:
        raise ProbeError("Schreibprobe nur bei bereits identischem Bestand erlaubt")
    active_ids = set(registry_index(areas, "area_id"))
    candidates = []
    for row in rows:
        old = snapshot(row)
        if old["key"].strip() in active_ids and old["floor_name"]:
            candidates.append((validated_page_id(row, source_id), old))
    if not candidates:
        raise ProbeError("Kein passender Eintrag fuer die Schreibprobe")
    page_id, before = sorted(candidates)[0]
    # An intentional same-value update: tests write access without fake entries
    # or changing any visible data (Notion may update its last-edited timestamp).
    guarded_update(token, source_id, page_id, before, {"Etage": floor_value(before["floor_name"])})
    after = retrieve_page(token, page_id)
    if validated_page_id(after, source_id) != page_id or snapshot(after) != before:
        raise ProbeError("Schreibprobe: unerwartete Abweichung nach Schreibzugriff")
    print("Notion-Schreibprobe erfolgreich: vorhandene Etage unveraendert bestaetigt.")


def compare_with_notion(floors, areas):
    try:
        with open("/data/options.json", encoding="utf-8") as handle:
            options = json.load(handle)
        token = (options.get("notion_token") or "").strip()
        source_id = (options.get("notion_areas_data_source_id") or "").strip()
        if not token or not source_id:
            print("Notion-Test nicht konfiguriert; bitte Token und Datenquellen-ID hinterlegen.")
            return 0
        try:
            source_id = str(uuid.UUID(source_id))
        except ValueError:
            raise ProbeError("Notion-Datenquellen-ID ist keine gueltige UUID") from None
        mode = options.get("notion_sync_mode", "dry_run")
        if mode not in ("dry_run", "verify_write", "apply"):
            raise ProbeError("Ungueltiger Abgleichsmodus")
        source_id, rows = read_rows(token, source_id, with_source=True)
        counts = compare(floors, areas, rows)
        print(f"Notion-Leseprobe: verbunden. Datensaetze: {len(rows)}")
        print(f"Identisch: {counts['identisch']}")
        print(f"Abweichungen: {counts['abweichend']}")
        print(f"Neu aus Home Assistant: {counts['neu']}")
        print(f"Nur in Notion (mit HA-ID): {counts['nur_notion']}")
        print(f"Doppelte Notion-IDs: {counts['doppelte_ids']}")
        print(f"Manuelle Orte ohne HA-ID (unveraendert): {counts['manuell']}")
        if counts["doppelte_ids"]:
            print("Abgleich mehrdeutig; doppelte IDs pruefen.")
        if mode == "dry_run":
            print("Notion-Dry-Run abgeschlossen; keine Daten geschrieben.")
            return 0
        actions = plan_sync(floors, areas, rows, source_id)
        if mode == "verify_write":
            verify_write(token, source_id, rows, areas, actions)
            return 0
        print(f"Geplante Aenderungen: {len(actions)}")
        written = apply_plan(token, source_id, actions)
        after = compare(floors, areas, read_rows(token, source_id))
        if after["abweichend"] or after["neu"] or after["doppelte_ids"]:
            raise ProbeError("Notion-Abgleich nach Schreiben nicht vollstaendig; erneut pruefen")
        print(f"Notion-Synchronisation erfolgreich: {written['create']} neu, {written['update']} aktualisiert; {after['identisch']} identisch.")
        return 0
    except ProbeError as error:
        print(f"Notion-Test fehlgeschlagen: {error}")
        return 1
    except Exception as error:
        # No raw response, credentials, private metadata or exception text in logs.
        print(f"Notion-Test abgebrochen: {type(error).__name__}")
        return 1
