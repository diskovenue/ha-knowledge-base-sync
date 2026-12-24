import unittest
from unittest.mock import patch, mock_open
import json
import contextlib
import io
import helper_sync as h
import automation_sync as a
from rooms import ProbeError
from test_automation_sync import row, SOURCE, BASE, current

def entry(entity,platform,uid,**extra):
    return {"entity_id":entity,"platform":platform,"unique_id":uid,"disabled_by":None,"device_id":None,**extra}
def state(entity,name,value="on"):
    return {"entity_id":entity,"state":value,"attributes":{"friendly_name":name,"secret":"do_not_export"}}

def example():
    return [entry("input_boolean.season","input_boolean","season",name="Saison"),
            entry("sensor.computed","template","x"),
            entry("sensor.actual","hardware","abc",device_id="actual"),
            entry("notify.my_group","group","group")],[
           state("input_boolean.season","Saison","off"),
           state("sensor.computed","Berechnung","12345"),
           state("sensor.actual","Sensor","6789"),
           state("notify.my_group","Familie"),
           state("input_text.note","Notiz","SECRET_VALUE"),
           state("automation.example","Lichtsteuerung")],{
           "notify":{"group_one":{},"group_two":{},"mobile_app_phone":{},"send_message":{},"notify":{}}},{
           "automation.example":{"alias":"Lichtsteuerung","actions":[
               {"action":"notify.group_one","data":{"message":"SECRET_MESSAGE"}},
               {"action":"switch.turn_on","target":{"entity_id":"input_boolean.season"}},
               {"action":"notify.send_message","target":{"entity_id":"notify.my_group"}}]}}
class InventoryTests(unittest.TestCase):
    def test_select_known_helpers_and_named_actions(self):
        data=h.records(*example(),BASE)
        self.assertEqual(len(data),6)
        by={v[h.ENT]:v for v in data.values()}
        self.assertEqual(by["input_boolean.season"][h.STATUS],"Registriert")
        self.assertEqual(by["input_boolean.season"][h.LINK],BASE+"/config/helpers")
        self.assertIn("Lichtsteuerung",by["input_boolean.season"][h.BODY])
        self.assertIn("Lichtsteuerung",by["notify.group_one"][h.BODY])
        self.assertIn("Notify-Entität",by["notify.my_group"][h.BODY])
        self.assertNotIn("sensor.actual",by)
        self.assertNotIn("notify.mobile_app_phone",by)
        self.assertNotIn("SECRET",str(data))
        self.assertNotIn("12345",str(data))
        self.assertNotIn("do_not_export",str(data))
        self.assertIsNone(by["notify.group_two"][h.LINK])
    def test_stable_ids_with_rename(self):
        e,st,sv,c=example()
        before=h.records(e,st,sv,c)
        e[0]["entity_id"]="input_boolean.new_name"
        st[0]["entity_id"]="input_boolean.new_name"
        after=h.records(e,st,sv,c)
        self.assertEqual(set(before),set(after))
    def test_disabled_and_unavailable(self):
        e,st,sv,c=example()
        e[0]["disabled_by"]="user"
        st[1]["state"]="unavailable"
        data={v[h.ENT]:v for v in h.records(e,st,sv,c).values()}
        self.assertEqual(data["input_boolean.season"][h.STATUS],"Deaktiviert")
        self.assertEqual(data["sensor.computed"][h.STATUS],"Nicht verfügbar")
    def test_bad_inventory_stops(self):
        e,st,sv,c=example()
        with self.assertRaises(ProbeError):h.records(e,st,None,c)
        with self.assertRaises(ProbeError):h.records(e,st+st,sv,c)
        with self.assertRaises(ProbeError):h.records(e,st,{"notify":[]},c)
class SyncTests(unittest.TestCase):
    def test_scopes_are_disjoint_and_idempotent(self):
        data=h.records(*example(),BASE)
        auto,_=current()
        existing=[row(v,i+200) for i,v in enumerate(data.values())]
        auto_row=row(auto["alpha"],100)
        legacy=row({h.TITLE:"Manuell",h.TYPE:"Helfer"},101)
        _,counts=h.plan(data,[auto_row,legacy],SOURCE)
        self.assertEqual(counts["create"],6)
        self.assertEqual(counts["automation"],1)
        self.assertEqual(counts["manual"],1)
        acts,c=h.plan(data,[*existing,auto_row,legacy],SOURCE)
        self.assertEqual(acts,[]);self.assertEqual(c["same"],6)
        acts,c=a.plan(auto,[*existing,auto_row,legacy],SOURCE)
        self.assertEqual(acts,[]);self.assertEqual(c["same"],1)
    def test_removed_marked_only_in_own_scope(self):
        data=h.records(*example(),BASE)
        old=[row(v,i+200) for i,v in enumerate(data.values())]
        key=next(iter(data)); now={k:v for k,v in data.items() if k!=key}
        acts,c=h.plan(now,old,SOURCE)
        self.assertEqual(c["removed"],1)
        self.assertEqual(acts[0][3][h.STATUS],{"select":{"name":h.ABSENT}})
        self.assertEqual(acts[0][3][h.LINK],{"url":None})
        with self.assertRaises(ProbeError):h.plan({},old,SOURCE)
    def test_duplicate_and_conflicting_identity_rejected(self):
        data=h.records(*example(),BASE)
        item=next(iter(data.values()))
        with self.assertRaises(ProbeError):h.plan(data,[row(item),row(item,201)],SOURCE)
        mixed=row({**item,a.KEY:"alpha"})
        with self.assertRaises(ProbeError):h.plan(data,[mixed],SOURCE)
        with self.assertRaises(ProbeError):a.plan({},[mixed],SOURCE)
    def test_dry_run_no_write(self):
        e,st,sv,c=example()
        options={"notion_automations_data_source_id":SOURCE,"notion_token":"token","home_assistant_base_url":BASE}
        metadata={"properties":{h.STATUS:{"select":{"options":[{"name":v} for v in h.STATES]}},h.TYPE:{"select":{"options":[{"name":"Helfer"},{"name":"Benachrichtigung"}]}}}}
        with patch("builtins.open",mock_open(read_data=json.dumps(options))),patch.object(h,"request",side_effect=[st,sv]),patch.object(h,"read_rows",return_value=(SOURCE,[])),patch.object(h,"notion_request",return_value=metadata),patch.object(h,"write") as w,contextlib.redirect_stdout(io.StringIO()) as log:
            self.assertEqual(h.sync(None,e,c),0);w.assert_not_called()
            self.assertIn("Neue Eintraege: 6",log.getvalue())
            self.assertNotIn("SECRET",log.getvalue())
