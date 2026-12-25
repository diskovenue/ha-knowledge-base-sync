import copy
import contextlib
import io
import json
import unittest
from unittest.mock import patch, mock_open

import ha_labels as h
from rooms import ProbeError
from test_device_integrations import SOURCE, ENTRIES, live, row, uid
from test_ha_links import AREA_SOURCE, area
from device_inventory import REGISTERED, PARTIAL, MISSING

LABELS = [{"label_id": "safety", "name": "Sicherheit"},
          {"label_id": "lights", "name": "Beleuchtung"}]
NAMES = h.label_names(LABELS)
AREAS = [{"area_id": "living_room", "name": "Room", "labels": ["safety"]}]


def label_row(r, *names):
    r["properties"][h.LABEL] = {"type": "multi_select", "multi_select": [{"name": n} for n in names]}
    return r


def device(n, *ids):
    r = live(n)
    r["labels"] = list(ids)
    return r


class LabelsTests(unittest.TestCase):
    def test_exact_names_and_casefold_duplicates(self):
        self.assertEqual(NAMES, {"safety": "Sicherheit", "lights": "Beleuchtung"})
        for invalid in [LABELS + [{"label_id": "other", "name": "sicherheit"}],
                        [{"label_id": "bad", "name": "A,B"}],
                        [{"label_id": "bad", "name": " " }]]:
            with self.assertRaises(ProbeError):
                h.label_names(invalid)

    def test_areas_diff_clear_manual(self):
        actions, counts = h.plan_areas(AREAS, NAMES,
            [label_row(area("living_room"), "Beleuchtung"),
             label_row(area("old", 501), "Sicherheit"), label_row(area("", 502))], AREA_SOURCE)
        self.assertEqual([x[2] for x in actions], [("Sicherheit",), ()])
        self.assertEqual(counts["manual"], 1)
        self.assertEqual(counts["cleared"], 1)

    def test_areas_unknown_and_missing_labels(self):
        for reg in [[{"area_id": "living_room", "name": "Room"}],
                    [{"area_id": "living_room", "name": "Room", "labels": ["unknown"]}],
                    [{"area_id": "living_room", "name": "Room", "labels": ["safety", "safety"]}]]:
            with self.assertRaises(ProbeError):
                h.plan_areas(reg, NAMES, [label_row(area("living_room"))], AREA_SOURCE)
        with self.assertRaises(ProbeError):
            h.plan_areas(AREAS, NAMES, [], AREA_SOURCE)

    def test_device_union_idempotence_and_missing(self):
        d = [device(1, "safety"), device(2, "lights", "safety")]
        mapped = label_row(row(uid(1), uid(2), status=REGISTERED))
        actions, _ = h.plan_devices(d, ENTRIES, NAMES, [mapped], SOURCE)
        self.assertEqual(actions[0][2], ("Beleuchtung", "Sicherheit"))
        mapped = label_row(mapped, "Sicherheit", "Beleuchtung")
        self.assertEqual(h.plan_devices(d, ENTRIES, NAMES, [mapped], SOURCE)[0], [])
        partial = label_row(row(uid(3), uid(2), status=PARTIAL))
        self.assertEqual(h.plan_devices(d, ENTRIES, NAMES, [partial], SOURCE)[0][0][2],
                         ("Beleuchtung", "Sicherheit"))
        removed = label_row(row(uid(3), status=MISSING), "Sicherheit")
        self.assertEqual(h.plan_devices(d, ENTRIES, NAMES, [removed], SOURCE)[0][0][2], ())

    def test_guard_invalid_mappings_and_manual_labels(self):
        devices = [device(1, "safety")]
        for rows in [
                [label_row(row(uid(1), status=MISSING))],
                [label_row(row(uid(1), status=REGISTERED)), label_row(row(uid(1), status=REGISTERED, n=301))],
                [label_row(row(), "Sicherheit")]]:
            with self.assertRaises(ProbeError):
                h.plan_devices(devices, ENTRIES, NAMES, rows, SOURCE)

    def test_apply_only_label_and_concurrent_edit(self):
        r = label_row(area("living_room"))
        actions, _ = h.plan_areas(AREAS, NAMES, [r], AREA_SOURCE)
        with patch.object(h, "retrieve_page", return_value=r), patch.object(h, "api_request", return_value=r) as write:
            self.assertEqual(h.apply("test-token", AREA_SOURCE, h.AREA_FIELDS, actions), 1)
            self.assertEqual(json.loads(write.call_args.args[3]), {"properties": {"HA-Labels": {"multi_select": [{"name": "Sicherheit"}]}}})
        moved = copy.deepcopy(r)
        moved["parent"]["data_source_id"] = SOURCE
        for changed in [moved, label_row(copy.deepcopy(r), "Beleuchtung")]:
            with patch.object(h, "retrieve_page", return_value=changed), patch.object(h, "api_request") as write:
                with self.assertRaises(ProbeError):
                    h.apply("test-token", AREA_SOURCE, h.AREA_FIELDS, actions)
                write.assert_not_called()

    def test_dry_run_and_schema_preflight_no_write(self):
        opts = {"notion_token": "test-token", "notion_areas_data_source_id": AREA_SOURCE,
                "notion_ha_labels_mode": "dry_run"}
        r = label_row(area("living_room"))
        with patch("builtins.open", mock_open(read_data=json.dumps(opts))), patch.object(h, "read_rows", return_value=(AREA_SOURCE, [r])), patch.object(h, "apply") as write, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(h.sync_labels(AREAS, [], [], LABELS), 0)
            write.assert_not_called()
        opts["notion_ha_labels_mode"] = "apply"
        opts["notion_devices_data_source_id"] = SOURCE
        with patch("builtins.open", mock_open(read_data=json.dumps(opts))), patch.object(h, "read_rows", side_effect=[(AREA_SOURCE, [r]), ProbeError("schema")]), patch.object(h, "apply") as write, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(h.sync_labels(AREAS, [], [], LABELS), 1)
            write.assert_not_called()

if __name__ == "__main__":
    unittest.main()
