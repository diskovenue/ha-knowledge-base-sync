import unittest
from unittest.mock import patch, mock_open
import uuid

import integrations as i
from rooms import ProbeError

SOURCE = str(uuid.UUID(int=1))


def entry(n, domain="example", state="loaded", disabled=None, source="user"):
    return {"entry_id": str(n), "domain": domain, "state": state,
            "disabled_by": disabled, "source": source, "title": "Private account"}


def row(key="", status="", title="Friendly label", n=10):
    return {"object": "page", "id": str(uuid.UUID(int=n)),
            "parent": {"type": "data_source_id", "data_source_id": SOURCE},
            "properties": {
                i.KEY: {"type": "rich_text", "rich_text": [{"plain_text": key}] if key else []},
                i.TITLE: {"type": "title", "title": [{"plain_text": title}]},
                i.STATUS: {"type": "select", "select": {"name": status} if status else None},
            }}


class IntegrationsTests(unittest.TestCase):
    def test_group_by_domain_and_ignore_discovery(self):
        entries = [entry(1), entry(2), entry(3, "ignored", source="ignore")]
        self.assertEqual(i.group_status(entries), {"example": i.LOADED})

    def test_status_aggregation(self):
        cases = [
            ([entry(1, disabled="user")], i.DISABLED),
            ([entry(1, state="setup_retry"), entry(2, state="setup_error")], i.NOT_LOADED),
            ([entry(1), entry(2, state="not_loaded")], i.PARTIAL),
            ([entry(1), entry(2, disabled="user")], i.PARTIAL),
        ]
        for entries, result in cases:
            self.assertEqual(i.group_status(entries), {"example": result})

    def test_validate_registry(self):
        for entries in ([], [entry(1, "invalid domain")], [entry(1), entry(1)],
                        [entry(1, source="ignore")], [dict(entry(1), state=None)],
                        [{k: v for k, v in entry(1).items() if k != "disabled_by"}]):
            with self.subTest(entries=entries), self.assertRaises(ProbeError):
                i.group_status(entries)

    def test_existing_domain_title_preserved_and_idempotent(self):
        actions, counts = i.plan([entry(1), entry(2)], [row("example")], SOURCE)
        self.assertEqual(counts["domains"], 1)
        self.assertEqual(actions[0][3], {i.STATUS: {"select": {"name": i.LOADED}}})
        self.assertEqual(i.plan([entry(1)], [row("example", i.LOADED)], SOURCE)[0], [])

    def test_new_fields_minimal_no_accounts(self):
        actions, _ = i.plan([entry(1), entry(2)], [], SOURCE)
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0][0], "create")
        self.assertEqual(set(actions[0][3]), set(i.PROPERTIES))
        self.assertNotIn("Private account", str(actions))

    def test_escaped_domain_normalized_no_duplicate(self):
        actions, _ = i.plan([entry(1, "test_domain")], [row(r"test\_domain")], SOURCE)
        self.assertEqual(actions[0][0], "update")
        self.assertEqual(actions[0][3][i.KEY]["rich_text"][0]["text"]["content"], "test_domain")
        with self.assertRaises(ProbeError):
            i.plan([entry(1, "test_domain")], [row(r"test\_domain"), row("test_domain", n=11)], SOURCE)

    def test_absence_and_return_not_deleted(self):
        a, counts = i.plan([entry(1, "other")], [row("example", i.LOADED)], SOURCE)
        self.assertEqual(counts["absent"], 1)
        self.assertEqual(a[0][3][i.STATUS]["select"]["name"], i.ABSENT)
        a, _ = i.plan([entry(1)], [row("example", i.ABSENT)], SOURCE)
        self.assertEqual(a[0][3][i.STATUS]["select"]["name"], i.LOADED)

    def test_manual_collision_not_claimed(self):
        a, counts = i.plan([entry(1, "example")], [row(title="Example")], SOURCE)
        self.assertEqual(a, [])
        self.assertEqual(counts["ambiguous"], 1)

    def test_safety_bulk_absence(self):
        with self.assertRaises(ProbeError):
            i.plan([entry(1)], [row("domain"+str(n), i.LOADED, n=n+10) for n in range(10)], SOURCE)

    def test_wrong_parent_fails(self):
        r = row("example")
        r["parent"]["data_source_id"] = str(uuid.UUID(int=2))
        with self.assertRaises(ProbeError):
            i.plan([entry(1)], [r], SOURCE)

    def test_guarded_update_refuses_concurrent_changes(self):
        actions, _ = i.plan([entry(1)], [row("example")], SOURCE)
        with patch.object(i, "retrieve_page", return_value=row("example", title="Changed")), \
             patch.object(i, "api_request") as api:
            with self.assertRaises(ProbeError):
                i.write_action("token", SOURCE, actions[0])
            api.assert_not_called()

    def test_create_replans_and_rejects_duplicate(self):
        actions, _ = i.plan([entry(1)], [], SOURCE)
        with patch.object(i, "read_rows", return_value=[row("example", i.LOADED)]), \
             patch.object(i, "write_action") as writer:
            with self.assertRaises(ProbeError):
                i.apply("token", SOURCE, [entry(1)], actions)
            writer.assert_not_called()

    def test_dry_run_never_writes(self):
        options = '{"notion_token":"token","notion_integrations_data_source_id":"' + SOURCE + '"}'
        with patch("builtins.open", mock_open(read_data=options)), \
             patch.object(i, "read_rows", return_value=(SOURCE, [])), \
             patch.object(i, "check_schema"), patch.object(i, "apply") as writer:
            self.assertEqual(i.sync_integrations([entry(1)]), 0)
            writer.assert_not_called()

    def test_apply_verifies_remaining_plan(self):
        options = '{"notion_token":"token","notion_integrations_sync_mode":"apply","notion_integrations_data_source_id":"' + SOURCE + '"}'
        with patch("builtins.open", mock_open(read_data=options)), \
             patch.object(i, "read_rows", side_effect=[(SOURCE, []), []]), \
             patch.object(i, "check_schema"), patch.object(i, "apply", return_value={"create": 1, "update": 0}):
            self.assertEqual(i.sync_integrations([entry(1)]), 1)
