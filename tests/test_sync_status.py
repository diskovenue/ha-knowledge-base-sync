import copy
import contextlib
import io
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

import sync_status as s
from rooms import ProbeError
from test_device_integrations import uid

SOURCE, PAGE = uid(700), uid(701)
START = "2026-01-01T04:15:00.000+00:00"
END = "2026-01-01T04:16:00.000+00:00"
OLD = "2025-12-31T04:15:00.000+00:00"


def config():
    result = {k: uid(710 + n) for n, k in enumerate(s.SOURCE_OPTIONS)}
    result.update({k: "apply" for k in s.SYNC_MODES})
    result.update(notion_status_data_source_id=SOURCE, notion_status_mode="apply",
                  notion_token="test-token", home_assistant_base_url="https://ha.example.org")
    return result


def row(attempt=None, successful=None, result=""):
    def date(value):
        return {"type": "date", "date": {"start": value, "end": None} if value else None}
    return {"object": "page", "id": PAGE, "parent": {"type": "data_source_id", "data_source_id": SOURCE},
            "properties": {s.NAME: {"type": "title", "title": [{"plain_text": s.TITLE}]},
                           s.ATTEMPT: date(attempt), s.SUCCESS: date(successful),
                           s.RESULT: {"type": "select", "select": {"name": result} if result else None}}}


def metadata():
    return {"properties": {s.RESULT: {"type": "select", "select": {"options": [{"name": x} for x in s.STATES]}}}}


class StatusTests(unittest.TestCase):
    def test_outcome_requires_all_modes_and_sources(self):
        opts = config()
        self.assertEqual(s.configured_outcome(opts), s.OK)
        for key in s.SYNC_MODES:
            changed = dict(opts, **{key: "dry_run"})
            self.assertEqual(s.configured_outcome(changed), s.DRY)
        for key in s.SOURCE_OPTIONS + ("home_assistant_base_url",):
            changed = dict(opts, **{key: ""})
            self.assertEqual(s.configured_outcome(changed), s.INCOMPLETE)
        self.assertEqual(s.configured_outcome(dict(opts, notion_status_data_source_id=opts[s.SOURCE_OPTIONS[0]])), s.INCOMPLETE)

    def test_notion_minute_precision_and_offset(self):
        raw = datetime(2026, 1, 1, 5, 15, 5, 712345,
                       tzinfo=timezone(timedelta(hours=1)))
        self.assertEqual(s.minute_stamp(raw), START)
        with self.assertRaises(ProbeError):
            s.minute_stamp(raw.replace(tzinfo=None))
        # Actual API persistence uses zero seconds and milliseconds.
        self.assertEqual(s.snapshot(row("2026-01-01T04:15:00.000Z", OLD, s.RUNNING)),
                         (s.minute_stamp(raw), OLD, s.RUNNING))

    def test_same_minute_retries_preserve_guard(self):
        previous = row(START, OLD, s.RUNNING)
        with patch.object(s, "read_rows", return_value=(SOURCE, [previous])), patch.object(s, "notion_request", return_value=metadata()), patch.object(s, "patch") as write, patch.object(s, "utcnow", return_value=START):
            with self.assertRaises(ProbeError):
                s.begin(config())
            write.assert_not_called()

    def test_normalize_times_and_empty_row(self):
        self.assertEqual(s.snapshot(row()), (None, None, ""))
        self.assertEqual(s.snapshot(row(START.replace("+00:00", "Z"), OLD, s.RUNNING)), (START, OLD, s.RUNNING))
        for bad in (row(None, OLD), row(START, None, s.OK), row("2026-01-01", None, s.RUNNING)):
            with self.assertRaises(ProbeError):
                s.snapshot(bad)

    def test_dry_read_no_write(self):
        with patch.object(s, "read_rows", return_value=(SOURCE, [row()])), patch.object(s, "notion_request", return_value=metadata()), patch.object(s, "patch") as write, contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(s.begin(dict(config(), notion_status_mode="dry_run")))
            write.assert_not_called()

    def test_begin_preserves_success_and_marks_running(self):
        initial = row(OLD, OLD, s.OK)
        with patch.object(s, "read_rows", return_value=(SOURCE, [initial])), patch.object(s, "notion_request", return_value=metadata()), patch.object(s, "patch") as write, patch.object(s, "utcnow", return_value=START), contextlib.redirect_stdout(io.StringIO()):
            context = s.begin(config())
            self.assertEqual(context[3], (START, OLD, s.RUNNING))
            self.assertEqual(write.call_args.args[4], {s.ATTEMPT: s.date_value(START), s.RESULT: s.result_value(s.RUNNING)})

    def test_begin_rejects_duplicate_wrong_target_or_clock(self):
        for rows in [[], [row(), row()], [row(END, END, s.OK)]]:
            with patch.object(s, "read_rows", return_value=(SOURCE, rows)), patch.object(s, "notion_request", return_value=metadata()), patch.object(s, "patch") as write, patch.object(s, "utcnow", return_value=START):
                with self.assertRaises(ProbeError):
                    s.begin(config())
                write.assert_not_called()

    def test_finish_only_full_success_can_update_last_success(self):
        opt = config()
        ctx = ("test-token", SOURCE, PAGE, (START, OLD, s.RUNNING), opt)
        with patch.object(s, "patch") as write, patch.object(s, "utcnow", return_value=END), contextlib.redirect_stdout(io.StringIO()):
            s.finish(ctx, 0, opt)
            self.assertEqual(write.call_args.args[4], {s.RESULT: s.result_value(s.OK), s.SUCCESS: s.date_value(END)})
            s.finish(ctx, 1, opt)
            self.assertEqual(write.call_args.args[4], {s.RESULT: s.result_value(s.FAILED)})
            self.assertEqual(write.call_args.args[5], (START, OLD, s.FAILED))
            dry = dict(opt, notion_ha_labels_mode="dry_run")
            s.finish((*ctx[:4], dry), 0, dry)
            self.assertEqual(write.call_args.args[4], {s.RESULT: s.result_value(s.DRY)})
            with self.assertRaises(ProbeError):
                s.finish(ctx, 0, dry)
            self.assertEqual(write.call_args.args[4], {s.RESULT: s.result_value(s.INCOMPLETE)})

    def test_patch_guards_and_verifies(self):
        before = (START, OLD, s.RUNNING)
        expected = (START, END, s.OK)
        with patch.object(s, "retrieve_page", side_effect=[row(*before), row(*expected)]), patch.object(s, "api_request", return_value=row(*expected)) as write:
            s.patch("token", SOURCE, PAGE, before, {s.RESULT: s.result_value(s.OK)}, expected)
            write.assert_called_once()
        moved = copy.deepcopy(row(*before))
        moved["parent"]["data_source_id"] = uid(702)
        for changed in [moved, row(END, OLD, s.RUNNING)]:
            with patch.object(s, "retrieve_page", return_value=changed), patch.object(s, "api_request") as write:
                with self.assertRaises(ProbeError):
                    s.patch("token", SOURCE, PAGE, before, {}, expected)
                write.assert_not_called()

    def test_monitor_failure_does_not_skip_inventory(self):
        with patch.object(s, "options", return_value=config()), patch.object(s, "begin", side_effect=ProbeError("status unreachable")), contextlib.redirect_stdout(io.StringIO()):
            called = []
            self.assertEqual(s.monitored(lambda: called.append(True) or 0), 1)
            self.assertEqual(called, [True])
        opt = config()
        ctx = ("test-token", SOURCE, PAGE, (START, OLD, s.RUNNING), opt)
        with patch.object(s, "options", return_value=opt), patch.object(s, "begin", return_value=ctx), patch.object(s, "finish") as final, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(s.monitored(lambda: 1), 1)
            final.assert_called_once_with(ctx, 1, opt)


if __name__ == "__main__":
    unittest.main()
