import copy
import contextlib
import io
import json
import unittest
from unittest.mock import patch, mock_open

import ha_links as h
from rooms import ProbeError
from test_device_integrations import SOURCE, INTEGRATION_SOURCE, ENTRIES, irow, live, row, uid
from device_inventory import REGISTERED, PARTIAL, MISSING, DISABLED
from integrations import LOADED, ABSENT

BASE = "https://ha.example.org"
AREA_SOURCE = uid(202)
AREAS = [{"area_id": "living_room", "name": "Room"}]


def url(row, value=None):
    row["properties"][h.LINK] = {"type": "url", "url": value}
    return row


def area(key, n=500, value=None):
    return url({"object": "page", "id": uid(n),
                "parent": {"type": "data_source_id", "data_source_id": AREA_SOURCE},
                "properties": {"HA-Bereich-ID": {"type": "rich_text", "rich_text": [{"plain_text": key}] if key else []},
                               "Bereich": {"type": "title", "title": [{"plain_text": "Room"}]}}}, value)


class LinkTests(unittest.TestCase):
    def test_origin(self):
        for raw, expected in [(BASE, BASE), (BASE + "/", BASE),
                              ("http://localhost:8123/", "http://localhost:8123"),
                              ("http://[::1]:8123/", "http://[::1]:8123")]:
            self.assertEqual(h.origin(raw), expected)
        for raw in ["https://user:pass@host", "https://host/path", BASE+"?", BASE+"#",
                    "https://host:99999", "https://host:0", "https://host:",
                    "https://host\\bad", " https://host", "ftp://host",
                    "https://invalid_host", "https://[::1]extra", "https://a%40b",
                    "https://[fe80::1%25eth0]", "https://host\n", ""]:
            with self.subTest(raw=raw), self.assertRaises(ProbeError):
                h.origin(raw)

    def test_areas_create_clear_and_skip_manual(self):
        a, counts = h.plan_areas(BASE, AREAS, [area("living_room"), area("old", 501, BASE+"/old"),
                                               area("", 502)], AREA_SOURCE)
        self.assertEqual([x[2] for x in a], [BASE+"/config/areas/area/living_room", None])
        self.assertEqual(counts["manual"], 1)
        self.assertEqual(counts["cleared"], 1)

    def test_area_incomplete_duplicate_or_bad_path(self):
        for areas, rows in [(AREAS, []), (AREAS, [area("living_room"), area("living_room",501)]),
                            ([{"area_id":"../bad","name":"Bad"}], []), ([], [])]:
            with self.assertRaises(ProbeError):
                h.plan_areas(BASE, areas, rows, AREA_SOURCE)

    def test_primary_fallback_and_removed(self):
        d = [live(1), live(2)]
        for primary, aliases, state, expected in [(uid(1), uid(2), REGISTERED, uid(1).replace("-", "")),
            (uid(3), uid(2)+"\n"+uid(1), PARTIAL, uid(1).replace("-", "")),
            (uid(3), "", MISSING, None)]:
            a, _ = h.plan_devices(BASE, d, ENTRIES, [url(row(primary, aliases, status=state), "https://old.example.org")], SOURCE)
            self.assertEqual(a[0][2], BASE+"/config/devices/device/"+expected if expected else None)

    def test_disabled_still_linkable_idempotent(self):
        existing = BASE+"/config/devices/device/"+uid(1).replace("-", "")
        a, counts = h.plan_devices(BASE, [live(1, disabled="user")], ENTRIES,
                                   [url(row(uid(1), status=DISABLED), existing)], SOURCE)
        self.assertEqual(a, [])
        self.assertEqual(counts["linked"], 1)

    def test_duplicate_and_stale_device_status(self):
        for rows in [[url(row(uid(1), status=MISSING))],
                     [url(row(uid(1), status=REGISTERED)), url(row(uid(1), status=REGISTERED, n=301))],
                     [url(row(), BASE)]]:
            with self.assertRaises(ProbeError):
                h.plan_devices(BASE, [live(1)], ENTRIES, rows, SOURCE)

    def test_integrations_current_absent_manual(self):
        rows = [url(irow("radio", LOADED, 401)), url(irow("network", LOADED, 402)),
                url(irow("old", ABSENT, 403), BASE+"/old"), url(irow("", "", 404))]
        a, count = h.plan_integrations(BASE, ENTRIES, rows, INTEGRATION_SOURCE)
        self.assertEqual([x[2] for x in a], [BASE+"/config/integrations/integration/radio",
                        BASE+"/config/integrations/integration/network", None])
        self.assertEqual(count["manual"], 1)
        with self.assertRaises(ProbeError):
            h.plan_integrations(BASE, ENTRIES, rows[1:], INTEGRATION_SOURCE)

    def test_apply_only_url_and_refuses_concurrent_changes(self):
        r = area("living_room")
        a, _ = h.plan_areas(BASE, AREAS, [r], AREA_SOURCE)
        with patch.object(h, "retrieve_page", return_value=r), patch.object(h, "api_request", return_value=r) as write:
            self.assertEqual(h.apply("test-token", AREA_SOURCE, h.AREA_FIELDS, a), 1)
            self.assertEqual(json.loads(write.call_args.args[3]), {"properties": {h.LINK: {"url": a[0][2]}}})
        moved = copy.deepcopy(r)
        moved["parent"]["data_source_id"] = SOURCE
        for changed in [moved, area("living_room", value="http://changed.example.org")]:
            with patch.object(h, "retrieve_page", return_value=changed), patch.object(h, "api_request") as write:
                with self.assertRaises(ProbeError):
                    h.apply("test-token", AREA_SOURCE, h.AREA_FIELDS, a)
                write.assert_not_called()

    def test_clear_limit(self):
        rows = [area("living_room")] + [area("stale"+str(n), 600+n, BASE) for n in range(6)]
        with self.assertRaises(ProbeError):
            h.plan_areas(BASE, AREAS, rows, AREA_SOURCE)

    def test_dry_run_and_post_write_verification(self):
        options = {"home_assistant_base_url": BASE, "notion_token": "test-token",
                   "notion_areas_data_source_id": AREA_SOURCE, "notion_ha_links_mode": "dry_run"}
        old = area("living_room")
        new = area("living_room", value=BASE+"/config/areas/area/living_room")
        for mode, fresh, result in [("dry_run", old, 0), ("apply", old, 1), ("apply", new, 0)]:
            options["notion_ha_links_mode"] = mode
            with patch("builtins.open", mock_open(read_data=json.dumps(options))), patch.object(h, "read_rows",
                    side_effect=[(AREA_SOURCE,[old]),[fresh]]), patch.object(h, "apply", return_value=1) as write, contextlib.redirect_stdout(io.StringIO()) as log:
                self.assertEqual(h.sync_ha_links(AREAS, [], []), result)
                if mode == "dry_run":
                    write.assert_not_called()
                else:
                    write.assert_called_once()
                self.assertNotIn(BASE, log.getvalue())
