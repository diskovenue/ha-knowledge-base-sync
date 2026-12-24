"""Read-only, local automation coverage audit; never export or log configurations."""
import json
import re
from collections import Counter

from rooms import ProbeError

ENTITY_ID = re.compile(r"automation\.[a-z0-9_]+")
MAX_AUTOMATIONS = 250
DIRECT_NOTIFY = re.compile(r"notify\.[a-z0-9_]+")
COMPLEX = {"choose", "if", "repeat", "parallel", "wait_for_trigger", "wait_template"}


def request(ws, number, command, **params):
    # This function deliberately does not support arbitrary or mutating commands.
    if command not in ("get_states", "automation/config", "get_services"):
        raise ProbeError("Automationen: unzulaessige HA-Operation")
    ws.send(json.dumps({"id": number, "type": command, **params}))
    response = json.loads(ws.recv())
    if (not isinstance(response, dict) or response.get("id") != number
            or response.get("type") != "result" or not isinstance(response.get("success"), bool)):
        raise ProbeError("Automationen: unerwartete HA-Antwort")
    if not response["success"]:
        error = response.get("error")
        if isinstance(error, dict) and error.get("code") == "not_found":
            return None
        raise ProbeError("Automationen: HA-Lesezugriff fehlgeschlagen")
    if "result" not in response:
        raise ProbeError("Automationen: HA-Ergebnis unvollstaendig")
    return response["result"]


def index_automations(entries, states):
    """Include registry-disabled and runtime-only automations; no name-based identity merging."""
    if not isinstance(entries, list) or not isinstance(states, list):
        raise ProbeError("Automationen: unvollstaendiges HA-Register")
    registry, active = {}, {}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("entity_id"), str):
            raise ProbeError("Automationen: ungueltiger Entitaetseintrag")
        key = entry["entity_id"]
        if not key.startswith("automation."):
            continue
        if key in registry or not ENTITY_ID.fullmatch(key) or "disabled_by" not in entry:
            raise ProbeError("Automationen: ungueltige oder doppelte Registry-Entitaet")
        registry[key] = entry
    for item in states:
        if not isinstance(item, dict) or not isinstance(item.get("entity_id"), str):
            raise ProbeError("Automationen: ungueltiger Zustandsdatensatz")
        key = item["entity_id"]
        if not key.startswith("automation."):
            continue
        if (key in active or not ENTITY_ID.fullmatch(key)
                or item.get("state") not in ("on", "off", "unavailable", "unknown")
                or not isinstance(item.get("attributes"), dict)):
            raise ProbeError("Automationen: ungueltiger oder doppelter Automationszustand")
        # Retain only the fields needed for identity/status, never live state attributes.
        active[key] = {"state": item["state"], "id": item["attributes"].get("id"), "name": item["attributes"].get("friendly_name")}
    if len(set(registry) | set(active)) > MAX_AUTOMATIONS:
        raise ProbeError("Automationen: Sicherheitslimit fuer Leseprobe erreicht")
    return registry, active


def sections(config):
    if not isinstance(config, dict):
        raise ProbeError("Automationen: ungueltige Konfiguration")
    groups = []
    for singular, plural in (("trigger", "triggers"), ("condition", "conditions"), ("action", "actions")):
        if singular in config and plural in config:
            raise ProbeError("Automationen: mehrdeutige Konfigurationsfelder")
        value = config.get(plural, config.get(singular, []))
        if isinstance(value, dict):
            value = [value]
        if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
            raise ProbeError("Automationen: Konfigurationsstruktur nicht unterstuetzt")
        groups.append(value)
    return groups


def action_flags(actions):
    """Recognize only structural action fields; never interpret templates or message bodies."""
    result = set()
    stack = list(actions)
    while stack:
        item = stack.pop()
        if not isinstance(item, dict):
            continue
        action = item.get("action", item.get("service"))
        if isinstance(action, str):
            if DIRECT_NOTIFY.fullmatch(action):
                result.add("notify")
            if action.startswith("script.") or any(marker in action for marker in ("{{", "{%")):
                result.add("complex")
        if any(key in item for key in COMPLEX):
            result.add("complex")
        for key in ("sequence", "then", "else", "default", "parallel"):
            child = item.get(key)
            if isinstance(child, list):
                stack.extend(child)
            elif isinstance(child, dict):
                stack.append(child)
        choose = item.get("choose")
        if isinstance(choose, list):
            stack.extend(choose)
        repeat = item.get("repeat")
        if isinstance(repeat, dict):
            stack.append(repeat)
    return result


def summarize(registry, active, read_config):
    counts = Counter({k: 0 for k in ("all", "on", "off", "disabled", "unavailable",
                    "registry_only", "runtime_only", "readable", "missing", "blueprint",
                    "structured", "complex", "notify", "stable_id", "no_stable_id", "invalid")})
    seen_ids = set()
    for key in sorted(set(registry) | set(active)):
        counts["all"] += 1
        entry, state = registry.get(key), active.get(key)
        counts["runtime_only"] += entry is None
        counts["registry_only"] += state is None
        if entry and entry["disabled_by"] is not None:
            counts["disabled"] += 1
            if state is None:
                continue
        elif state is None or state["state"] in ("unknown", "unavailable"):
            counts["unavailable"] += 1
        else:
            counts[state["state"]] += 1
        if state is None:
            continue
        config = read_config(key)
        if config is None:
            counts["missing"] += 1
            continue
        if not isinstance(config, dict):
            raise ProbeError("Automationen: unerwartetes Konfigurationsformat")
        counts["readable"] += 1
        ids = [v for v in (config.get("id"), state.get("id"),
                            entry.get("unique_id") if entry and entry.get("platform") == "automation" else None)
               if v is not None and v != ""]
        if any(not isinstance(v, str) for v in ids) or len(set(ids)) > 1:
            counts["invalid"] += 1
        elif ids:
            if ids[0] in seen_ids:
                raise ProbeError("Automationen: doppelte stabile Automations-ID")
            seen_ids.add(ids[0])
            counts["stable_id"] += 1
        else:
            counts["no_stable_id"] += 1
        if "use_blueprint" in config:
            counts["blueprint"] += 1
            continue
        try:
            triggers, conditions, actions = sections(config)
            # A config without action key cannot be assumed to describe real logic.
            if not any(k in config for k in ("action", "actions")):
                raise ProbeError("Automationen: Aktionen fehlen")
        except ProbeError:
            counts["invalid"] += 1
            continue
        counts["structured"] += 1
        flags = action_flags(actions)
        counts["complex"] += "complex" in flags
        counts["notify"] += "notify" in flags
    return counts


def audit(ws, entries, first_id, synchronize=None):
    try:
        # get_states is a local read, including non-registry automations; discard
        # all non-automation state values immediately and never send them to Notion.
        registry, active = index_automations(entries, request(ws, first_id, "get_states"))
        counter = first_id
        configs = {}
        def read_config(key):
            nonlocal counter
            counter += 1
            result = request(ws, counter, "automation/config", entity_id=key)
            if result is None:
                return None
            if not isinstance(result, dict) or not isinstance(result.get("config"), dict):
                raise ProbeError("Automationen: HA-Konfiguration unvollstaendig")
            if synchronize is not None:
                configs[key] = result["config"]
            return result["config"]

        c = summarize(registry, active, read_config)
        for key, label in (
                ("all", "Erkannte Automationen"), ("on", "Eingeschaltet"),
                ("off", "Ausgeschaltet"), ("disabled", "Registry-deaktiviert"),
                ("unavailable", "Nicht verfuegbar"), ("registry_only", "Nur im Register"),
                ("runtime_only", "Nur als Laufzeit-Entitaet"), ("readable", "Konfiguration lesbar"),
                ("missing", "HA-Konfiguration nicht abrufbar"),
                ("stable_id", "Mit stabiler ID"), ("no_stable_id", "Ohne stabile ID"),
                ("structured", "Strukturierte Logik"), ("blueprint", "Blueprint-Konfiguration"),
                ("complex", "Verzweigungen / Skript- oder Template-Aktionen"),
                ("notify", "Direkte Notify-Aktionen"), ("invalid", "Unstimmigkeiten / nicht unterstuetzte Strukturen")):
            print(f"Automationen - {label}: {c[key]}")
        print("Automationen-Leseprobe abgeschlossen: keine Rohkonfigurationen oder Zustaende exportiert.")
        return synchronize(registry, active, configs) if synchronize is not None else 0
    except ProbeError as error:
        print(f"Automationen-Leseprobe fehlgeschlagen: {error}")
        return 1
    except Exception as error:
        print(f"Automationen-Leseprobe abgebrochen: {type(error).__name__}")
        return 1
