"""Conservative German summaries of supported HA automation structures.
Never interpret templates or copy raw config, arbitrary service data or messages.
"""
import re
from automation_audit import sections
from rooms import ProbeError

ENTITY = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
SIMPLE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
CLOCK = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?")
DURATION = re.compile(r"[+-]?\d{1,3}:[0-5]\d:[0-5]\d")
NUMBER = re.compile(r"-?\d{1,10}(?:\.\d{1,6})?")
SAFE_STATES = {"on":"ein/aktiv", "off":"aus/inaktiv", "open":"offen", "closed":"geschlossen",
               "home":"zu Hause", "not_home":"nicht zu Hause", "unavailable":"nicht verfügbar",
               "unknown":"unbekannt", "idle":"Leerlauf", "playing":"Wiedergabe", "paused":"pausiert",
               "locked":"verriegelt", "unlocked":"entriegelt", "above_horizon":"über dem Horizont",
               "below_horizon":"unter dem Horizont", "true":"wahr", "false":"falsch"}
DAYS = {"mon":"Mo", "tue":"Di", "wed":"Mi", "thu":"Do", "fri":"Fr", "sat":"Sa", "sun":"So"}

def listify(value):
    return value if isinstance(value, list) else [value] if value is not None else []

class Describe:
    def __init__(self, names, devices, areas):
        self.names, self.devices, self.areas = names, devices, areas
        self.partial = False
        self.triggers = {}
        self.nodes = 0

    def unclear(self, text):
        self.partial = True
        return text + " (Details in HA)"

    def name(self, value, kind="entity_id"):
        if not isinstance(value, str):
            return self.unclear("dynamisches Ziel")
        if kind == "entity_id" and ENTITY.fullmatch(value):
            return self.names.get(value) or value
        index = self.devices if kind == "device_id" else self.areas if kind == "area_id" else {}
        if value in index:
            return index[value]
        return self.unclear("nicht aufgelöstes Ziel")

    def targets(self, item, data=False):
        target = item.get("target", {})
        if not isinstance(target, dict):
            return self.unclear("dynamische Zielauswahl")
        chunks = []
        sources = [item, target]
        if data and isinstance(item.get("data"), dict):
            sources.append(item["data"])
        for src in sources:
            for field in ("entity_id", "device_id", "area_id"):
                chunks.extend(self.name(v, field) for v in listify(src.get(field)))
        if set(target) - {"entity_id","device_id","area_id"}:
            chunks.append(self.unclear("weitere Zielauswahl"))
        return ", ".join(dict.fromkeys(chunks))

    def values(self, value):
        out = []
        for v in listify(value):
            if isinstance(v, str) and v in SAFE_STATES:
                out.append(SAFE_STATES[v])
            elif isinstance(v, (int,float,str)) and not isinstance(v,bool) and NUMBER.fullmatch(str(v)):
                out.append(str(v))
            elif isinstance(v, bool):
                out.append("wahr" if v else "falsch")
            else:
                out.append(self.unclear("festgelegter Zustand"))
        return " oder ".join(out) if out else self.unclear("festgelegter Zustand")

    def duration(self, value):
        if isinstance(value, (int,float)) and not isinstance(value,bool) and NUMBER.fullmatch(str(value)):
            return str(value)+" Sekunden"
        if isinstance(value,str) and DURATION.fullmatch(value):
            return value+" (Std:Min:Sek)"
        if isinstance(value,dict) and value and set(value) <= {"hours","minutes","seconds","milliseconds"}:
            units={"hours":"Std.", "minutes":"Min.", "seconds":"Sek.", "milliseconds":"ms"}
            if all(isinstance(v,(int,float)) and not isinstance(v,bool) and NUMBER.fullmatch(str(v)) for v in value.values()):
                return " ".join(f"{value[k]} {units[k]}" for k in units if k in value)
        return self.unclear("definierte Dauer")

    def sun_event(self,event,offset=None):
        label={"sunrise":"Sonnenaufgang","sunset":"Sonnenuntergang"}[event]
        if offset is None:return label
        seconds=None
        if isinstance(offset,(int,float)) and not isinstance(offset,bool) and NUMBER.fullmatch(str(offset)):
            seconds=offset
        elif isinstance(offset,str) and DURATION.fullmatch(offset):
            hours,minutes,secs=map(int,offset.lstrip("+-").split(":"))
            seconds=(hours*3600+minutes*60+secs)*(-1 if offset.startswith("-") else 1)
        if seconds is None:return label+" mit "+self.unclear("dynamischem Zeitversatz")
        if seconds==0:return label
        value=abs(seconds)
        duration=f"{value/60:g} Min." if value%60==0 else f"{value:g} Sek."
        return duration+(" vor " if seconds<0 else " nach ")+label

    def clock(self, value):
        out=[]
        for v in listify(value):
            if isinstance(v,str) and CLOCK.fullmatch(v):
                out.append((v[:5] if v.endswith(":00") and len(v)==8 else v)+" Uhr")
            elif isinstance(v,str) and ENTITY.fullmatch(v):
                out.append("Zeit aus "+self.name(v))
            else:
                out.append(self.unclear("definierte Zeit"))
        return " oder ".join(out) or self.unclear("definierte Zeit")

    def tick(self, item, depth):
        self.nodes += 1
        if self.nodes > 100 or depth > 12:
            return self.unclear("Weiterer Ablauf")
        if not isinstance(item,dict):
            return self.unclear("Nicht unterstützte Logik")
        if item.get("enabled") is False:
            return "Deaktivierter Schritt (wird übersprungen)"
        if item.get("enabled",True) is not True:
            self.partial=True
            return self.unclear("Dynamisch aktivierter Schritt")
        return ""

    def extra(self,item,known):
        if set(item)-set(known)-{"alias","id","enabled","metadata"}:
            self.partial=True

    def threshold(self,item):
        terms=[]
        for key,label in (("above","über"),("below","unter")):
            if key in item:
                v=item[key]
                if isinstance(v,(str,int,float)) and not isinstance(v,bool) and NUMBER.fullmatch(str(v)):
                    terms.append(label+" "+str(v))
                elif isinstance(v,str) and ENTITY.fullmatch(v):
                    terms.append(label+" "+self.name(v))
                else: terms.append(self.unclear("dynamischer Grenzwert"))
        return " und ".join(terms) or self.unclear("definierter Grenzwert")

    def trigger(self,item,depth=0):
        skip=self.tick(item,depth)
        if skip:return skip
        t=item.get("trigger",item.get("platform"))
        target=self.targets(item) or self.unclear("definierte Entität") if t in ("state","numeric_state","device") else ""
        if t=="time":
            self.extra(item,{"trigger","platform","at","weekday"})
            text=self.clock(item.get("at"))
            if "weekday" in item: text+="; "+self.weekdays(item["weekday"])
        elif t=="sun" and item.get("event") in ("sunrise","sunset"):
            self.extra(item,{"trigger","platform","event","offset"})
            text=self.sun_event(item["event"],item.get("offset"))
        elif t=="homeassistant" and item.get("event") in ("start","shutdown"):
            self.extra(item,{"trigger","platform","event"})
            text={"start":"Start von Home Assistant","shutdown":"Herunterfahren von Home Assistant"}[item["event"]]
        elif t=="state":
            self.extra(item,{"trigger","platform","entity_id","from","to","for","attribute","target"})
            text=target+" ändert den Zustand"
            if "attribute" in item: text=target+" ändert ein Attribut"; self.partial=True
            if "from" in item and item["from"] is not None:text+=" von "+self.values(item["from"])
            if "to" in item and item["to"] is not None:text+=" auf "+self.values(item["to"])
            if "for" in item:text+="; bleibt so für "+self.duration(item["for"])
        elif t=="numeric_state":
            self.extra(item,{"trigger","platform","entity_id","above","below","for","target"})
            threshold=self.threshold(item)
            if "below" in item and "above" not in item and threshold.startswith("unter "):
                text=target+" fällt "+threshold
            elif "above" in item and "below" not in item and threshold.startswith("über "):
                text=target+" steigt "+threshold
            else:
                text=target+" wechselt in den Bereich "+threshold
            if "for" in item:text+="; bleibt dort für "+self.duration(item["for"])
        elif t=="time_pattern":
            self.extra(item,{"trigger","platform","hours","minutes","seconds"})
            parts=[]
            for field,label in (("hours","Stunden"),("minutes","Minuten"),("seconds","Sekunden")):
                if field in item:
                    val=str(item[field])
                    parts.append(label+" "+val if re.fullmatch(r"\*|/?\d{1,2}",val) else self.unclear("Zeitmuster"))
            text="Zeitmuster: "+", ".join(parts) if parts else self.unclear("Zeitmuster")
        elif t=="device":text=self.unclear("Geräteauslöser: "+target)
        elif t=="template":text=self.unclear("Auslöser gemäß Vorlage")
        elif t=="event":text=self.unclear("Definiertes Ereignis")
        else:text=self.unclear("Spezieller Auslöser")
        return text

    def weekdays(self,value):
        vals=listify(value)
        return ", ".join(DAYS[v] for v in vals) if vals and all(isinstance(v,str) and v in DAYS for v in vals) else self.unclear("definierte Wochentage")

    def conditions(self,items,depth=0,join=" und "):
        return join.join(self.condition(v,depth+1) for v in listify(items)) or "keine zusätzliche Bedingung"

    def condition(self,item,depth=0):
        skip=self.tick(item,depth)
        if skip:return skip
        t=item.get("condition")
        if t in ("and","or","not"):
            self.extra(item,{"condition","conditions"})
            return ("Nicht " if t=="not" else "")+"("+self.conditions(item.get("conditions"),depth," oder " if t in ("or","not") else " und ")+")"
        if t=="trigger":
            self.extra(item,{"condition","id"})
            descriptions=[]
            for x in listify(item.get("id")):
                if isinstance(x,str) and x in self.triggers:descriptions.extend(self.triggers[x])
                else:descriptions.append(self.unclear("definierter Auslöser"))
            return "ausgelöst durch "+(" oder ".join(descriptions) or self.unclear("definierter Auslöser"))
        if t in ("state","numeric_state"):
            target=self.targets(item) or self.unclear("definierte Entität")
            self.extra(item,{"condition","entity_id","target","state","above","below","for","match"})
            text=target+(" ist "+self.values(item.get("state")) if t=="state" else " liegt "+self.threshold(item))
            if item.get("match")=="any":text+=" (mindestens eine Entität)"
            if "for" in item:text+=" seit "+self.duration(item["for"])
            return text
        if t=="time":
            self.extra(item,{"condition","after","before","weekday"})
            if "after" in item and "before" in item:
                after,before=item["after"],item["before"]
                known=all(isinstance(v,str) and CLOCK.fullmatch(v) for v in (after,before))
                spans_midnight=known and (after+":00" if len(after)==5 else after)>=(before+":00" if len(before)==5 else before)
                suffix=" (über Mitternacht)" if spans_midnight else " (ggf. über Mitternacht)" if not known else ""
                parts=["Zeitfenster von "+self.clock(after)+" bis "+self.clock(before)+suffix]
            else:
                parts=[("nach " if field=="after" else "vor ")+self.clock(item[field]) for field in ("after","before") if field in item]
            if "weekday" in item:parts.append(self.weekdays(item["weekday"]))
            return " und ".join(parts) or self.unclear("Zeitbedingung")
        if t=="sun":
            self.extra(item,{"condition","after","before","after_offset","before_offset"})
            parts=[]
            for field in ("after","before"):
                if item.get(field) in ("sunrise","sunset"):
                    event=self.sun_event(item[field],item.get(field+"_offset"))
                    p=("nach " if field=="after" else "vor ")+event
                    if item.get(field+"_offset") is not None and (event.startswith(tuple("0123456789")) or "Zeitversatz" in event):
                        p=("nach " if field=="after" else "vor ")+"dem Zeitpunkt "+event
                    parts.append(p)
            return " und ".join(parts) or self.unclear("Sonnenstandsbedingung")
        if t=="device":return self.unclear("Gerätebedingung: "+(self.targets(item) or "Gerät"))
        if t=="template":return self.unclear("Bedingung gemäß Vorlage")
        return self.unclear("Spezielle Bedingung")

    def actions(self,items,depth=0):
        return "; danach ".join(self.action(v,depth+1) for v in listify(items)) or "keine Aktion"

    def action(self,item,depth=0):
        skip=self.tick(item,depth)
        if skip:return skip
        if "choose" in item:
            self.extra(item,{"choose","default"})
            parts=[]
            for choice in listify(item["choose"]):
                if not isinstance(choice,dict):parts.append(self.unclear("Spezielle Verzweigung"));continue
                parts.append("wenn "+self.conditions(choice.get("conditions"),depth)+" → "+self.actions(choice.get("sequence"),depth))
            if "default" in item:parts.append("sonst → "+self.actions(item["default"],depth))
            return "Erste passende Alternative: "+"; ".join(parts)
        if "if" in item:
            self.extra(item,{"if","then","else"})
            result="Wenn "+self.conditions(item["if"],depth)+" → "+self.actions(item.get("then"),depth)
            if "else" in item:result+="; sonst → "+self.actions(item["else"],depth)
            return result
        if "condition" in item:return "Nur fortfahren, wenn "+self.condition(item,depth)
        if "delay" in item:
            self.extra(item,{"delay"});return "Warten: "+self.duration(item["delay"])
        if "stop" in item:
            self.extra(item,{"stop"});return "Ablauf beenden"
        if "parallel" in item:
            self.extra(item,{"parallel"})
            return "Parallel: "+"; ".join(self.action(x,depth+1) for x in listify(item["parallel"]))
        if "sequence" in item:
            self.extra(item,{"sequence"});return self.actions(item["sequence"],depth)
        if "repeat" in item:
            r=item["repeat"]
            if isinstance(r,dict) and isinstance(r.get("count"),int) and not isinstance(r["count"],bool):
                return "Wiederhole "+str(r["count"])+"-mal: "+self.actions(r.get("sequence"),depth)
            return self.unclear("Dynamische Wiederholung")
        service=item.get("action",item.get("service"))
        if isinstance(service,str) and ENTITY.fullmatch(service):
            domain,method=service.split(".")
            target=self.targets(item,data=True)
            data=item.get("data",{})
            self.extra(item,{"action","service","target","data","entity_id","device_id","area_id"})
            if domain=="hassio" and method in ("app_start","addon_start"):
                key="app" if method=="app_start" else "addon"
                slug=data.get(key) if isinstance(data,dict) else None
                if isinstance(slug,str) and re.fullmatch(r"(?:[a-f0-9]{8}_|local_)?knowledge_base_sync",slug) and set(data)=={key} and not target and not item.get("target"):
                    return "Knowledge Base Sync starten"
                return self.unclear("Home-Assistant-App starten")
            if domain=="notify":
                # Never copy text, title, payload, addresses, recipients or template code.
                return "Benachrichtigung über "+service+((" an "+target) if target else "")+" (Inhalt in HA)"
            if domain in ("light","switch","input_boolean","automation","fan","media_player","climate","cover") and method in ("turn_on","turn_off","toggle","open_cover","close_cover","stop_cover"):
                labels={"turn_on":"einschalten","turn_off":"ausschalten","toggle":"umschalten","open_cover":"öffnen","close_cover":"schließen","stop_cover":"anhalten"}
                text=(target or self.unclear("Ziel"))+" "+labels[method]
                if not isinstance(data,dict) or set(data)-{"entity_id","device_id","area_id"}:text+="; "+self.unclear("weitere Parameter")
                return text
            if domain=="script":return self.unclear("Skript "+(target or self.name(service))+" ausführen")
            if domain=="scene" and method=="turn_on":return "Szene "+(target or self.unclear("Ziel"))+" aktivieren"
            return self.unclear("HA-Aktion "+service+((" für "+target) if target else ""))
        if "device_id" in item:return self.unclear("Geräteaktion: "+self.targets(item))
        if "wait_for_trigger" in item or "wait_template" in item:return self.unclear("Auf Bedingung oder Auslöser warten")
        return self.unclear("Spezieller Aktionsschritt")


def describe(config,names,devices,areas):
    if config is None:return "Konfiguration derzeit nicht lesbar; Details in Home Assistant.",False
    if "use_blueprint" in config:return "Blueprint-basierter Ablauf; Logik und Eingaben in Home Assistant.",False
    try:
        triggers,conditions,actions=sections(config)
    except ProbeError:
        return "Automatische Beschreibung nicht möglich. Details in Home Assistant.",False
    d=Describe(names,devices,areas)
    if not any(k in config for k in ("action","actions")):d.partial=True
    descriptions=[]
    for i,t in enumerate(triggers):
        text=d.trigger(t)
        if t.get("enabled") is False:continue
        descriptions.append(text)
        key=t.get("id",str(i))
        if isinstance(key,str):d.triggers.setdefault(key,[]).append(text)
    when=" oder ".join(descriptions) or "Keine aktivierten automatischen Auslöser"
    body="Wenn: "+when+"\nBedingungen: "+d.conditions(conditions)+"\nDann: "+d.actions(actions)
    if len(body)>1700:
        body=body[:1650].rsplit(" ",1)[0]+" …"
        d.partial=True
    if d.partial:body+="\nTeilbeschreibung: weitere Details im HA-Editor."
    return body,not d.partial
