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


ENTITY = "input_datetime.test_sync_helper"
STAMP = datetime.fromisoformat(END).timestamp()


def helper_state(stamp=STAMP, has_date=True, has_time=True, entity=ENTITY, state="2026-01-01 05:16:00"):
    return {"entity_id": entity, "state": state,
            "attributes": {"timestamp": stamp, "has_date": has_date, "has_time": has_time}}


class HelperTests(unittest.TestCase):
    def test_only_confirmed_full_success_reports(self):
        opt = dict(config(), ha_success_helper=ENTITY)
        dry = dict(opt, notion_ha_labels_mode="dry_run")
        for original, latest, code, error, expected in [
            (opt, opt, 0, None, True),
            (opt, opt, 1, None, False),
            (dry, dry, 0, None, False),
            (opt, dry, 0, None, False),
            (opt, opt, 0, ProbeError("verification failed"), False),
        ]:
            with self.subTest(code=code, dry=original == dry, changed=original != latest, error=error):
                ctx = ("test-token", SOURCE, PAGE, (START, OLD, s.RUNNING), original)
                with patch.object(s, "options", side_effect=[original, latest]), patch.object(s, "begin", return_value=ctx), patch.object(s, "patch", side_effect=error), patch.object(s, "utcnow", return_value=END), patch.object(s, "report_success") as report, contextlib.redirect_stdout(io.StringIO()):
                    result = s.monitored(lambda: code)
                    if expected:
                        self.assertEqual(result, 0)
                        report.assert_called_once_with(latest, END)
                    else:
                        report.assert_not_called()
        with patch.object(s, "options", return_value=opt), patch.object(s, "begin", return_value=None), patch.object(s, "report_success") as report:
            s.monitored(lambda: 0)
            report.assert_not_called()

    def test_helper_error_does_not_change_successful_notion_outcome(self):
        opt = dict(config(), ha_success_helper=ENTITY)
        ctx = ("test-token", SOURCE, PAGE, (START, OLD, s.RUNNING), opt)
        with patch.object(s, "options", return_value=opt), patch.object(s, "begin", return_value=ctx), patch.object(s, "patch") as notion_write, patch.object(s, "utcnow", return_value=END), patch.object(s, "report_success", side_effect=ProbeError("helper unavailable")), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(s.monitored(lambda: 0), 1)
            notion_write.assert_called_once()
            self.assertEqual(notion_write.call_args.args[5], (START, END, s.OK))

    def test_opt_in_and_explicit_safe_target(self):
        with patch.object(s, "ha_request") as call:
            for opts in ({}, {"ha_success_helper": ""}, {"ha_success_helper": None}):
                s.report_success(opts, END)
            for value in ("light.test", "input_datetime.foo/bar", "input_datetime.foo,input_datetime.bar", "input_datetime.*", 1):
                with self.assertRaises(ProbeError):
                    s.report_success({"ha_success_helper": value}, END)
            call.assert_not_called()

    def test_single_timestamp_write_and_readback(self):
        with patch.dict("os.environ", {"SUPERVISOR_TOKEN": "test-token"}), patch.object(s, "ha_request", side_effect=[helper_state(STAMP-60), [], helper_state()]) as call, contextlib.redirect_stdout(io.StringIO()):
            s.report_success({"ha_success_helper": ENTITY}, END)
            self.assertEqual(call.call_args_list[0].args, ("test-token", "states/" + ENTITY))
            self.assertEqual(call.call_args_list[1].args, ("test-token", "services/input_datetime/set_datetime", {"entity_id": ENTITY, "timestamp": STAMP}))
            self.assertEqual(call.call_args_list[2].args, ("test-token", "states/" + ENTITY))

    def test_current_helper_is_noop(self):
        with patch.dict("os.environ", {"SUPERVISOR_TOKEN": "test-token"}), patch.object(s, "ha_request", return_value=helper_state()) as call, contextlib.redirect_stdout(io.StringIO()):
            s.report_success({"ha_success_helper": ENTITY}, END)
            self.assertTrue(all(c.args == ("test-token", "states/" + ENTITY) for c in call.call_args_list))

    def test_missing_or_wrong_helper_never_written(self):
        for state in (None, {}, helper_state(has_date=False), helper_state(has_time=False),
                      helper_state(entity="input_datetime.other"), helper_state(state="unavailable"),
                      helper_state(stamp="invalid"), helper_state(stamp=float("nan"))):
            with patch.dict("os.environ", {"SUPERVISOR_TOKEN": "test-token"}), patch.object(s, "ha_request", return_value=state) as call:
                with self.assertRaises(ProbeError):
                    s.report_success({"ha_success_helper": ENTITY}, END)
                call.assert_called_once_with("test-token", "states/" + ENTITY)

    def test_failed_readback_is_error(self):
        old = helper_state(STAMP-60)
        with patch.dict("os.environ", {"SUPERVISOR_TOKEN": "test-token"}), patch.object(s, "ha_request", side_effect=[old, [], old]) as call:
            with self.assertRaises(ProbeError):
                s.report_success({"ha_success_helper": ENTITY}, END)
            self.assertEqual(call.call_count, 3)

    def test_request_uses_fixed_local_proxy_without_redirects_or_env_proxy(self):
        import json
        with patch.object(s.urllib.request, "build_opener") as build:
            build.return_value.open.return_value = io.BytesIO(b"[]")
            s.ha_request("test-token", "services/input_datetime/set_datetime", {"entity_id": ENTITY, "timestamp": STAMP})
            self.assertIsInstance(build.call_args.args[0], s.urllib.request.ProxyHandler)
            self.assertEqual(build.call_args.args[0].proxies, {})
            self.assertIsInstance(build.call_args.args[1], s.NoRedirect)
            req = build.return_value.open.call_args.args[0]
            self.assertEqual(req.full_url, s.HA_CORE_API + "services/input_datetime/set_datetime")
            self.assertEqual(req.get_method(), "POST")
            self.assertEqual(req.get_header("Authorization"), "Bearer test-token")
            self.assertEqual(json.loads(req.data), {"entity_id": ENTITY, "timestamp": STAMP})


if __name__ == "__main__":
    unittest.main()
