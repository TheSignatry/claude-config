"""Tests for jira_queue.py: which rows the page may apply in Jira (auto_spec), how page
decisions are applied to the queue (apply_decisions), and how drafts are queued (add);
and for settings.py, the loader both skills use.

Run from the repo root:
    python3 -m unittest discover -s plugins/jira-workflow/tests
All data here is synthetic.
"""

import copy
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "skills" / "jira-ticket-flow" / "scripts"))
import jira_queue as q  # noqa: E402
import settings  # noqa: E402

FIXTURE = HERE / "fixtures" / "settings.json"
CONFIG = settings.load(FIXTURE)


def item(**over):
    base = {"id": 1, "ticket": "PROJ-123", "title": "t", "repo": "example-api", "source": "ticket-flow",
            "moment": "start", "status_from": "To Do", "status_to": "In Progress", "comment": "",
            "new_ticket": None, "fields": None, "base": None, "flags": [], "plan": None,
            "state": "pending", "created": "2026-12-11T10:00:00-05:00", "updated": "2026-12-11T10:00:00-05:00",
            "result": ""}
    base.update(over)
    return base


class AutoSpec(unittest.TestCase):
    def test_status_move_along_the_flow(self):
        spec = q.auto_spec(item(), CONFIG)
        self.assertEqual(spec["key"], "PROJ-123")
        self.assertEqual(spec["status_to"], "In Progress")

    def test_flagged_row_is_left_to_claude(self):
        self.assertIsNone(q.auto_spec(item(flags=["assigned to someone else"]), CONFIG))

    def test_unconfigured_project_is_left_to_claude(self):
        self.assertIsNone(q.auto_spec(item(ticket="OTHER-5"), CONFIG))

    def test_status_outside_the_flow_is_left_to_claude(self):
        self.assertIsNone(q.auto_spec(item(status_to="Blocked"), CONFIG))

    def test_label_edit_needs_no_base(self):
        spec = q.auto_spec(item(status_to=None, fields={"labels": ["api"]}), CONFIG)
        self.assertEqual(spec["fields"], {"set": {"labels": ["api"]}, "base": {}})

    def test_description_edit_without_base_is_left_to_claude(self):
        self.assertIsNone(q.auto_spec(item(status_to=None, fields={"description": "new"}), CONFIG))

    def test_description_edit_with_base(self):
        spec = q.auto_spec(item(status_to=None, fields={"description": "new"}, base={"description": "old"}), CONFIG)
        self.assertEqual(spec["fields"]["base"], {"description": "old"})

    def test_field_outside_the_page_list_is_left_to_claude(self):
        self.assertIsNone(q.auto_spec(item(status_to=None, fields={"priority": "High"}, base={"priority": "Low"}), CONFIG))

    def test_assignee_must_be_an_account_object(self):
        self.assertIsNone(q.auto_spec(item(status_to=None, fields={"assignee": "someone"}, base={"assignee": None}), CONFIG))
        spec = q.auto_spec(item(status_to=None, fields={"assignee": {"accountId": "acc-1"}}, base={"assignee": None}), CONFIG)
        self.assertIsNotNone(spec)

    def test_new_ticket_in_the_strict_shape(self):
        ticket = {"project": "PROJ", "type": "Task", "summary": "s", "description": "d", "labels": ["web"],
                  "parent": "PROJ-1", "links": [{"type": "Blocks", "inward": "NEW", "outward": "PROJ-140"}]}
        spec = q.auto_spec(item(ticket="NEW-1", status_to=None, new_ticket=ticket), CONFIG)
        self.assertEqual(spec["new_ticket"]["summary"], "s")

    def test_new_ticket_with_a_comment_is_left_to_claude(self):
        ticket = {"project": "PROJ", "type": "Task", "summary": "s", "description": "d"}
        self.assertIsNone(q.auto_spec(item(ticket="NEW-1", status_to=None, new_ticket=ticket, comment="c"), CONFIG))

    def test_new_ticket_link_to_another_new_ticket_is_left_to_claude(self):
        ticket = {"project": "PROJ", "type": "Task", "summary": "s", "description": "d",
                  "links": [{"type": "Blocks", "inward": "NEW", "outward": "NEW-2"}]}
        self.assertIsNone(q.auto_spec(item(ticket="NEW-1", status_to=None, new_ticket=ticket), CONFIG))

    def test_new_ticket_in_an_unconfigured_project_is_left_to_claude(self):
        ticket = {"project": "OTHER", "type": "Task", "summary": "s", "description": "d"}
        self.assertIsNone(q.auto_spec(item(ticket="NEW-1", status_to=None, new_ticket=ticket), CONFIG))


QUEUE = {"next_id": 4, "items": [
    item(id=1, ticket="PROJ-1", state="rejected", comment="x"),
    item(id=2, ticket="PROJ-2", updated="2026-12-11T11:00:00-05:00"),
    item(id=3, ticket="PROJ-3", state="posted", comment="y", result="r"),
]}


class ApplyDecisions(unittest.TestCase):
    def run_apply(self, decisions):
        queue = copy.deepcopy(QUEUE)
        return queue, q.apply_decisions(queue, decisions)

    def test_output_keys_are_stable(self):
        _, report = self.run_apply([])
        self.assertEqual(set(report), {"applied", "edited", "ready", "claimed_posted", "done", "interrupted", "stale"})

    def test_reject_already_recorded_is_not_stale(self):
        _, report = self.run_apply([{"id": 1, "action": "reject", "item_updated": "older"}])
        self.assertEqual(report["stale"], [])
        self.assertEqual(report["applied"], [])

    def test_stale_done_is_recorded_with_a_note(self):
        queue, report = self.run_apply([{"id": 2, "action": "done", "item_updated": "older",
                                         "result": "https://example/PROJ-2", "notes": []}])
        row = next(i for i in queue["items"] if i["id"] == 2)
        self.assertEqual(row["state"], "posted")
        self.assertEqual(report["stale"], [])
        self.assertTrue(report["done"][0]["notes"][-1].startswith("the draft changed"))

    def test_current_done_is_recorded(self):
        _, report = self.run_apply([{"id": 2, "action": "done", "item_updated": QUEUE["items"][1]["updated"],
                                     "result": "https://example/2", "notes": ["n"]}])
        self.assertEqual(report["done"], [{"id": 2, "result": "https://example/2", "notes": ["n"]}])

    def test_done_on_a_posted_row_is_skipped(self):
        _, report = self.run_apply([{"id": 3, "action": "done", "item_updated": "x", "result": "r", "notes": []}])
        self.assertEqual(report["done"], [])
        self.assertEqual(report["stale"], [])

    def test_reject_of_the_current_draft_applies(self):
        _, report = self.run_apply([{"id": 2, "action": "reject", "item_updated": QUEUE["items"][1]["updated"]}])
        self.assertEqual(report["applied"], [{"id": 2, "state": "rejected"}])

    def test_malformed_decision_is_stale(self):
        _, report = self.run_apply([{"id": "2", "action": "approve"}])
        self.assertEqual(report["stale"], [{"id": None, "reason": "malformed decision"}])


class Add(unittest.TestCase):
    def test_pending_draft_with_the_same_key_is_replaced_in_place(self):
        queue = {"next_id": 1, "items": []}
        draft = {"ticket": "PROJ-5", "source": "ticket-flow", "moment": "start", "status_to": "In Progress"}
        first, _ = q.add(queue, [draft])
        second, _ = q.add(queue, [dict(draft, comment="new text")])
        self.assertEqual(first, second)
        self.assertEqual(len(queue["items"]), 1)

    def test_approved_draft_is_kept(self):
        queue = {"next_id": 1, "items": []}
        draft = {"ticket": "PROJ-5", "source": "ticket-flow", "moment": "start", "comment": "c"}
        ids, _ = q.add(queue, [draft])
        queue["items"][0]["state"] = "approved"
        _, kept = q.add(queue, [dict(draft, comment="other")])
        self.assertEqual(kept, ids)
        self.assertEqual(queue["items"][0]["comment"], "c")


class Settings(unittest.TestCase):
    def raw(self):
        return json.loads(FIXTURE.read_text(encoding="utf-8"))

    def assertRefused(self, data, words):
        with self.assertRaises(settings.SettingsError) as caught:
            settings.check(data)
        self.assertIn(words, str(caught.exception))

    def test_defaults_are_filled_in(self):
        data = self.raw()
        del data["default_days"]
        del data["repos"]["example-api"]["release_branch"]
        loaded = settings.check(data)
        self.assertEqual(loaded["default_days"], 14)
        self.assertEqual(loaded["connector"], "Atlassian MCP")
        self.assertEqual(loaded["repos"]["example-api"]["release_branch"], "main")

    def test_empty_name_is_refused(self):
        data = self.raw()
        data["name"] = "  "
        self.assertRefused(data, "'name'")

    def test_project_without_flow_is_refused(self):
        data = self.raw()
        del data["projects"]["PROJ"]["flow"]
        self.assertRefused(data, "project PROJ: 'flow'")

    def test_role_outside_the_flow_is_refused(self):
        data = self.raw()
        data["projects"]["PROJ"]["review"] = "Quality Review"
        self.assertRefused(data, "project PROJ: 'review'")

    def test_repo_without_dev_branch_is_refused(self):
        data = self.raw()
        data["repos"]["example-api"] = {"release_branch": "main"}
        self.assertRefused(data, "repo example-api: 'dev_branch'")

    def test_missing_file_says_to_run_setup(self):
        with self.assertRaises(settings.SettingsError) as caught:
            settings.load(HERE / "fixtures" / "no-such-settings.json")
        self.assertIn("setup", str(caught.exception))

    def test_page_uses_the_configured_connector(self):
        config = dict(CONFIG, connector="Jira (Work)")
        data = json.loads(q.page_data({"items": []}, config, {}, "r1"))
        self.assertEqual(data["server"], "Jira (Work)")

if __name__ == "__main__":
    unittest.main()
