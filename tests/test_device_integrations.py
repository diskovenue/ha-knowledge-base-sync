import json
import unittest
from unittest.mock import patch, mock_open
import uuid

import device_integrations as r
from integrations import LOADED, ABSENT
from device_inventory import REGISTERED, PARTIAL, MISSING, DISABLED
from rooms import ProbeError
from test_integrations import entry, row as integration_row

SOURCE = str(uuid.UUID(int=200))
INTEGRATION_SOURCE = str(uuid.UUID(int=201))


def uid(n):
    return str(uuid.UUID(int=n))


PAGES = {"radio": uid(401), "network": uid(402)}
ENTRIES = [entry(1, "radio"), entry(2, "network"), entry(3, "radio")]


def live(n, ids=("1",), disabled=None):
    return {"id": uid(n), "name": "Sensor", "config_entries": list(ids), "disabled_by": disabled}


def row(primary="", aliases="", *, status="", relation=(), n=300):
    fields = {"HA-Geräte-ID": primary, "Weitere HA-Geräte-IDs": aliases,
              "HA-Name": "Sensor", "Gerät": "Sensor"}
    return {"object": "page", "id": uid(n),
            "parent": {"type": "data_source_id", "data_source_id": SOURCE},
            "properties": {
                **{k: {"type": r.PROPERTIES[k], r.PROPERTIES[k]:
                       [{"plain_text": v}] if v else []} for k, v in fields.items()},
                r.DEVICE_STATUS: {"type": "select", "select": {"name": status} if status else None},
                r.RELATION: {"type": "relation", "relation": [{"id": x} for x in relation], "has_more": False},
            }}


def irow(domain, status, n):
    item = integration_row(domain, status, n=n)
    item["parent"]["data_source_id"] = INTEGRATION_SOURCE
    return item


class RelationTests(unittest.TestCase):
    def plan(self, devices, rows, entries=ENTRIES, pages=PAGES):
        return r.plan(devices, entries, rows, SOURCE, pages)

    def test_primary_and_alias_union_deduplication(self):
        actions, counts = self.plan([live(1, ("1", "3")), live(2, ("2", "1"))],
                                    [row(uid(1), uid(2), status=REGISTERED)])
        self.assertEqual(actions[0][2], tuple(sorted(PAGES.values())))
        self.assertEqual(counts["multi"], 1)
        self.assertEqual(counts["added_links"], 2)

    def test_idempotence_order_independent(self):
        actions, counts = self.plan([live(1, ("2", "1"))],
            [row(uid(1), status=REGISTERED, relation=tuple(reversed(sorted(PAGES.values()))))])
        self.assertEqual(actions, [])
        self.assertEqual(counts["unchanged"], 1)

    def test_deleted_alias_partial_and_missing_all(self):
        for devices, status, expected in (
                ([live(1)], PARTIAL, (PAGES["radio"],)),
                ([live(3)], MISSING, ())):
            actions, counts = self.plan(devices, [
                row(uid(1), uid(2), status=status, relation=tuple(PAGES.values()))])
            self.assertEqual(actions[0][2], expected)
            self.assertGreater(counts["removed_links"], 0)

    def test_missing_primary_present_alias(self):
        actions, counts = self.plan([live(2, ("2",))],
                                    [row(uid(1), uid(2), status=PARTIAL)])
        self.assertEqual(actions[0][2], (PAGES["network"],))
        self.assertEqual(counts["partial"], 1)

    def test_disabled_device_still_registered_relation(self):
        actions, _ = self.plan([live(1, disabled="user")], [row(uid(1), status=DISABLED)])
        self.assertEqual(actions[0][2], (PAGES["radio"],))

    def test_empty_config_entries_clear_explicitly(self):
        a, counts = self.plan([live(1, ())],
                              [row(uid(1), status=REGISTERED, relation=(PAGES["radio"],))])
        self.assertEqual(a[0][2], ())
        self.assertEqual(counts["empty"], 1)

    def test_unknown_config_reference_blocks(self):
        with self.assertRaises(ProbeError):
            self.plan([live(1, ("unknown",))], [row(uid(1), status=REGISTERED)])

    def test_ignore_discovery_not_in_links(self):
        a, counts = self.plan([live(1, ("1", "4"))], [row(uid(1), status=REGISTERED)],
                              entries=ENTRIES+[entry(4, "ignored", source="ignore")])
        self.assertEqual(a[0][2], (PAGES["radio"],))
        self.assertEqual(counts["ignored_links"], 1)

    def test_manual_rows_unchanged(self):
        a, counts = self.plan([live(1)], [row()])
        self.assertEqual(a, [])
        self.assertEqual(counts["manual"], 1)
        with self.assertRaises(ProbeError):
            self.plan([live(1)], [row(relation=(PAGES["radio"],))])

    def test_stale_membership_status_duplicate_and_truncated_relation_block(self):
        bad = row(uid(1), status=REGISTERED)
        bad["properties"][r.RELATION]["has_more"] = True
        for rows in ([row(uid(1), status=MISSING)],
                     [row(uid(1), status=REGISTERED), row(uid(1), status=REGISTERED, n=301)],
                     [bad]):
            with self.assertRaises(ProbeError):
                self.plan([live(1)], rows)

    def test_large_relation_removal_batch_stops(self):
        devices = [live(n) for n in range(1, 13)]
        rows = [row(uid(n), status=REGISTERED, relation=(PAGES["network"],), n=300+n)
                for n in range(1, 13)]
        with self.assertRaises(ProbeError):
            self.plan(devices, rows)

    def test_integration_index_complete_confirmed_and_unique(self):
        rows = [irow("radio", LOADED, 401), irow("network", LOADED, 402),
                irow("old", ABSENT, 403), irow("", "", 404)]
        self.assertEqual(r.integration_pages(ENTRIES, rows, INTEGRATION_SOURCE), PAGES)
        for bad in (rows[:1], [irow("radio", "", 401), rows[1]],
                    rows+[irow("radio", LOADED, 405)],
                    rows+[irow("old2", LOADED, 406)]):
            with self.assertRaises(ProbeError):
                r.integration_pages(ENTRIES, bad, INTEGRATION_SOURCE)

    def test_dual_relation_target_validation(self):
        d = {"properties": {r.RELATION: {"id": "a", "type": "relation",
            "relation": {"data_source_id": INTEGRATION_SOURCE, "type": "dual_property",
                         "dual_property": {"synced_property_id": "b", "synced_property_name": r.REVERSE}}}}}
        i = {"properties": {r.REVERSE: {"id": "b", "type": "relation",
            "relation": {"data_source_id": SOURCE, "type": "dual_property",
                         "dual_property": {"synced_property_id": "a", "synced_property_name": r.RELATION}}}}}
        with patch.object(r, "notion_request", side_effect=[d, i]):
            r.check_relation_schema("token", SOURCE, INTEGRATION_SOURCE)
        i["properties"][r.REVERSE]["relation"]["dual_property"]["synced_property_id"] = "wrong"
        with patch.object(r, "notion_request", side_effect=[d, i]), self.assertRaises(ProbeError):
            r.check_relation_schema("token", SOURCE, INTEGRATION_SOURCE)

    def test_patch_only_auto_relation_and_guard(self):
        old = row(uid(1), status=REGISTERED)
        actions, _ = self.plan([live(1)], [old])
        with patch.object(r, "retrieve_page", return_value=old), \
             patch.object(r, "api_request", return_value=old) as api:
            self.assertEqual(r.apply("token", SOURCE, actions), 1)
            self.assertEqual(json.loads(api.call_args.args[3]),
                             {"properties": {r.RELATION: {"relation": [{"id": PAGES["radio"]}]}}})
        with patch.object(r, "retrieve_page", return_value=row(uid(1), status=MISSING)), \
             patch.object(r, "api_request") as api, self.assertRaises(ProbeError):
            r.apply("token", SOURCE, actions)
        api.assert_not_called()

    def test_dry_run_never_writes(self):
        options = json.dumps({"notion_token": "token", "notion_devices_data_source_id": SOURCE,
                              "notion_integrations_data_source_id": INTEGRATION_SOURCE})
        irows = [irow("radio", LOADED, 401), irow("network", LOADED, 402)]
        with patch("builtins.open", mock_open(read_data=options)), \
             patch.object(r, "read_rows", side_effect=[(SOURCE, [row(uid(1), status=REGISTERED)]),
                 (INTEGRATION_SOURCE, irows)]), patch.object(r, "check_relation_schema"), \
             patch.object(r, "apply") as writer:
            self.assertEqual(r.sync_device_integrations([live(1)], ENTRIES), 0)
            writer.assert_not_called()

    def test_apply_verifies_readback(self):
        options = json.dumps({"notion_token": "token", "notion_devices_data_source_id": SOURCE,
                              "notion_integrations_data_source_id": INTEGRATION_SOURCE,
                              "notion_device_integrations_mode": "apply"})
        irows = [irow("radio", LOADED, 401), irow("network", LOADED, 402)]
        old = row(uid(1), status=REGISTERED)
        for result, expected in ((old, 1),
                 (row(uid(1), status=REGISTERED, relation=(PAGES["radio"],)), 0)):
            with patch("builtins.open", mock_open(read_data=options)), \
                 patch.object(r, "read_rows", side_effect=[(SOURCE, [old]), (INTEGRATION_SOURCE, irows),
                     irows, irows, [result]]), patch.object(r, "check_relation_schema"), \
                 patch.object(r, "apply", return_value=1):
                self.assertEqual(r.sync_device_integrations([live(1)], ENTRIES), expected)
