import io
import json
import unittest
from unittest.mock import patch, mock_open

from test_devices import device, did, SOURCE
from test_device_details import AREA_INDEX, AREA_PAGE, AREA_SOURCE, AREAS, area_row, detail_row
from device_inventory import (STOCK_PROPERTIES, STATUS, REGISTERED, PARTIAL, MISSING, DISABLED,
    plan_inventory, apply_inventory, write_action, sync_inventory, check_status_schema)
from rooms import ProbeError

ENTRIES = [{"entry_id": "entry", "domain": "matter"}, {"entry_id": "tracker", "domain": "fritz"},
           {"entry_id": "different", "domain": "mqtt"}, {"entry_id": "hue", "domain": "hue"}]


def stock_row(primary="", aliases="", *, name="", title=None, manufacturer="", model="",
              area=(), status="", page=100):
    r = detail_row(primary, aliases, manufacturer, model, area, page)
    for field, value in (("HA-Name", name), ("Gerät", name if title is None else title)):
        kind = STOCK_PROPERTIES[field]
        r["properties"][field] = {"type": kind, kind: [{"plain_text": value}] if value else []}
    r["properties"][STATUS] = {"type": "select", "select": {"name": status} if status else None}
    return r


def live(n, **kwargs):
    return device(n, **{"name": "Sensor", "manufacturer": "Maker", "model": "Model",
                        "area_id": "garage", **kwargs})


class InventoryTest(unittest.TestCase):
    def plan(self, devices, rows):
        return plan_inventory(devices, ENTRIES, rows, SOURCE, AREA_INDEX)

    def test_create_correct_source_fields_and_idempotence(self):
        actions, counts = self.plan([live(1, name_by_user="Renamed")], [])
        self.assertEqual(counts["create"], 1)
        op, page, before, props = actions[0]
        self.assertEqual((op, page, before), ("create", None, None))
        self.assertEqual(set(props), set(STOCK_PROPERTIES))
        self.assertEqual(props["HA-Geräte-ID"]["rich_text"][0]["text"]["content"], did(1))
        self.assertEqual(props["HA-Name"]["rich_text"][0]["text"]["content"], "Renamed")
        self.assertEqual(props["Bereich"]["relation"], [{"id": AREA_PAGE}])
        self.assertEqual(props[STATUS]["select"]["name"], REGISTERED)
        self.assertEqual(self.plan([live(1, name_by_user="Renamed")],
            [stock_row(did(1), name="Renamed", manufacturer="Maker", model="Model",
                       area=(AREA_PAGE,), status=REGISTERED)])[0], [])

    def test_distinct_same_integration_same_names(self):
        actions, _ = self.plan([live(1), live(2)], [])
        self.assertEqual([a[0] for a in actions], ["create", "create"])

    def test_exclude_nonphysical_and_disabled(self):
        actions, counts = self.plan([
            live(1, entry_type="service"), live(2, disabled_by="user"),
            live(3, config_entries=["tracker"], model="FRITZ!Box Tracked device"),
            live(4, config_entries=["unknown"]), live(5, config_entries=["hue"], model="Room"),
            live(6, name=""), live(7, entry_type="future_logical_type")], [])
        self.assertEqual(actions, [])
        self.assertEqual([counts[x] for x in ("services", "disabled", "network_only", "unclassified")], [2,1,1,3])

    def test_membership_missing_partial_disabled_and_return(self):
        # All missing IDs never indicate physical disposal. Keep rows and patch status.
        cases = [
            ([live(3)], stock_row(did(1), status=REGISTERED), MISSING),
            ([live(2)], stock_row(did(1), did(2), status=REGISTERED), PARTIAL),
            ([live(1, disabled_by="user")], stock_row(did(1), status=REGISTERED), DISABLED),
            ([live(1)], stock_row(did(1), status=MISSING), REGISTERED),
            ([live(1), live(2)], stock_row(did(1), did(2), status=PARTIAL), REGISTERED),
        ]
        for devices, row, expected in cases:
            with self.subTest(expected=expected):
                actions, _ = self.plan(devices, [row])
                status_action = [a for a in actions if a[0] == "status"][0]
                self.assertEqual(status_action[3], {STATUS: {"select": {"name": expected}}})
                self.assertEqual(status_action[1], row["id"])

    def test_legacy_link_requires_confirmed_name_model_area_unique(self):
        legacy = stock_row(name="Sensor", title="Existing", manufacturer="Maker",
                           model="Model", area=(AREA_PAGE,))
        actions, counts = self.plan([live(1)], [legacy])
        self.assertEqual(counts["link"], 1)
        self.assertEqual(actions[0][0:2], ("link", legacy["id"]))
        self.assertEqual(set(actions[0][3]), {"HA-Geräte-ID", STATUS})
        for row in [
            stock_row(title="Sensor", manufacturer="Maker", model="Model", area=(AREA_PAGE,)),
            stock_row(name="Sensor", model="Other", area=(AREA_PAGE,)),
            stock_row(name="Sensor", model="Model"),
            stock_row(name="Sensor", manufacturer="Other maker", model="Model", area=(AREA_PAGE,)),
        ]:
            actions, counts = self.plan([live(1)], [row])
            self.assertEqual(actions, [])
            self.assertEqual(counts["ambiguous"], 1)
        actions, counts = self.plan([live(1), live(2)], [legacy])
        self.assertEqual(actions, [])
        self.assertEqual(counts["ambiguous"], 2)

    def test_legacy_record_without_collision_stays_untouched(self):
        row = stock_row(title="Unrelated", model="Other", page=103)
        actions, _ = self.plan([live(1)], [row])
        self.assertEqual([a[0] for a in actions], ["create"])

    def test_cross_domain_collision_does_not_duplicate(self):
        row = stock_row(did(1), name="Sensor", manufacturer="Maker", model="Model",
                        area=(AREA_PAGE,), status=REGISTERED)
        actions, counts = self.plan([live(1), live(2, config_entries=["different"])], [row])
        self.assertEqual(actions, [])
        self.assertEqual(counts["ambiguous"], 1)
        actions, counts = self.plan([live(1), live(2, config_entries=["different"])], [])
        self.assertEqual(actions, [])
        self.assertEqual(counts["ambiguous"], 2)
        actions, counts = self.plan([live(1), live(2, config_entries=["different"], model="Other", name="Other")], [row])
        self.assertEqual([a[0] for a in actions], ["create"])

    def test_partial_missing_alias_not_replaced(self):
        row = stock_row(did(1), did(2),name="Sensor", manufacturer="Maker",
                        model="Model", area=(AREA_PAGE,), status=REGISTERED)
        actions, counts = self.plan([live(2), live(3, config_entries=["different"])], [row])
        self.assertEqual([a[0] for a in actions], ["status"])
        self.assertEqual(counts["ambiguous"], 1)

    def test_incomplete_or_mass_changes_fail_closed(self):
        for devices, rows in [
            ([], [stock_row(did(1))]),
            ([live(1)], [stock_row(did(1)), stock_row(did(1),page=101)]),
            ([live(1, area_id="unknown")], []),
            ([live(n) for n in range(1,12)], []),
            ([live(10)], [stock_row(did(n),page=100+n,status=REGISTERED) for n in range(1,7)]),
        ]:
            with self.subTest(devices=len(devices), rows=len(rows)):
                with self.assertRaises(ProbeError):
                    self.plan(devices, rows)

    @patch("device_inventory.api_request")
    @patch("device_inventory.retrieve_page")
    def test_status_guard_and_nondeletion(self, retrieve, request):
        row = stock_row(did(1), status=REGISTERED)
        action = self.plan([live(2)], [row])[0][0]
        retrieve.return_value = row
        request.return_value = row
        write_action("test", SOURCE, action)
        self.assertEqual(request.call_args.args[2], "PATCH")
        self.assertEqual(json.loads(request.call_args.args[3]), {"properties": {STATUS: {"select": {"name": MISSING}}}})
        retrieve.return_value = stock_row(did(1), status=DISABLED)
        request.reset_mock()
        with self.assertRaises(ProbeError):
            write_action("test", SOURCE, action)
        request.assert_not_called()

    @patch("device_inventory.api_request")
    def test_create_uses_only_configured_parent_and_allowlist(self, request):
        action = self.plan([live(1)], [])[0][0]
        request.return_value = stock_row(did(1))
        write_action("test", SOURCE, action)
        self.assertEqual(request.call_args.args[2], "POST")
        body = json.loads(request.call_args.args[3])
        self.assertEqual(body["parent"], {"type":"data_source_id", "data_source_id": SOURCE})
        self.assertNotIn("children", body)

    @patch("device_inventory.write_action")
    @patch("device_inventory.read_rows")
    def test_creation_rechecked_prevents_duplicate_after_timeout(self, read, write):
        action = self.plan([live(1)], [])[0]
        read.return_value = [stock_row(did(1),name="Sensor",status=REGISTERED)]
        with self.assertRaises(ProbeError):
            apply_inventory("test", SOURCE, action, [live(1)], ENTRIES, AREA_INDEX)
        write.assert_not_called()

    @patch("device_inventory.notion_request")
    def test_status_options_checked(self, request):
        request.return_value = {"properties": {STATUS: {"select": {"options":
            [{"name": s} for s in (REGISTERED,PARTIAL,MISSING,DISABLED)]}}}}
        check_status_schema("test",SOURCE)
        request.return_value = {"properties": {STATUS: {"select": {"options":[]}}}}
        with self.assertRaises(ProbeError):
            check_status_schema("test",SOURCE)

    @patch("device_inventory.apply_inventory")
    @patch("device_inventory.check_status_schema")
    @patch("device_inventory.check_relation_target")
    @patch("device_inventory.read_rows")
    def test_default_dry_and_apply_postverify(self, read, relation, status_schema, apply):
        options = {"notion_token":"test", "notion_devices_data_source_id":SOURCE,
                   "notion_areas_data_source_id":AREA_SOURCE}
        read.side_effect = [(AREA_SOURCE,[area_row()]),(SOURCE,[])]
        with patch("builtins.open",mock_open(read_data=json.dumps(options))), patch("sys.stdout",new_callable=io.StringIO) as log:
            self.assertEqual(sync_inventory([live(1)], ENTRIES, AREAS),(0,False))
            self.assertNotIn(did(1),log.getvalue())
        apply.assert_not_called()
        options["notion_device_inventory_mode"]="apply"
        read.side_effect = [(AREA_SOURCE,[area_row()]),(SOURCE,[]),
                            [stock_row(did(1),name="Sensor",status=REGISTERED)]]
        from collections import Counter
        apply.return_value=Counter(create=1)
        with patch("builtins.open",mock_open(read_data=json.dumps(options))), patch("sys.stdout",new_callable=io.StringIO):
            self.assertEqual(sync_inventory([live(1)], ENTRIES, AREAS),(0,True))
        apply.assert_called_once()
        read.side_effect = [(AREA_SOURCE,[area_row()]),(SOURCE,[]),[]]
        with patch("builtins.open",mock_open(read_data=json.dumps(options))), patch("sys.stdout",new_callable=io.StringIO):
            self.assertEqual(sync_inventory([live(1)], ENTRIES, AREAS),(1,False))

if __name__ == "__main__":
    unittest.main()
