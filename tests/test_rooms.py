import sys
import io
import json
from urllib.parse import parse_qs, urlsplit
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "knowledge_base_sync"))
from rooms import compare, read_rows, PROPERTIES, ProbeError, NotionHttpError


def row(key="", name="", floor_id="", floor_name=""):
    def rich(value):
        return {"type": "rich_text", "rich_text": [{"plain_text": value}] if value else []}
    return {"object": "page", "properties": {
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


if __name__ == "__main__":
    unittest.main()
