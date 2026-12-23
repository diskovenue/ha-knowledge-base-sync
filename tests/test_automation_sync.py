import contextlib
import io
import json
import unittest
from unittest.mock import patch, mock_open
import uuid

import automation_description as d
import automation_sync as s
from rooms import ProbeError

SOURCE=str(uuid.UUID(int=101))
BASE="https://ha.example.org"
ENT="automation.lights"

def config(id="alpha", triggers=None, conditions=None, actions=None):
    return {"id":id,"alias":"Licht","triggers":triggers or [{"trigger":"time","at":"06:30:00","id":"morning"}],
            "conditions":conditions or [],"actions":actions or [{"action":"switch.turn_on","target":{"entity_id":"switch.lights"}}]}

def current(c=None,status="on",name="Licht"):
    e={ENT:{"entity_id":ENT,"platform":"automation","unique_id":"alpha","disabled_by":None,"name":name}}
    active={ENT:{"state":status,"id":"alpha","name":name}}
    entries=[*e.values(),{"entity_id":"switch.lights","name":"Fensterlicht"},{"entity_id":"input_boolean.season","name":"Saison"}]
    return s.records(e,active,{ENT:c if c is not None else config()},entries,[],[],BASE)

def row(values, n=200):
    p={}
    for k,t in s.PROPERTIES.items():
        v=values.get(k)
        if t=="select":p[k]={"type":t,t:{"name":v} if v else None}
        elif t=="url":p[k]={"type":t,t:v}
        else:p[k]={"type":t,t:[{"plain_text":v}] if v else []}
    return {"object":"page","id":str(uuid.UUID(int=n)),
            "parent":{"type":"data_source_id","data_source_id":SOURCE},"properties":p}

class DescriptionTests(unittest.TestCase):
    def test_schedule_with_branch_and_notification(self):
        c=config(triggers=[{"trigger":"sun","event":"sunset","offset":"-00:15:00","id":"sun"},
                           {"trigger":"time","at":"23:00:00","id":"off"}],
                 conditions=[{"condition":"state","entity_id":"input_boolean.season","state":"on"}],
                 actions=[{"choose":[{"conditions":[{"condition":"trigger","id":"sun"}],"sequence":[{"action":"switch.turn_on","target":{"entity_id":"switch.lights"}}]},
                                     {"conditions":[{"condition":"trigger","id":"off"}],"sequence":[{"action":"switch.turn_off","target":{"entity_id":"switch.lights"}}]}]},
                          {"action":"notify.group","data":{"message":"SECRET","title":"PRIVATE"}}])
        out,partial=current(c)
        text=out["alpha"][s.BODY]
        for word in ("Sonnenuntergang","15 Min. vor","23:00 Uhr","Saison","Fensterlicht einschalten","Fensterlicht ausschalten","notify.group"):self.assertIn(word,text)
        self.assertNotIn("SECRET",text)
        self.assertNotIn("PRIVATE",text)
        self.assertEqual(partial,0)

    def test_threshold_direction_and_clock(self):
        for bounds,expected in [({"below":3},"fällt unter 3"),({"above":7},"steigt über 7"),({"above":2,"below":7},"wechselt in den Bereich über 2 und unter 7")]:
            text,complete=d.describe(config(triggers=[{"trigger":"numeric_state","entity_id":"sensor.test","for":{"minutes":15},**bounds}]),{}, {}, {})
            self.assertTrue(complete)
            self.assertIn(expected,text)
            self.assertIn("15 Min.",text)

    def test_app_start_recognizes_only_static_own_app(self):
        for method,key in [("app_start","app"),("addon_start","addon")]:
            for slug in ["knowledge_base_sync","local_knowledge_base_sync","0123abcd_knowledge_base_sync"]:
                text,complete=d.describe(config(actions=[{"action":"hassio."+method,"data":{key:slug}}]),{}, {}, {})
                self.assertTrue(complete)
                self.assertIn("Knowledge Base Sync starten",text)
            text,complete=d.describe(config(actions=[{"action":"hassio."+method,"data":{key:"{{ secret }}"}}]),{}, {}, {})
            self.assertFalse(complete)
            self.assertIn("Home-Assistant-App starten",text)
            self.assertNotIn("secret",text)

    def test_time_windows_and_sun_offsets(self):
        c=config(conditions=[{"condition":"time","after":"06:30:00","before":"12:00:00"},{"condition":"time","after":"22:00","before":"01:00"},{"condition":"sun","after":"sunset","after_offset":"-01:00:00"}])
        text,complete=d.describe(c,{}, {}, {})
        self.assertTrue(complete)
        self.assertIn("06:30 Uhr bis 12:00 Uhr und",text)
        self.assertIn("22:00 Uhr bis 01:00 Uhr (über Mitternacht)",text)
        self.assertIn("nach dem Zeitpunkt 60 Min. vor Sonnenuntergang",text)

    def test_template_and_unknown_parameters_labeled_without_leak(self):
        c=config(conditions=[{"condition":"template","value_template":"{{ SECRET }}"}],
                 actions=[{"action":"switch.turn_on","target":{"entity_id":"switch.lights"},"data":{"token":"SecretToken"}}])
        out,partial=current(c)
        self.assertEqual(partial,1)
        self.assertIn("Teilbeschreibung",out["alpha"][s.BODY])
        self.assertNotIn("SECRET",out["alpha"][s.BODY])
        self.assertNotIn("SecretToken",out["alpha"][s.BODY])

    def test_disabled_steps_no_false_execution(self):
        c=config(actions=[{"action":"notify.group","enabled":False}])
        out,_=current(c)
        self.assertIn("übersprungen",out["alpha"][s.BODY])
        self.assertNotIn("Benachrichtigung",out["alpha"][s.BODY])

    def test_blueprint_and_missing(self):
        for c in (None,{"use_blueprint":{"input":{"password":"secret"}}}):
            text,complete=d.describe(c,{}, {}, {})
            self.assertFalse(complete); self.assertNotIn("secret",text)

    def test_shared_trigger_ids(self):
        c=config(triggers=[{"trigger":"time","at":"06:30:00","id":"on"},
                           {"trigger":"sun","event":"sunset","id":"on"}],
                 conditions=[{"condition":"trigger","id":"on"}])
        text,complete=d.describe(c,{}, {}, {})
        self.assertTrue(complete)
        self.assertIn("ausgelöst durch 06:30 Uhr oder Sonnenuntergang",text)

class SyncTests(unittest.TestCase):
    def test_create_idempotence_and_legacy_preserved(self):
        data,_=current()
        legacy=row({s.TITLE:"Licht",s.TYPE:"Automation"},201)
        actions,c=s.plan(data,[legacy],SOURCE)
        self.assertEqual(c["create"],1);self.assertEqual(c["manual"],1)
        self.assertEqual(actions[0][3][s.LINK]["url"],BASE+"/config/automation/edit/alpha")
        a,c=s.plan(data,[legacy,row(data["alpha"])],SOURCE)
        self.assertEqual(a,[]);self.assertEqual(c["same"],1)

    def test_rename_and_status_update_preserve_identity(self):
        old,_=current()
        new,_=current(name="Umbenannt",status="off")
        a,c=s.plan(new,[row(old["alpha"])],SOURCE)
        self.assertEqual(c["update"],1)
        self.assertEqual(set(a[0][3]),{s.TITLE,s.STATUS})
        self.assertEqual(a[0][3][s.STATUS],{"select":{"name":"Ausgeschaltet"}})

    def test_missing_marks_and_clears(self):
        data,_=current()
        retired={**data["alpha"],s.KEY:"beta",s.ENT:"automation.retired"}
        a,c=s.plan(data,[row(data["alpha"]),row(retired,201)],SOURCE)
        self.assertEqual(c["removed"],1)
        self.assertEqual(a[0][3][s.STATUS],{"select":{"name":s.ABSENT}})
        self.assertEqual(a[0][3][s.LINK],{"url":None})
        with self.assertRaises(ProbeError):s.plan({},[row(data["alpha"])],SOURCE)

    def test_bad_ids_and_duplicate_pages(self):
        data,_=current()
        for rows in ([row(data["alpha"]),row(data["alpha"],201)],[row(data["alpha"]),row(data["alpha"])],
                     [row({s.TITLE:"manual",s.LINK:BASE})]):
            with self.assertRaises(ProbeError):s.plan(data,rows,SOURCE)
        with self.assertRaises(ProbeError):
            current(config(id="wrong"))

    def test_guard_before_update_and_patch_fields(self):
        old,_=current(); new,_=current(name="Renamed")
        original=row(old["alpha"])
        a,_=s.plan(new,[original],SOURCE)
        with patch.object(s,"retrieve_page",return_value=original),patch.object(s,"api_request",return_value=original) as w:
            s.write("TOKEN",SOURCE,new,a)
            self.assertEqual(set(json.loads(w.call_args.args[3])["properties"]),{s.TITLE})
        with patch.object(s,"retrieve_page",return_value=row(new["alpha"])),patch.object(s,"api_request") as w:
            with self.assertRaises(ProbeError):s.write("TOKEN",SOURCE,new,a)
            w.assert_not_called()

    def test_dry_run_no_write(self):
        opts={"notion_automations_data_source_id":SOURCE,"notion_token":"token","home_assistant_base_url":BASE}
        e={ENT:{"entity_id":ENT,"platform":"automation","unique_id":"alpha","disabled_by":None}}
        st={ENT:{"state":"on","id":"alpha"}}
        with patch("builtins.open",mock_open(read_data=json.dumps(opts))),patch.object(s,"read_rows",return_value=(SOURCE,[])),patch.object(s,"check_schema"),patch.object(s,"write") as w,contextlib.redirect_stdout(io.StringIO()) as log:
            self.assertEqual(s.sync(e,st,{ENT:config()},list(e.values()),[],[]),0)
            w.assert_not_called()
            self.assertIn("Neue Eintraege: 1",log.getvalue())
            self.assertNotIn(BASE,log.getvalue())
