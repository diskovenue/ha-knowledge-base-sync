import contextlib
import io
import json
import unittest
from unittest.mock import Mock

import automation_audit as a
from rooms import ProbeError


def reg(key, id, disabled=None):
    return {"entity_id": "automation."+key, "unique_id": id, "platform": "automation", "disabled_by": disabled}


def state(key, id=None, status="on"):
    return {"entity_id": "automation."+key, "state": status, "attributes": {"id": id, "private": "do-not-export"}}


def config(id=None, actions=None):
    return {"id":id, "triggers":[{"trigger":"time","at":"01:00"}], "conditions":[],
            "actions": actions or [{"action":"light.turn_on"}]}


def response(id, result):
    return json.dumps({"id":id,"type":"result","success":True,"result":result})


class AuditTests(unittest.TestCase):
    def test_coverage_including_disabled_and_unregistered(self):
        registry, active = a.index_automations([reg("one","1"), reg("off","2"), reg("disabled","3","user"),
                                                reg("missing","4")],
                                               [state("one","1"),state("off","2","off"),state("yaml")])
        counts = a.summarize(registry, active,
                             lambda key: {"automation.one":config("1"), "automation.off":config("2"),
                                          "automation.yaml":config()}[key])
        for key, n in {"all":5, "on":2,"off":1,"disabled":1,"unavailable":1,"registry_only":2,
                       "runtime_only":1,"readable":3,"stable_id":2,"no_stable_id":1,"structured":3}.items():
            self.assertEqual(counts[key],n)

    def test_nested_notify_and_complex(self):
        step={"choose":[{"conditions":[],"sequence":[{"action":"notify.group","data":{"message":"private"}}]}],
              "default":[{"repeat":{"count":2,"sequence":[{"action":"script.turn_on"}]}}]}
        self.assertEqual(a.action_flags([step]),{"notify","complex"})
        self.assertEqual(a.action_flags([{"action":"light.turn_on","data":{"message":{"action":"notify.fake"}}}]),set())

    def test_blueprint_and_missing_configuration(self):
        registry, active = a.index_automations([reg("a","1"),reg("b","2")],[state("a","1"),state("b","2")])
        c=a.summarize(registry,active,lambda key: {"use_blueprint":{"path":"any"}} if key.endswith(".a") else None)
        self.assertEqual(c["blueprint"],1)
        self.assertEqual(c["missing"],1)

    def test_duplicate_identity_and_schema(self):
        with self.assertRaises(ProbeError):
            a.index_automations([reg("a","1"),reg("a","2")],[])
        with self.assertRaises(ProbeError):
            a.summarize(*a.index_automations([reg("a","1"),reg("b","1")],[state("a","1"),state("b","1")]),
                        lambda key: config("1"))
        with self.assertRaises(ProbeError):
            a.sections({"action":[],"actions":[]})

    def test_legacy_config_keys_and_single_mapping(self):
        result=a.sections({"trigger":{"platform":"time"},"condition":[],"action":{"service":"notify.group"}})
        self.assertEqual([len(s) for s in result],[1,0,1])
        self.assertEqual(a.action_flags(result[2]),{"notify"})

    def test_commands_read_only_and_counts_only(self):
        ws=Mock()
        ws.recv.side_effect=[response(7,[state("a","1"),{"entity_id":"sensor.private","state":"secret"}]),
                             response(8,{"config":config("1",[{"action":"notify.secret","data":{"message":"do-not-export"}}])})]
        with contextlib.redirect_stdout(io.StringIO()) as log:
            self.assertEqual(a.audit(ws,[reg("a","1")],7),0)
        sent=[json.loads(c.args[0]) for c in ws.send.call_args_list]
        self.assertEqual(sent,[{"id":7,"type":"get_states"},{"id":8,"type":"automation/config","entity_id":"automation.a"}])
        self.assertIn("Direkte Notify-Aktionen: 1",log.getvalue())
        for secret in ("do-not-export","notify.secret","sensor.private","automation.a"):
            self.assertNotIn(secret,log.getvalue())
        with self.assertRaises(ProbeError): a.request(ws,9,"call_service")

    def test_not_found_is_distinct_from_error(self):
        ws=Mock()
        ws.recv.return_value=json.dumps({"id":8,"type":"result","success":False,"error":{"code":"not_found","message":"secret"}})
        self.assertIsNone(a.request(ws,8,"automation/config",entity_id="automation.a"))
        ws.recv.return_value=json.dumps({"id":8,"type":"result","success":False,"error":{"code":"unauthorized","message":"secret"}})
        with self.assertRaises(ProbeError): a.request(ws,8,"automation/config",entity_id="automation.a")
