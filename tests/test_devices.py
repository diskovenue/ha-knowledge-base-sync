import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch, mock_open
from urllib.parse import urlsplit, parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "knowledge_base_sync"))
from devices import DEVICE_PROPERTIES, compare_devices, compare_devices_with_notion
from rooms import read_rows, ProbeError

def did(n):
    return f"{n:032x}"

def device(n, name="Test", **kwargs):
    return {"id": did(n), "name": name, "config_entries": ["entry"], **kwargs}

def row(primary="", aliases="", name="Test"):
    values = (primary, aliases, name)
    return {"object": "page", "properties": {
        k: {"type": "rich_text", "rich_text": [{"plain_text": v}] if v else []}
        for k, v in zip(DEVICE_PROPERTIES, values)
    }}

class DevicesTest(unittest.TestCase):
    entries = [{"entry_id": "entry", "domain": "matter"}, {"entry_id": "tracker", "domain": "fritz"}]

    def test_explicit_aliases_only(self):
        counts = compare_devices([device(1), device(2), device(3)], self.entries,
                                 [row(did(1), did(2)), row(name="Test")])
        self.assertEqual(counts["mapped_registrations"], 2)
        self.assertEqual(counts["mapped_rows"], 1)
        self.assertEqual(counts["manual_rows"], 1)
        self.assertEqual(counts["candidates"], 1)
        self.assertEqual(counts["name_same"], 1)

    def test_duplicate_primary_secondary_claim(self):
        counts = compare_devices([device(1), device(2)], self.entries,
                                 [row(did(1), did(2)), row(did(2))])
        self.assertEqual(counts["duplicate_ids"], 1)

    def test_missing_and_name_changes(self):
        counts = compare_devices([device(1, name_by_user="Renamed")], self.entries,
                                 [row(did(1), did(2)), row(did(3))])
        self.assertEqual(counts["name_changed"], 1)
        self.assertEqual(counts["secondary_missing"], 1)
        self.assertEqual(counts["primary_missing"], 1)

    def test_buckets(self):
        counts = compare_devices([
            device(1, config_entries=["tracker"], model="FRITZ!Box Tracked device"),
            device(2, entry_type="service"), device(3, disabled_by="user"),
            device(4, config_entries=["unknown"]), device(5)], self.entries, [])
        for bucket in ("network_only", "services", "disabled", "unclassified", "candidates"):
            self.assertEqual(counts[bucket], 1)

    def test_bad_ids_fail_closed(self):
        for rows in ([row("not-a-uuid")], [row("", did(1))], [{"properties": {}}]):
            with self.assertRaises(ProbeError):
                compare_devices([device(1)], self.entries, rows)

    @patch("rooms.urllib.request.build_opener")
    def test_query_is_read_only_and_requests_fields(self, opener):
        def read(request, timeout):
            if request.get_method() == "GET":
                payload = {"properties": {k: {"type": v} for k, v in DEVICE_PROPERTIES.items()}}
            else:
                self.assertEqual(request.get_method(), "POST")
                url = urlsplit(request.full_url)
                self.assertTrue(url.path.endswith("/query"))
                self.assertCountEqual(parse_qs(url.query)["filter_properties"], DEVICE_PROPERTIES)
                payload = {"object": "list", "has_more": False, "results": [row(did(1))]}
            return io.BytesIO(json.dumps(payload).encode())
        opener.return_value.open.side_effect = read
        self.assertEqual(len(read_rows("test-token", did(10), property_schema=DEVICE_PROPERTIES)), 1)

    @patch("devices.read_rows")
    def test_device_audit_is_read_only_even_in_apply_mode(self, read):
        read.return_value = [row(did(1))]
        options = {"notion_token": "test-token", "notion_devices_data_source_id": did(10), "notion_sync_mode": "apply"}
        with patch("builtins.open", mock_open(read_data=json.dumps(options))), patch("sys.stdout", new_callable=io.StringIO) as log:
            self.assertEqual(compare_devices_with_notion([device(1)], self.entries), 0)
            self.assertNotIn(did(1), log.getvalue())
            self.assertNotIn("test-token", log.getvalue())
            self.assertIn("keine Inventardaten geschrieben", log.getvalue())

if __name__ == "__main__":
    unittest.main()
