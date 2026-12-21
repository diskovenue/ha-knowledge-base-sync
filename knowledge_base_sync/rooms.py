"""Read-only comparison of HA areas with a configured Notion data source."""

import json
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import Counter

API_BASE = "https://api.notion.com/v1/"
API_VERSION = "2026-12-01"
PROPERTIES = {
    "HA-Bereich-ID": "rich_text",
    "HA-Name": "rich_text",
    "HA-Etagen-ID": "rich_text",
    "Etage": "select",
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


def notion_request(token, source_id, query=None, resource="data_sources"):
    """Only GET metadata and POST query (read); no mutation endpoints."""
    if resource not in ("data_sources", "databases") or (resource == "databases" and query is not None):
        raise ProbeError("Ungueltige Notion-Leseoperation")
    url = API_BASE + resource + "/" + str(uuid.UUID(source_id))
    data = None
    if query is not None:
        # Since 2026-12-01, list responses contain only the title by default.
        # Explicitly request the four fields we read, using repeated URL parameters.
        url += "/query?" + urllib.parse.urlencode(
            [("filter_properties", name) for name in PROPERTIES]
        )
        data = json.dumps(query).encode("utf-8")
    request = urllib.request.Request(
        url, data=data,
        headers={
            "Authorization": "Bearer " + token,
            "Notion-Version": API_VERSION,
            "Content-Type": "application/json",
        },
        method="GET" if query is None else "POST",
    )
    try:
        # Keep credentials at the expected host; never follow redirects.
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=30) as response:
            result = json.load(response)
    except urllib.error.HTTPError as error:
        hints = {
            401: "Token ungueltig oder abgelaufen",
            403: "Leseberechtigung fehlt",
            404: "Datenquellen-ID oder Seitenfreigabe pruefen",
            429: "API-Limit erreicht; spaeter erneut versuchen",
        }
        raise NotionHttpError(
            error.code, f"Notion HTTP {error.code}: {hints.get(error.code, 'Abruf fehlgeschlagen')}"
        ) from None
    if not isinstance(result, dict):
        raise ProbeError("Unerwartete Notion-Antwort")
    return result


def read_rows(token, source_id):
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
        for name, kind in PROPERTIES.items()
    ):
        raise ProbeError("Notion-Datenquelle hat nicht das erwartete Bereichsschema")
    rows = []
    cursor = None
    seen = set()
    for _ in range(100):
        body = {"page_size": 100}
        if cursor:
            body["start_cursor"] = cursor
        result = notion_request(token, source_id, body)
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
            return rows
        cursor = result.get("next_cursor")
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise ProbeError("Notion-Seitennavigation unvollstaendig")
        seen.add(cursor)
    raise ProbeError("Notion-Sicherheitslimit fuer Seitenabfragen erreicht")


def text_property(properties, name):
    prop = properties.get(name)
    if not isinstance(prop, dict) or prop.get("type") != "rich_text":
        raise ProbeError("Notion-Datensatz hat ein abweichendes Bereichsschema")
    parts = prop.get("rich_text")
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
    value = prop.get("select")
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
        rows = read_rows(token, source_id)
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
        print("Notion-Dry-Run abgeschlossen; keine Daten geschrieben.")
        return 0
    except ProbeError as error:
        print(f"Notion-Test fehlgeschlagen: {error}")
        return 1
    except Exception as error:
        # No raw response, credentials, private metadata or exception text in logs.
        print(f"Notion-Test abgebrochen: {type(error).__name__}")
        return 1
