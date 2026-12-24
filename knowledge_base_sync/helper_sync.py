"""Conservative inventory of actual helper entities and registered notify actions."""
import hashlib
import json
import re
import uuid
from collections import Counter, defaultdict
from automation_audit import request
from automation_sync import (KEY,FUNKEY,ENT,STATUS,TITLE,TYPE,BODY,LINK,PROPERTIES,ABSENT,
                             display_name,encoded,snapshot,write)
from ha_links import origin
from rooms import ProbeError, read_rows, notion_request, validated_page_id

ENTITY=re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
METHOD=re.compile(r"[a-z0-9_]+")
FUNC_ID=re.compile(r"(helper|notify):[a-f0-9]{64}")
STATES={"Registriert","Deaktiviert","Nicht verfügbar",ABSENT}
BASIC={
    "input_boolean":"Ein-/Aus-Schalter für frei definierte Funktionen.",
    "input_number":"Einstellbarer Zahlenwert für Automationen oder Anzeigen.",
    "input_select":"Auswahl zwischen definierten Optionen.",
    "input_text":"Frei definierbares Textfeld.",
    "input_datetime":"Einstellbares Datum und/oder Uhrzeit.",
    "input_button":"Virtueller Taster.",
    "counter":"Zähler.",
    "timer":"Zeitgeber.",
    "schedule":"Wochenzeitplan.",
}
# Only well-defined virtual integrations; never classify every sensor or switch as helper.
VIRTUAL={
    "group":"Gruppe von Entitäten.",
    "template":"Virtuelle, mittels Vorlage definierte Entität.",
    "threshold":"Überwacht einen Grenzwert.",
    "derivative":"Berechnet eine Änderungsrate.",
    "integration":"Berechnet das Integral eines Sensors.",
    "utility_meter":"Zählt Verbrauch innerhalb eines definierten Zeitraums.",
    "min_max":"Fasst Messwerte zusammen.",
    "statistics":"Berechnet statistische Werte.",
    "trend":"Ermittelt einen Trend.",
    "filter":"Filtert Messwerte.",
    "tod":"Zeitabhängiger binärer Sensor.",
    "history_stats":"Berechnet Werte aus dem Zustandsverlauf.",
    "combine":"Kombiniert Entitäten.",
}
SKIP_NOTIFY={"notify","send_message","persistent_notification"}
MAX_CREATES=25
MAX_WRITES=50

def identity(scope,*parts):
    return scope+":"+hashlib.sha256(json.dumps(parts,ensure_ascii=True,separators=(",",":")).encode()).hexdigest()

def select_kind(entity,entry):
    domain=entity.split(".",1)[0]
    if domain in BASIC:return "Helfer",BASIC[domain]
    platform=entry.get("platform")
    if entry.get("device_id") is not None:return None
    if isinstance(platform,str) and platform in VIRTUAL:
        if domain=="notify" and platform=="group":
            return "Benachrichtigung","Benachrichtigungsgruppe (Notify-Entität). Empfänger nicht ausgelesen."
        return "Helfer",VIRTUAL[platform]
    return None

def references(configs, names):
    """Only direct structured references. Never output arbitrary config values."""
    refs=defaultdict(set)
    for entity,c in configs.items():
        name=display_name(names.get(entity),(c or {}).get("alias"),entity)
        if not name or not isinstance(c,dict):continue
        stack=[c]; count=0
        while stack and count<10000:
            item=stack.pop()
            count+=1
            if isinstance(item,list):
                stack.extend(item)
            elif isinstance(item,dict):
                for key in ("entity_id","action","service"):
                    raw=item.get(key)
                    for v in raw if isinstance(raw,list) else [raw]:
                        if isinstance(v,str) and ENTITY.fullmatch(v):refs[v].add(name)
                for k,v in item.items():
                    # Omit arbitrary payloads, templates and descriptions. A
                    # literal entity target in action data can be relevant.
                    if k=="data" and isinstance(v,dict):
                        stack.append({"entity_id":v.get("entity_id")})
                    elif k not in ("data","variables","description","value_template","use_blueprint","message","title","alias") and isinstance(v,(dict,list)):
                        stack.append(v)
    return refs

def records(entries,states,services,configs,base=""):
    if not isinstance(entries,list) or not entries or not isinstance(states,list) or not states or not isinstance(services,dict) or not services:
        raise ProbeError("Funktionen: unvollstaendige HA-Leseprobe")
    registry={}; runtime={}; names={}
    for e in entries:
        if not isinstance(e,dict) or not isinstance(e.get("entity_id"),str) or not ENTITY.fullmatch(e["entity_id"]) or e["entity_id"] in registry:
            raise ProbeError("Funktionen: ungueltiges Entitaetsregister")
        registry[e["entity_id"]]=e
    for st in states:
        if not isinstance(st,dict) or not isinstance(st.get("entity_id"),str) or not ENTITY.fullmatch(st["entity_id"]) or st["entity_id"] in runtime or not isinstance(st.get("attributes"),dict) or not isinstance(st.get("state"),str):
            raise ProbeError("Funktionen: ungueltige Laufzeitregistrierung")
        # No state value or attributes other than availability and friendly name.
        runtime[st["entity_id"]]=(st["state"] not in ("unknown","unavailable"),display_name(st["attributes"].get("friendly_name")))
    for entity,e in registry.items():
        names[entity]=display_name(e.get("name"),runtime.get(entity,(False,""))[1],e.get("original_name"),entity)
    for entity,(_,name) in runtime.items():names.setdefault(entity,display_name(name,entity))
    refs=references(configs,names)
    out={}
    def append(key,entity,name,kind,body,status,link=None):
        if key in out:raise ProbeError("Funktionen: doppelte stabile Identitaet")
        if refs.get(entity):
            used=", ".join(sorted(refs[entity]))
            if len(used)>900:used=used[:850].rsplit(", ",1)[0]+" …"
            body+="\nDirekt referenziert in: "+used
        out[key]={FUNKEY:key,ENT:entity,TITLE:name,TYPE:kind,STATUS:status,BODY:body,LINK:link}
    for entity in sorted(set(registry)|set(runtime)):
        e=registry.get(entity,{})
        kind=select_kind(entity,e)
        if not kind:continue
        if e and "disabled_by" not in e:raise ProbeError("Funktionen: unvollstaendige Helferregistrierung")
        # Unique ID is namespaced and hashed; no raw unique IDs in Notion.
        rid=e.get("id")
        uid=e.get("unique_id")
        if isinstance(rid,str) and rid:
            key=identity("helper","registry",rid)
        elif isinstance(uid,str) and uid and isinstance(e.get("platform"),str):
            key=identity("helper","unique",entity.split(".")[0],e["platform"],uid)
        else:
            key=identity("helper","entity",entity)
        status="Deaktiviert" if e.get("disabled_by") is not None else "Registriert" if runtime.get(entity,(False,""))[0] else "Nicht verfügbar"
        append(key,entity,names[entity],*kind,status,base+"/config/helpers" if base else None)
    notify=services.get("notify",{})
    if not isinstance(notify,dict):raise ProbeError("Funktionen: ungueltiges Notify-Register")
    for method,metadata in sorted(notify.items()):
        if not isinstance(method,str) or not METHOD.fullmatch(method) or not isinstance(metadata,dict):
            raise ProbeError("Funktionen: ungueltige Notify-Aktion")
        if method in SKIP_NOTIFY or method.startswith("mobile_app_"):continue
        entity="notify."+method
        # A registered entity and a same-named legacy action are distinct.
        # Service action ID is shown exactly, not inferred as a YAML group.
        append(identity("notify",entity),entity,entity,"Benachrichtigung",
               "Registrierte Benachrichtigungsaktion. Empfänger und Gruppenmitgliedschaft nicht über die Aktionsregistrierung auslesbar.",
               "Registriert")
    return out

def plan(current,rows,source):
    known={}; seen=set(); actions=[]
    counts=Counter({k:0 for k in ("create","update","removed","same","manual","automation")})
    for row in rows:
        page=validated_page_id(row,source)
        if page in seen:raise ProbeError("Funktionen: doppelte Notion-Seite")
        seen.add(page)
        old=snapshot(row)
        key=old[FUNKEY]
        if old[KEY]:
            if key or old[TYPE]!="Automation":raise ProbeError("Funktionen: kollidierende Funktions-ID")
            counts["automation"]+=1
            continue
        if not key:
            if old[STATUS] or old[ENT] or old[BODY] or old[LINK] is not None:
                raise ProbeError("Funktionen: verwaltete Felder ohne ID")
            counts["manual"]+=1
            continue
        if not FUNC_ID.fullmatch(key) or key in known or old[TYPE] not in ("Helfer","Benachrichtigung") or old[STATUS] not in STATES:
            raise ProbeError("Funktionen: unerwartete oder doppelte Funktions-ID")
        known[key]=(page,old)
    if not current and any(old[STATUS]!=ABSENT for _,old in known.values()):
        raise ProbeError("Funktionen: leerer Bestand; keine Entfernungen")
    for key,desired in sorted(current.items()):
        if key not in known:
            actions.append(("create",None,None,encoded(desired))); counts["create"]+=1
        else:
            page,old=known[key]
            changes={f:v for f,v in desired.items() if old[f]!=v}
            if changes:
                actions.append(("update",page,old,encoded(changes)));counts["update"]+=1
            else:counts["same"]+=1
    for key,(page,old) in known.items():
        if key in current:continue
        desired={STATUS:ABSENT,ENT:"",BODY:"Nicht mehr im aktuellen HA-Register vorhanden.",LINK:None}
        changes={f:v for f,v in desired.items() if old[f]!=v}
        if changes:
            actions.append(("update",page,old,encoded(changes)));counts["update"]+=1;counts["removed"]+=old[STATUS]!=ABSENT
        else:counts["same"]+=1
    if len(actions)>MAX_WRITES or counts["create"]>MAX_CREATES or counts["removed"]>min(5,max(2,(len(known)+4)//5)):
        raise ProbeError("Funktionen: Sicherheitslimit fuer Aenderungen erreicht")
    return actions,counts

def sync(ws,entries,configs,first_id=1000):
    try:
        with open("/data/options.json",encoding="utf-8") as handle:options=json.load(handle)
        source=(options.get("notion_automations_data_source_id") or "").strip()
        if not source:
            print("Funktionen-Sync: keine Notion-Datenquelle konfiguriert.")
            return 0
        token=(options.get("notion_token") or "").strip()
        if not token:raise ProbeError("Funktionen: Notion-Token fehlt")
        mode=options.get("notion_functions_sync_mode","dry_run")
        if mode not in ("apply","dry_run"):raise ProbeError("Funktionen: ungueltiger Modus")
        base=origin(options["home_assistant_base_url"]) if options.get("home_assistant_base_url") else ""
        current=records(entries,request(ws,first_id,"get_states"),request(ws,first_id+1,"get_services"),configs,base)
        source,rows=read_rows(token,str(uuid.UUID(source)),with_source=True,property_schema=PROPERTIES)
        metadata=notion_request(token,source)
        props=metadata.get("properties",{})
        if not STATES.issubset({o["name"] for o in props[STATUS]["select"]["options"]}) or not {"Helfer","Benachrichtigung"}.issubset({o["name"] for o in props[TYPE]["select"]["options"]}):
            raise ProbeError("Funktionen: Notion-Auswahloptionen fehlen")
        actions,c=plan(current,rows,source)
        print(f"Funktionen-Sync - Helfer: {sum(v[TYPE]=='Helfer' for v in current.values())}")
        print(f"Funktionen-Sync - Benachrichtigungen: {sum(v[TYPE]=='Benachrichtigung' for v in current.values())}")
        print(f"Funktionen-Sync - Neue Eintraege: {c['create']}")
        print(f"Funktionen-Sync - Aktualisierungen: {c['update']}")
        print(f"Funktionen-Sync - Nicht mehr registriert (Statuswechsel): {c['removed']}")
        print(f"Funktionen-Sync - Unveraendert: {c['same']}")
        print(f"Funktionen-Sync - Alt-/Handeintraege ausgelassen: {c['manual']}")
        if mode=="dry_run":
            print("Funktionen-Sync-Dry-Run: keine Notion-Daten geschrieben.")
            return 0
        write(token,source,current,actions,plan_fn=plan)
        remaining,_=plan(current,read_rows(token,source,property_schema=PROPERTIES),source)
        if remaining:raise ProbeError("Funktionen: Abgleich nach Schreiben nicht vollstaendig")
        print(f"Funktionen-Sync erfolgreich: {c['create']} neu, {c['update']} aktualisiert; {len(current)} aktuelle Funktionen.")
        return 0
    except ProbeError as error:
        print(f"Funktionen-Sync fehlgeschlagen: {error}")
        return 1
    except Exception as error:
        print(f"Funktionen-Sync abgebrochen: {type(error).__name__}")
        return 1
