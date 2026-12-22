import io
import json
import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch, mock_open

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "knowledge_base_sync"))
from device_details import (DETAIL_PROPERTIES, area_pages, check_relation_target,
                            plan_details, apply_details, sync_device_details)
from rooms import ProbeError
from test_devices import row, device, did, SOURCE

AREA_SOURCE = str(uuid.UUID(did(20)))
AREA_PAGE = str(uuid.UUID(did(21)))
OTHER_AREA = str(uuid.UUID(did(22)))
AREAS = [{"area_id": "garage", "name": "Garage"}]
AREA_INDEX = {"garage": AREA_PAGE}
ENTRIES = [{"entry_id": "entry", "domain": "matter"}, {"entry_id": "tracker", "domain": "fritz"}]


def detail_row(primary="", aliases="", manufacturer="", model="", area=(), page=100):
    r = row(primary, aliases, page=page)
    for field, value in (("Hersteller", manufacturer), ("Modell", model)):
        r["properties"][field] = {"type": "rich_text", "rich_text": [{"plain_text": value}] if value else []}
    r["properties"]["Bereich"] = {"type": "relation", "has_more": False,
                                  "relation": [{"id": id_} for id_ in area]}
    return r


def area_row(area_id="garage", page_id=AREA_PAGE):
    return {"object": "page", "id": page_id,
            "parent": {"type": "data_source_id", "data_source_id": AREA_SOURCE},
            "properties": {"HA-Bereich-ID": {"type": "rich_text", "rich_text": [{"plain_text": area_id}] if area_id else []}}}


class DetailsTest(unittest.TestCase):
    def plan(self, devices, rows):
        return plan_details(devices, ENTRIES, rows, SOURCE, AREA_INDEX)

    def test_exact_metadata_and_relation(self):
        old = detail_row(did(1), manufacturer="Old", model="Old", area=(OTHER_AREA,))
        actions, counts = self.plan([device(1, manufacturer="Maker", model="Model", area_id="garage")], [old])
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0][2], {"Hersteller": {"rich_text": [{"text": {"content": "Maker"}}]},
                                        "Modell": {"rich_text": [{"text": {"content": "Model"}}]},
                                        "Bereich": {"relation": [{"id": AREA_PAGE}]}})
        self.assertEqual(counts["area"], 1)

    def test_null_area_clears_and_missing_keys_fail(self):
        old = detail_row(did(1), area=(AREA_PAGE,))
        actions, counts = self.plan([device(1, area_id=None)], [old])
        self.assertEqual(actions[0][2], {"Bereich": {"relation": []}})
        self.assertEqual(counts["area_clear"], 1)
        for d in (device(1), device(1, area_id="unknown")):
            with self.assertRaises(ProbeError):
                self.plan([d], [old])

    def test_no_guess_for_network_tracker_or_missing_metadata(self):
        old = detail_row(did(1), manufacturer="Known actual maker", model="Known model")
        actions, counts = self.plan([device(1, manufacturer="FRITZ!", model="FRITZ!Box Tracked device",
                                            config_entries=["tracker"], area_id=None)], [old])
        self.assertEqual(actions, [])
        self.assertEqual(counts["tracker"], 1)
        actions, counts = self.plan([device(1, manufacturer=None, model=None, area_id=None)], [old])
        self.assertEqual(actions, [])
        self.assertEqual(counts["unknown_manufacturer"], 1)

    def test_matching_and_manual_are_noops(self):
        old = detail_row(did(1), manufacturer="Maker", model="Model", area=(AREA_PAGE,))
        actions, _ = self.plan([device(1, manufacturer="Maker", model="Model", area_id="garage"),
                                device(2, area_id="garage")], [old, detail_row(page=101)])
        self.assertEqual(actions, [])

    def test_ambiguous_ids_stop(self):
        with self.assertRaises(ProbeError):
            self.plan([device(1, area_id=None), device(2, area_id=None)],
                      [detail_row(did(1), did(2)), detail_row(did(2))])

    def test_incomplete_relation_stops(self):
        old = detail_row(did(1))
        old["properties"]["Bereich"]["has_more"] = True
        with self.assertRaises(ProbeError):
            self.plan([device(1, area_id=None)], [old])

    def test_area_target_index_requires_all_current_areas(self):
        self.assertEqual(area_pages(AREAS, [area_row()], AREA_SOURCE), AREA_INDEX)
        for rows in ([], [area_row(), area_row(page_id=OTHER_AREA)]):
            with self.assertRaises(ProbeError):
                area_pages(AREAS, rows, AREA_SOURCE)

    @patch("device_details.notion_request")
    def test_relation_target_checked(self, request):
        request.return_value = {"properties": {"Bereich": {"relation": {"data_source_id": AREA_SOURCE}}}}
        check_relation_target("test", SOURCE, AREA_SOURCE)
        with self.assertRaises(ProbeError):
            check_relation_target("test", SOURCE, OTHER_AREA)

    @patch("device_details.api_request")
    @patch("device_details.retrieve_page")
    def test_patch_scope_and_guard(self, retrieve, request):
        old = detail_row(did(1))
        actions, _ = self.plan([device(1, manufacturer="Maker", area_id="garage")], [old])
        retrieve.return_value = old
        request.return_value = old
        self.assertEqual(apply_details("test", SOURCE, actions), 1)
        self.assertEqual(request.call_args.args[2], "PATCH")
        self.assertEqual(set(json.loads(request.call_args.args[3])["properties"]), {"Hersteller", "Bereich"})
        retrieve.return_value = detail_row(did(1), manufacturer="Concurrent")
        request.reset_mock()
        with self.assertRaises(ProbeError):
            apply_details("test", SOURCE, actions)
        request.assert_not_called()

    @patch("device_details.apply_details")
    @patch("device_details.check_relation_target")
    @patch("device_details.read_rows")
    def test_separate_apply_mode_and_after_check(self, read, target, apply):
        applied = detail_row(did(1), manufacturer="Maker", area=(AREA_PAGE,))
        old = detail_row(did(1))
        opts = {"notion_token":"test", "notion_devices_data_source_id": SOURCE,
                "notion_areas_data_source_id": AREA_SOURCE, "notion_devices_sync_mode": "apply"}
        read.side_effect = [(AREA_SOURCE, [area_row()]), (SOURCE, [old])]
        with patch("builtins.open", mock_open(read_data=json.dumps(opts))), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(sync_device_details([device(1, manufacturer="Maker", area_id="garage")], ENTRIES, AREAS), 0)
        apply.assert_not_called()
        opts["notion_device_details_mode"] = "apply"
        read.side_effect = [(AREA_SOURCE, [area_row()]), (SOURCE, [old]), [applied]]
        apply.return_value = 1
        with patch("builtins.open", mock_open(read_data=json.dumps(opts))), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(sync_device_details([device(1, manufacturer="Maker", area_id="garage")], ENTRIES, AREAS), 0)
        apply.assert_called_once()

if __name__ == "__main__":
    unittest.main()
