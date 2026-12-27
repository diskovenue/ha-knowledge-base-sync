"""Optional, single-row synchronization heartbeat. No inventory or error details exported."""
import json
import math
import os
import re
import urllib.request
import uuid
from datetime import datetime, timezone

from ha_links import origin
from rooms import (API_BASE, NoRedirect, ProbeError, api_request, notion_request, read_rows,
                   retrieve_page, select_property, text_property, validated_page_id)

NAME = "Abgleich"
TITLE = "Home Assistant → Notion"
ATTEMPT = "Letzter Versuch"
SUCCESS = "Letzter erfolgreicher Abgleich"
RESULT = "Laufergebnis"
RUNNING = "Läuft"
OK = "Erfolgreich"
FAILED = "Fehlgeschlagen"
DRY = "Testlauf"
INCOMPLETE = "Unvollständig"
FIELDS = {NAME: "title", ATTEMPT: "date", SUCCESS: "date", RESULT: "select"}
STATES = {RUNNING, OK, FAILED, DRY, INCOMPLETE}
HA_SUCCESS_OPTION = "ha_success_helper"
HA_CORE_API = "http://supervisor/core/api/"
SOURCE_OPTIONS = ("notion_areas_data_source_id", "notion_devices_data_source_id",
                  "notion_integrations_data_source_id", "notion_automations_data_source_id")
SYNC_MODES = ("notion_sync_mode", "notion_devices_sync_mode", "notion_device_details_mode",
              "notion_device_inventory_mode", "notion_integrations_sync_mode",
              "notion_device_integrations_mode", "notion_ha_links_mode",
              "notion_automations_sync_mode", "notion_functions_sync_mode", "notion_ha_labels_mode")


def options():
    with open("/data/options.json", encoding="utf-8") as handle:
        return json.load(handle)


def minute_stamp(instant):
    """Notion date properties store time at minute precision."""
    if instant.tzinfo is None:
        raise ProbeError("Sync-Status: Zeitstempel ohne Zeitzone")
    return instant.astimezone(timezone.utc).replace(second=0, microsecond=0).isoformat(timespec="milliseconds")


def utcnow():
    # Send the actual persisted precision, not milliseconds which Notion truncates.
    # This preserves exact post-write verification instead of ignoring differences.
    return minute_stamp(datetime.now(timezone.utc))


def as_iso(value):
    """Normalize API time representations for comparisons, reject date-only/ranges."""
    try:
        if not isinstance(value, str) or "T" not in value:
            raise ValueError
        d = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if d.tzinfo is None:
            raise ValueError
        return d.astimezone(timezone.utc).isoformat(timespec="milliseconds")
    except (ValueError, TypeError):
        raise ProbeError("Sync-Status: ungueltiger Zeitstempel") from None


def date_snapshot(props, name):
    field = props.get(name)
    if not isinstance(field, dict) or field.get("type") != "date" or "date" not in field:
        raise ProbeError("Sync-Status: Datumsfeld fehlt")
    value = field["date"]
    if value is None:
        return None
    if not isinstance(value, dict) or value.get("end") is not None:
        raise ProbeError("Sync-Status: unerwarteter Datumsbereich")
    return as_iso(value.get("start"))


def snapshot(row):
    props = row.get("properties")
    if not isinstance(props, dict) or text_property(props, NAME, FIELDS) != TITLE:
        raise ProbeError("Sync-Status: unerwarteter Statusdatensatz")
    state = select_property(props, RESULT)
    if state and state not in STATES:
        raise ProbeError("Sync-Status: unbekanntes Ergebnis")
    attempted = date_snapshot(props, ATTEMPT)
    success = date_snapshot(props, SUCCESS)
    if success and not attempted:
        raise ProbeError("Sync-Status: Erfolg ohne Versuch")
    if state and not attempted:
        raise ProbeError("Sync-Status: Ergebnis ohne Versuch")
    if state == OK and not success:
        raise ProbeError("Sync-Status: fehlender Erfolgszeitpunkt")
    return (attempted, success, state)


def configured_outcome(opts):
    """A full success requires every supported scope and all ten apply modes."""
    try:
        ids = [str(uuid.UUID(opts[key])) for key in SOURCE_OPTIONS]
        status = str(uuid.UUID(opts["notion_status_data_source_id"]))
        if len(set(ids + [status])) != len(ids) + 1:
            return INCOMPLETE
        origin(opts["home_assistant_base_url"])
    except (KeyError, ValueError, TypeError, AttributeError, ProbeError):
        return INCOMPLETE
    modes = [opts.get(k, "dry_run") for k in SYNC_MODES]
    if all(m == "apply" for m in modes):
        return OK
    if all(m in ("apply", "dry_run", "verify_write") for m in modes):
        return DRY
    return INCOMPLETE


def verify_row(row, source, page, expected):
    if validated_page_id(row, source) != page or snapshot(row) != expected:
        raise ProbeError("Sync-Status: Datensatz wurde zwischenzeitlich geaendert")


def patch(token, source, page, before, properties, expected):
    current = retrieve_page(token, page, property_schema=FIELDS)
    verify_row(current, source, page, before)
    result = api_request(token, API_BASE + "pages/" + str(uuid.UUID(page)), "PATCH",
                         json.dumps({"properties": properties}, ensure_ascii=False).encode("utf-8"))
    if validated_page_id(result, source) != page:
        raise ProbeError("Sync-Status: unerwartete Seite geschrieben")
    verify_row(retrieve_page(token, page, property_schema=FIELDS), source, page, expected)


def date_value(stamp):
    return {"date": {"start": stamp}}


def result_value(value):
    return {"select": {"name": value}}


def begin(opts):
    """Validate one existing row before writing; never create rows or change schema."""
    raw = opts.get("notion_status_data_source_id") or ""
    if not raw:
        print("Sync-Status: optionale Datenquelle nicht konfiguriert.")
        return None
    mode = opts.get("notion_status_mode", "dry_run")
    if mode not in ("apply", "dry_run"):
        raise ProbeError("Sync-Status: ungueltiger Modus")
    token = (opts.get("notion_token") or "").strip()
    if not token:
        raise ProbeError("Sync-Status: Notion-Token fehlt")
    source_input = str(uuid.UUID(raw))
    source, rows = read_rows(token, source_input, with_source=True, property_schema=FIELDS)
    if len(rows) != 1:
        raise ProbeError("Sync-Status: genau ein Datensatz erforderlich")
    # Reject a source ID even if an apparently compatible row was found in an inventory DB.
    for key in SOURCE_OPTIONS:
        val = opts.get(key)
        if val and str(uuid.UUID(val)) in (source, source_input):
            raise ProbeError("Sync-Status: Bestandsdatenquelle darf nicht Statusziel sein")
    meta = notion_request(token, source)
    try:
        allowed = {o["name"] for o in meta["properties"][RESULT]["select"]["options"]}
        if not STATES.issubset(allowed):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ProbeError("Sync-Status: Notion-Auswahloptionen fehlen") from None
    row = rows[0]
    page = validated_page_id(row, source)
    before = snapshot(row)
    if mode == "dry_run":
        print("Sync-Status-Dry-Run: Ziel und Datensatz lesbar; keine Statusdaten geschrieben.")
        return None
    attempted = utcnow()
    if before[0] and attempted <= before[0]:
        raise ProbeError("Sync-Status: letzter Versuch in gleicher oder spaeterer Minute; bitte kurz warten")
    if before[1] and attempted <= before[1]:
        raise ProbeError("Sync-Status: letzter Erfolg in gleicher oder spaeterer Minute; bitte kurz warten")
    expected = (attempted, before[1], RUNNING)
    patch(token, source, page, before,
          {ATTEMPT: date_value(attempted), RESULT: result_value(RUNNING)}, expected)
    print("Sync-Status: Lauf begonnen.")
    return (token, source, page, expected, opts.copy())


def helper_entity(opts):
    """Empty means disabled; only one explicitly configured input_datetime is writable."""
    value = opts.get(HA_SUCCESS_OPTION, "")
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not re.fullmatch(r"input_datetime\.[a-z0-9_]+", value):
        raise ProbeError("HA-Erfolgszeitpunkt: ungueltige Helfer-Entitaets-ID")
    return value


def ha_request(token, path, body=None):
    """Only call the fixed local Supervisor proxy; never follow redirects."""
    request = urllib.request.Request(
        HA_CORE_API + path,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        method="POST" if body is not None else "GET",
    )
    try:
        # Disable environment proxies as well as redirects, so the token stays local.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        with opener.open(request, timeout=20) as response:
            return json.load(response)
    except Exception:
        raise ProbeError("HA-Erfolgszeitpunkt: lokaler API-Aufruf fehlgeschlagen") from None


def helper_snapshot(value, entity):
    attrs = value.get("attributes") if isinstance(value, dict) else None
    if (not isinstance(attrs, dict) or value.get("entity_id") != entity
            or not isinstance(value.get("state"), str)
            or value.get("state") in ("unknown", "unavailable", "")
            or attrs.get("has_date") is not True or attrs.get("has_time") is not True):
        raise ProbeError("HA-Erfolgszeitpunkt: Helfer fehlt oder hat nicht Datum und Uhrzeit")
    timestamp = attrs.get("timestamp")
    if type(timestamp) not in (int, float) or not math.isfinite(timestamp):
        raise ProbeError("HA-Erfolgszeitpunkt: Helfer-Zeitstempel fehlt")
    return timestamp


def report_success(opts, success):
    entity = helper_entity(opts)
    if entity is None:
        return
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise ProbeError("HA-Erfolgszeitpunkt: Supervisor-Zugriff fehlt")
    # Use the exact confirmed Notion timestamp, including its timezone.
    stamp = datetime.fromisoformat(as_iso(success)).timestamp()
    path = "states/" + entity
    before = helper_snapshot(ha_request(token, path), entity)
    if before != stamp:
        ha_request(token, "services/input_datetime/set_datetime",
                   {"entity_id": entity, "timestamp": stamp})
    if helper_snapshot(ha_request(token, path), entity) != stamp:
        raise ProbeError("HA-Erfolgszeitpunkt: Helfer konnte nicht bestaetigt werden")
    print("HA-Erfolgszeitpunkt-Abgleich erfolgreich.")


def finish(context, code, latest_options):
    if context is None:
        return
    token, source, page, before, original = context
    if code != 0:
        outcome = FAILED
    elif original != latest_options:
        outcome = INCOMPLETE
    else:
        outcome = configured_outcome(original)
    properties = {RESULT: result_value(outcome)}
    success = before[1]
    if outcome == OK:
        success = utcnow()
        if success < before[0]:
            raise ProbeError("Sync-Status: Zeitstempel nicht plausibel")
        properties[SUCCESS] = date_value(success)
    patch(token, source, page, before, properties, (before[0], success, outcome))
    print("Sync-Status-Abgleich erfolgreich: " + outcome + ".")
    if outcome == INCOMPLETE:
        raise ProbeError("Sync-Status: nicht alle Abgleichbereiche vollstaendig konfiguriert")
    return success if outcome == OK else None


def monitored(run):
    """Status is best-effort; monitoring errors never prevent the inventory sync."""
    context, code, error = None, 1, 0
    try:
        context = begin(options())
    except ProbeError as exc:
        print(f"Sync-Status fehlgeschlagen: {exc}")
        error = 1
    except Exception as exc:
        print(f"Sync-Status abgebrochen: {type(exc).__name__}")
        error = 1
    try:
        code = run()
    except Exception as exc:
        print(f"Abgleich abgebrochen: {type(exc).__name__}")
        code = 1
    finally:
        if context is not None:
            try:
                # Even if the config can't be reread, a failed run can still be marked.
                try:
                    latest = options()
                except Exception:
                    latest = {}
                success = finish(context, code, latest)
                if success is not None and not error:
                    try:
                        report_success(latest, success)
                    except ProbeError as exc:
                        print(str(exc))
                        error = 1
                    except Exception as exc:
                        print(f"HA-Erfolgszeitpunkt abgebrochen: {type(exc).__name__}")
                        error = 1
            except ProbeError as exc:
                print(f"Sync-Status fehlgeschlagen: {exc}")
                error = 1
            except Exception as exc:
                print(f"Sync-Status abgebrochen: {type(exc).__name__}")
                error = 1
    return max(code, error)
