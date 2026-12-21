import sys
import io
import json
from urllib.parse import parse_qs, urlsplit
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "knowledge_base_sync"))
from rooms import (compare, read_rows, PROPERTIES, ProbeError, NotionHttpError,
                   plan_sync, apply_plan, guarded_update, verify_write, write_page, snapshot, MAX_WRITES)


def row(key="", name="", floor_id="", floor_name=""):
    def rich(value):
        return {"type": "rich_text", "rich_text": [{"plain_text": value}] if value else []}
    return {"object": "page", "properties": {
        "Bereich": {"type": "title", "title": [{"plain_text": name}] if name else []},
        "HA-Bereich-ID": rich(key),
        "HA-Name": rich(name),
        "HA-Etagen-ID": rich(floor_id),
        "Etage": {"type": "select", "select": {"name": floor_name} if floor_name else None},
    }}


class RoomsTest(unittest.TestCase):
    def setUp(self):
        self.floors = [{"floor_id": "level", "name": "Level"}]
        self.areas = [
            {"area_id": "a", "name": "A", "floor_id": "level"},
            {"area_id": "b", "name": "B", "floor_id": None},
            {"area_id": "c", "name": "C", "floor_id": "level"},
            {"area_id": "d", "name": "D", "floor_id": "level"},
        ]

    def test_compare(self):
        counts = compare(self.floors, self.areas, [
            row("a", "A", "level", "Level"),
            row("b", "Old B", "", "Unbekannt"),
            row("d", "D", "level", "Level"), row("d", "D", "level", "Level"),
            row("removed", "Removed"), row(),
        ])
        self.assertEqual(dict(counts), {
            "identisch": 1, "abweichend": 1, "neu": 1,
            "nur_notion": 1, "doppelte_ids": 1, "manuell": 1,
        })

    @patch("rooms.urllib.request.build_opener")
    def test_api_query_requests_required_properties(self, build_opener):
        source = "01234567-89ab-cdef-0123-456789abcdef"
        opener = build_opener.return_value
        metadata = {"properties": {name: {"type": kind} for name, kind in PROPERTIES.items()}}
        # Model the API's title-only default and return full rows only when the
        # required properties are explicitly requested via the query string.
        def open_request(request, timeout):
            url = urlsplit(request.full_url)
            self.assertEqual(url.hostname, "api.notion.com")
            self.assertEqual(request.get_header("Notion-version"), "2026-12-01")
            if request.get_method() == "GET":
                self.assertEqual(url.path, "/v1/data_sources/" + source)
                self.assertEqual(url.query, "")
                payload = metadata
            else:
                self.assertEqual(request.get_method(), "POST")
                self.assertEqual(url.path, "/v1/data_sources/" + source + "/query")
                self.assertEqual(json.loads(request.data), {"page_size": 100})
                fields = parse_qs(url.query).get("filter_properties", [])
                self.assertCountEqual(fields, PROPERTIES)
                payload = {"object": "list", "has_more": False, "results": [row("a", "A", "level", "Level"), row()]}
            return io.BytesIO(json.dumps(payload).encode())
        opener.open.side_effect = open_request
        counts = compare(self.floors, self.areas, read_rows("test-token", source))
        self.assertEqual(counts["identisch"], 1)
        self.assertEqual(counts["manuell"], 1)
        self.assertEqual(opener.open.call_count, 2)

    def test_missing_page_properties_fails_closed(self):
        with self.assertRaises(ProbeError):
            compare(self.floors, self.areas, [{"object": "page", "properties": {"Name": {"type": "title", "title": []}}}])

    def test_duplicate_ha_id(self):
        with self.assertRaises(ProbeError):
            compare(self.floors, self.areas + self.areas, [])

    def test_unknown_floor(self):
        with self.assertRaises(ProbeError):
            compare([], self.areas, [])

    @patch("rooms.notion_request")
    def test_paginated_query(self, request):
        metadata = {"properties": {name: {"type": kind} for name, kind in PROPERTIES.items()}}
        request.side_effect = [
            metadata,
            {"object": "list", "results": [row("a")], "has_more": True, "next_cursor": "next"},
            {"object": "list", "results": [row("b")], "has_more": False},
        ]
        self.assertEqual(len(read_rows("test-token", "test-id")), 2)
        self.assertEqual(request.call_args.args[2], {"page_size": 100, "start_cursor": "next"})

    @patch("rooms.notion_request")
    def test_database_resolution(self, request):
        source = "01234567-89ab-cdef-0123-456789abcdef"
        request.side_effect = [
            NotionHttpError(404, "not found"),
            {"object": "database", "data_sources": [{"id": source}]},
            {"properties": {name: {"type": kind} for name, kind in PROPERTIES.items()}},
            {"object": "list", "results": [row("a")], "has_more": False},
        ]
        self.assertEqual(len(read_rows("test-token", "database-id")), 1)
        self.assertEqual(request.call_args_list[1].kwargs["resource"], "databases")
        self.assertEqual(request.call_args_list[2].args[1], source)

    @patch("rooms.notion_request")
    def test_ambiguous_database(self, request):
        request.side_effect = [
            NotionHttpError(404, "not found"),
            {"object": "database", "data_sources": [{"id": "a"}, {"id": "b"}]},
        ]
        with self.assertRaises(ProbeError):
            read_rows("test-token", "database-id")
        self.assertEqual(request.call_count, 2)

    @patch("rooms.notion_request")
    def test_wrong_schema(self, request):
        request.return_value = {"properties": {}}
        with self.assertRaises(ProbeError):
            read_rows("test-token", "test-id")
        self.assertEqual(request.call_count, 1)

    @patch("rooms.notion_request")
    def test_incomplete_query(self, request):
        request.side_effect = [
            {"properties": {name: {"type": kind} for name, kind in PROPERTIES.items()}},
            {"object": "list", "results": [], "has_more": True, "next_cursor": None},
        ]
        with self.assertRaises(ProbeError):
            read_rows("test-token", "test-id")



SOURCE = "01234567-89ab-cdef-0123-456789abcdef"
PAGE_A = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
PAGE_B = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"


def live_row(key="", name="", floor_id="", floor_name="", title=None, page_id=PAGE_A):
    result = row(key, name, floor_id, floor_name)
    if title is not None:
        result["properties"]["Bereich"]["title"] = [{"plain_text": title}] if title else []
    result["id"] = page_id
    result["parent"] = {"type": "data_source_id", "data_source_id": SOURCE}
    return result


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.floors = [{"floor_id": "level", "name": "Level"}]
        self.areas = [{"area_id": "a", "name": "A", "floor_id": "level"}]
        self.match = live_row("a", "A", "level", "Level")

    def test_exact_match_is_noop(self):
        self.assertEqual(plan_sync(self.floors, self.areas, [self.match], SOURCE), [])

    def test_create_new_area_only(self):
        plan = plan_sync(self.floors, self.areas, [], SOURCE)
        self.assertEqual(len(plan), 1)
        op, page, before, properties = plan[0]
        self.assertEqual((op, page, before), ("create", None, None))
        self.assertEqual(set(properties), set(PROPERTIES))
        self.assertEqual(properties["HA-Bereich-ID"]["rich_text"][0]["text"]["content"], "a")

    def test_rename_and_move_preserves_manual_title(self):
        old = live_row("a", "Old", "", "Unbekannt", title="My custom title")
        plan = plan_sync(self.floors, self.areas, [old], SOURCE)
        self.assertEqual(plan[0][0:2], ("update", PAGE_A))
        self.assertEqual(set(plan[0][3]), {"HA-Name", "HA-Etagen-ID", "Etage"})

    def test_rename_updates_automatic_title(self):
        old = live_row("a", "Old", "level", "Level")
        plan = plan_sync(self.floors, self.areas, [old], SOURCE)
        self.assertEqual(set(plan[0][3]), {"HA-Name", "Bereich"})

    def test_manual_old_rows_not_changed(self):
        manual = live_row("", "", "", "", title="Private place", page_id=PAGE_B)
        stale = live_row("obsolete", "Old", "level", "Level", page_id=PAGE_B)
        self.assertEqual(plan_sync(self.floors, self.areas, [self.match, manual], SOURCE), [])
        self.assertEqual(plan_sync(self.floors, self.areas, [self.match, stale], SOURCE), [])

    def test_duplicate_area_key_stops(self):
        with self.assertRaises(ProbeError):
            plan_sync(self.floors, self.areas, [self.match, live_row("a", "A", page_id=PAGE_B)], SOURCE)

    def test_manual_name_collision_stops(self):
        manual = live_row(title="A")
        with self.assertRaises(ProbeError):
            plan_sync(self.floors, self.areas, [manual], SOURCE)

    def test_wrong_parent_stops(self):
        self.match["parent"] = {"type": "page_id", "page_id": SOURCE}
        with self.assertRaises(ProbeError):
            plan_sync(self.floors, self.areas, [self.match], SOURCE)

    def test_write_limit(self):
        areas = [{"area_id": str(i), "name": "Area " + str(i), "floor_id": None} for i in range(MAX_WRITES+1)]
        with self.assertRaises(ProbeError):
            plan_sync(self.floors, areas, [], SOURCE)

    @patch("rooms.write_page")
    @patch("rooms.retrieve_page")
    def test_concurrent_change_aborts(self, retrieve, writer):
        retrieve.return_value = live_row("a", "Changed", "level", "Level")
        with self.assertRaises(ProbeError):
            guarded_update("fake", SOURCE, PAGE_A, snapshot(self.match), {"Etage": {"select": {"name": "Level"}}})
        writer.assert_not_called()

    @patch("rooms.write_page")
    @patch("rooms.read_rows")
    def test_create_race_aborts(self, reader, writer):
        actions = plan_sync(self.floors, self.areas, [], SOURCE)
        reader.return_value = [self.match]
        with self.assertRaises(ProbeError):
            apply_plan("fake", SOURCE, actions)
        writer.assert_not_called()

    @patch("rooms.api_request")
    def test_write_scope_and_payload(self, request):
        request.return_value = self.match
        action = plan_sync(self.floors, self.areas, [], SOURCE)[0]
        write_page("fake", SOURCE, action[0], action[1], action[3])
        self.assertEqual(request.call_args.args[1:3], ("https://api.notion.com/v1/pages", "POST"))
        body = json.loads(request.call_args.args[3])
        self.assertEqual(body["parent"]["data_source_id"], SOURCE)
        self.assertEqual(set(body), {"parent", "properties"})
        request.reset_mock()
        write_page("fake", SOURCE, "update", PAGE_A, {"Etage": {"select": {"name": "Level"}}})
        self.assertEqual(request.call_args.args[1:3], ("https://api.notion.com/v1/pages/" + PAGE_A, "PATCH"))
        self.assertEqual(set(json.loads(request.call_args.args[3])), {"properties"})
        with self.assertRaises(ProbeError):
            write_page("fake", SOURCE, "update", PAGE_A, {"HA-Bereich-ID": {}})
        with self.assertRaises(ProbeError):
            write_page("fake", SOURCE, "delete", PAGE_A, {"Etage": {}})
        with self.assertRaises(ProbeError):
            write_page("fake", SOURCE, "update", PAGE_A, {"Art": {}})

    @patch("rooms.write_page")
    @patch("rooms.retrieve_page")
    def test_write_probe_is_same_value(self, retrieve, writer):
        retrieve.return_value = self.match
        verify_write("fake", SOURCE, [self.match], self.areas, [])
        writer.assert_called_once_with("fake", SOURCE, "update", PAGE_A, {"Etage": {"select": {"name": "Level"}}})

    @patch("rooms.write_page")
    def test_empty_apply_is_noop(self, writer):
        self.assertEqual(sum(apply_plan("fake", SOURCE, []).values()), 0)
        writer.assert_not_called()


if __name__ == "__main__":
    unittest.main()
