"""One-way, guarded sync of current automation metadata and local German summaries."""
import json
import re
import uuid
from collections import Counter

from automation_description import describe
from automation_audit import ENTITY_ID
from ha_links import origin, segment
from rooms import (API_BASE, ProbeError, api_request, notion_request, read_rows,
                   retrieve_page, select_property, text_property, text_value, validated_page_id)

KEY="HA-Automations-ID"
FUNKEY="HA-Funktions-ID"
ENT="HA-Entität"
STATUS="HA-Aktivierung"
TITLE="Name"
TYPE="Typ"
BODY="Ablauf"
LINK="HA-Link"
PROPERTIES={KEY:"rich_text", FUNKEY:"rich_text", ENT:"rich_text", STATUS:"select", TITLE:"title",
            TYPE:"select", BODY:"rich_text", LINK:"url"}
STATES={"Eingeschaltet","Ausgeschaltet","Deaktiviert","Nicht verfügbar","Nicht mehr registriert"}
ABSENT="Nicht mehr registriert"
ID=re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}")
MAX_WRITES=50
MAX_CREATES=25


def safe_id(value):
    if not isinstance(value,str) or not ID.fullmatch(value):
        raise ProbeError("Automationen: ungueltige stabile ID")
    return value


def display_name(*values):
    for v in values:
        if isinstance(v,str) and v.strip() and len(v)<=250 and not any(ord(c)<32 for c in v):
            return v.strip()
    return ""


def reference_names(entries,devices,areas):
    names={}
    dn={d["id"]:display_name(d.get("name_by_user"),d.get("name")) for d in devices}
    an={a["area_id"]:display_name(a.get("name")) for a in areas}
    for e in entries:
        name=display_name(e.get("name"))
        if not name:
            device=dn.get(e.get("device_id"),"")
            original=display_name(e.get("original_name"))
            name=" – ".join(dict.fromkeys(v for v in (device,original) if v))
        if name:names[e["entity_id"]]=name
    return names,{k:v for k,v in dn.items() if v},{k:v for k,v in an.items() if v}


def records(registry,active,configs,entries,devices,areas,base):
    names,dn,an=reference_names(entries,devices,areas)
    result={}
    partial=0
    for entity in sorted(set(registry)|set(active)):
        e=registry.get(entity,{})
        state=active.get(entity,{})
        c=configs.get(entity)
        if c is not None and not isinstance(c,dict):raise ProbeError("Automationen: ungueltige Konfiguration")
        ids=[safe_id(v) for v in ((c or {}).get("id"),state.get("id"),e.get("unique_id") if e.get("platform")=="automation" else None) if v not in (None,"")]
        if not ids or len(set(ids))!=1 or ids[0] in result:
            raise ProbeError("Automationen: fehlende oder mehrdeutige stabile ID; keine Writes")
        key=ids[0]
        if e.get("disabled_by") is not None:status="Deaktiviert"
        elif state.get("state")=="on":status="Eingeschaltet"
        elif state.get("state")=="off":status="Ausgeschaltet"
        else:status="Nicht verfügbar"
        title=display_name(e.get("name"),state.get("name"),(c or {}).get("alias"),e.get("original_name"),entity)
        summary,complete=describe(c,names,dn,an)
        partial+=not complete
        # The editor deep link requires a confirmed raw config ID. Do not invent
        # URL addresses for registry-only entries or runtime-only IDs.
        link=base+"/config/automation/edit/"+segment(key) if base and c is not None and (c.get("id")==key or state.get("id")==key) else None
        result[key]={KEY:key,ENT:entity,STATUS:status,TITLE:title,TYPE:"Automation",BODY:summary,LINK:link}
    return result,partial


def snapshot(row):
    props=row.get("properties")
    if not isinstance(props,dict):raise ProbeError("Automationen: Notion-Zeile ohne Eigenschaften")
    result={}
    for field,kind in PROPERTIES.items():
        if kind=="select":result[field]=select_property(props,field)
        elif kind=="url":
            p=props.get(field)
            if not isinstance(p,dict) or p.get("type")!="url" or "url" not in p or (p["url"] is not None and not isinstance(p["url"],str)):
                raise ProbeError("Automationen: unerwartetes URL-Feld")
            result[field]=p["url"]
        else:result[field]=text_property(props,field,PROPERTIES)
    return result


def encoded(values):
    out={}
    for field,value in values.items():
        kind=PROPERTIES[field]
        if kind=="select":out[field]={"select":{"name":value}}
        elif kind=="url":out[field]={"url":value}
        else:out[field]=text_value(kind,value)
    return out


def plan(current,rows,source):
    known={}
    seen=set()
    counts=Counter({k:0 for k in ("create","update","same","manual","removed","changed_status")})
    actions=[]
    for row in rows:
        page=validated_page_id(row,source)
        if page in seen:raise ProbeError("Automationen: doppelte Notion-Seite")
        seen.add(page)
        old=snapshot(row)
        key=old[KEY]
        if old[FUNKEY]:
            if key or old[TYPE] not in ("Helfer","Benachrichtigung") or not old[FUNKEY].startswith(("helper:", "notify:")):
                raise ProbeError("Automationen: kollidierende Funktions-ID")
            continue
        if not key:
            if old[STATUS] or old[ENT] or old[BODY] or old[LINK] is not None:
                raise ProbeError("Automationen: automatisch verwaltete Felder ohne stabile ID")
            counts["manual"]+=1
            continue
        key=safe_id(key)
        if key in known:raise ProbeError("Automationen: doppelte Notion-Automations-ID")
        if old[TYPE]!="Automation" or old[STATUS] not in STATES:
            raise ProbeError("Automationen: unerwartete Zuordnung oder Status")
        known[key]=(page,old)
    if not current and any(old[STATUS]!=ABSENT for _,old in known.values()):
        raise ProbeError("Automationen: leeres aktuelles Register; keine Entfernungen")
    for key,desired in sorted(current.items()):
        if key not in known:
            actions.append(("create",None,None,encoded(desired)))
            counts["create"]+=1
        else:
            page,old=known[key]
            changes={f:v for f,v in desired.items() if old[f]!=v}
            if changes:
                actions.append(("update",page,old,encoded(changes)))
                counts["update"]+=1
                counts["changed_status"]+=STATUS in changes
            else:counts["same"]+=1
    for key,(page,old) in known.items():
        if key in current:continue
        desired={STATUS:ABSENT,ENT:"",BODY:"Nicht mehr im aktuellen HA-Register vorhanden.",LINK:None}
        changes={f:v for f,v in desired.items() if old[f]!=v}
        if changes:
            actions.append(("update",page,old,encoded(changes)))
            counts["update"]+=1
            counts["removed"]+=old[STATUS]!=ABSENT
        else:counts["same"]+=1
    if len(actions)>MAX_WRITES or counts["create"]>MAX_CREATES or counts["removed"]>min(5,max(2,(len(known)+4)//5)):
        raise ProbeError("Automationen: Sicherheitslimit fuer Aenderungen erreicht")
    return actions,counts


def check_schema(token,source):
    metadata=notion_request(token,source)
    try:
        props=metadata["properties"]
        allowed={o["name"] for o in props[STATUS]["select"]["options"]}
        types={o["name"] for o in props[TYPE]["select"]["options"]}
        if not STATES.issubset(allowed) or "Automation" not in types:raise ValueError
    except (KeyError,TypeError,ValueError):
        raise ProbeError("Automationen: Notion-Auswahloptionen fehlen") from None


def write(token,source,current,actions,plan_fn=plan):
    for operation,page,before,changes in actions:
        if operation=="create":
            fresh,_=plan_fn(current,read_rows(token,source,property_schema=PROPERTIES),source)
            if (operation,page,before,changes) not in fresh:
                raise ProbeError("Automationen: neue Zeile zwischenzeitlich geaendert")
            url=API_BASE+"pages"; method="POST"
            body={"parent":{"type":"data_source_id","data_source_id":source},"properties":changes}
        else:
            row=retrieve_page(token,page,property_schema=PROPERTIES)
            if validated_page_id(row,source)!=page or snapshot(row)!=before:
                raise ProbeError("Automationen: Zeile zwischenzeitlich geaendert")
            url=API_BASE+"pages/"+str(uuid.UUID(page)); method="PATCH"
            body={"properties":changes}
        result=api_request(token,url,method,json.dumps(body,ensure_ascii=False).encode("utf-8"))
        actual=validated_page_id(result,source)
        if page and actual!=page:raise ProbeError("Automationen: unerwartete Seite geschrieben")


def sync(registry,active,configs,entries,devices,areas):
    try:
        with open("/data/options.json",encoding="utf-8") as handle:options=json.load(handle)
        source=(options.get("notion_automations_data_source_id") or "").strip()
        if not source:
            print("Automationen-Sync: keine Notion-Datenquelle konfiguriert.")
            return 0
        token=(options.get("notion_token") or "").strip()
        if not token:raise ProbeError("Automationen: Notion-Token fehlt")
        mode=options.get("notion_automations_sync_mode","dry_run")
        if mode not in ("apply","dry_run"):raise ProbeError("Automationen: ungueltiger Modus")
        base=origin(options["home_assistant_base_url"]) if options.get("home_assistant_base_url") else ""
        current,partial=records(registry,active,configs,entries,devices,areas,base)
        source,rows=read_rows(token,str(uuid.UUID(source)),with_source=True,property_schema=PROPERTIES)
        check_schema(token,source)
        actions,c=plan(current,rows,source)
        print(f"Automationen-Sync - Aktuell: {len(current)}")
        print(f"Automationen-Sync - Teilbeschreibungen / nicht lesbare Logik: {partial}")
        print(f"Automationen-Sync - Neue Eintraege: {c['create']}")
        print(f"Automationen-Sync - Aktualisierungen: {c['update']}")
        print(f"Automationen-Sync - Nicht mehr registriert (Statuswechsel): {c['removed']}")
        print(f"Automationen-Sync - Unveraendert: {c['same']}")
        print(f"Automationen-Sync - Alt-/Handeintraege ausgelassen: {c['manual']}")
        if mode=="dry_run":
            print("Automationen-Sync-Dry-Run: keine Notion-Daten geschrieben.")
            return 0
        write(token,source,current,actions)
        remaining,_=plan(current,read_rows(token,source,property_schema=PROPERTIES),source)
        if remaining:raise ProbeError("Automationen: Abgleich nach Schreiben nicht vollstaendig")
        print(f"Automationen-Sync erfolgreich: {c['create']} neu, {c['update']} aktualisiert; {len(current)} aktuelle Automationen.")
        return 0
    except ProbeError as error:
        print(f"Automationen-Sync fehlgeschlagen: {error}")
        return 1
    except Exception as error:
        print(f"Automationen-Sync abgebrochen: {type(error).__name__}")
        return 1
