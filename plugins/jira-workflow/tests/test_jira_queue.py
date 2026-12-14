"""Tests for jira_queue.py: which rows the page may apply in Jira (auto_spec), how page
decisions are read and applied to the queue (read_decisions, apply_decisions), how drafts
are queued (add), and what the page carries (render); and for settings.py, the loader
both skills use.

Run from the repo root:
    python3 -m unittest discover -s plugins/jira-workflow/tests
All data here is synthetic.
"""

import copy
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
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
                  "parent": "PROJ-1", "links": []}
        spec = q.auto_spec(item(ticket="NEW-1", status_to=None, new_ticket=ticket), CONFIG)
        self.assertEqual(spec["new_ticket"]["summary"], "s")

    def test_new_ticket_with_links_is_left_to_claude(self):
        ticket = {"project": "PROJ", "type": "Task", "summary": "s", "description": "d",
                  "links": [{"type": "Blocks", "inward": "NEW", "outward": "PROJ-140"}]}
        self.assertIsNone(q.auto_spec(item(ticket="NEW-1", status_to=None, new_ticket=ticket), CONFIG))

    def test_new_ticket_with_a_comment_is_left_to_claude(self):
        ticket = {"project": "PROJ", "type": "Task", "summary": "s", "description": "d"}
        self.assertIsNone(q.auto_spec(item(ticket="NEW-1", status_to=None, new_ticket=ticket, comment="c"), CONFIG))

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

    def test_done_on_a_failed_row_is_recorded_and_keeps_the_failure(self):
        queue = copy.deepcopy(QUEUE)
        row = queue["items"][1]
        row.update(state="failed", result="transition refused")
        report = q.apply_decisions(queue, [{"id": 2, "action": "done", "item_updated": row["updated"],
                                            "result": "https://example/PROJ-2", "notes": []}])
        self.assertEqual(row["state"], "posted")
        self.assertEqual(len(report["done"][0]["notes"]), 1)
        self.assertIn("transition refused", report["done"][0]["notes"][0])

    def test_done_on_a_rejected_row_says_to_undo_it_if_unmeant(self):
        queue = copy.deepcopy(QUEUE)
        report = q.apply_decisions(queue, [{"id": 1, "action": "done", "item_updated": QUEUE["items"][0]["updated"],
                                            "result": "https://example/PROJ-1", "notes": []}])
        self.assertEqual(queue["items"][0]["state"], "posted")
        self.assertEqual(len(report["done"][0]["notes"]), 1)
        self.assertIn("rejected", report["done"][0]["notes"][0])

    def test_done_on_a_rejected_row_with_a_new_draft_notes_both(self):
        queue = copy.deepcopy(QUEUE)
        report = q.apply_decisions(queue, [{"id": 1, "action": "done", "item_updated": "older",
                                            "result": "https://example/PROJ-1", "notes": ["n"]}])
        notes = report["done"][0]["notes"]
        self.assertEqual(notes[0], "n")
        self.assertIn("rejected", notes[1])
        self.assertTrue(notes[2].startswith("the draft changed"))

    def test_done_on_a_pruned_row_is_stale(self):
        _, report = self.run_apply([{"id": 42, "action": "done", "item_updated": "x", "result": "r", "notes": []}])
        self.assertEqual(report["stale"], [{"id": 42, "reason": "no such item in the queue"}])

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


class DraftStamp(unittest.TestCase):
    """A page decision stays good across state changes; only a new draft makes it stale."""

    def queued(self, **draft):
        queue = {"next_id": 1, "items": []}
        q.add(queue, [dict({"ticket": "PROJ-5", "source": "ticket-flow", "moment": "start", "comment": "c"}, **draft)])
        return queue, queue["items"][0]

    def test_a_plain_set_keeps_page_decisions_good(self):
        queue, row = self.queued()
        stamp = row["drafted"]
        q.set_state(queue, [row["id"]], "approved", "", None)
        self.assertEqual(row["drafted"], stamp)
        report = q.apply_decisions(queue, [{"id": row["id"], "action": "posted", "item_updated": stamp}])
        self.assertEqual(report["claimed_posted"], [row["id"]])

    def test_new_wording_makes_page_decisions_stale(self):
        queue, row = self.queued()
        stamp = row["drafted"]
        with mock.patch.object(q, "now", return_value="2099-01-01T00:00:00+00:00"):
            q.set_state(queue, [row["id"]], "approved", "", "new words")
        self.assertNotEqual(row["drafted"], stamp)
        report = q.apply_decisions(queue, [{"id": row["id"], "action": "posted", "item_updated": stamp}])
        self.assertEqual(report["stale"][0]["reason"], "the draft changed after this decision")

    def test_the_same_draft_again_changes_nothing(self):
        queue, row = self.queued()
        before = dict(row)
        q.add(queue, [{"ticket": "PROJ-5", "source": "ticket-flow", "moment": "start", "comment": "c"}])
        self.assertEqual(row, before)

    def test_decisions_already_true_are_skipped(self):
        queue, row = self.queued()
        q.set_state(queue, [row["id"]], "approved", "", None)
        report = q.apply_decisions(queue, [{"id": row["id"], "action": "approve", "item_updated": row["drafted"]}])
        self.assertEqual((report["applied"], report["stale"]), ([], []))
        q.set_state(queue, [row["id"]], "posted", "https://example/5", None)
        report = q.apply_decisions(queue, [{"id": row["id"], "action": "posted", "item_updated": row["drafted"]}])
        self.assertEqual((report["claimed_posted"], report["stale"]), ([], []))

    def test_new_wording_for_an_approved_row_is_reported_as_edited(self):
        queue, row = self.queued()
        q.set_state(queue, [row["id"]], "approved", "", None)
        report = q.apply_decisions(queue, [{"id": row["id"], "action": "approve", "comment": "better",
                                            "item_updated": row["drafted"]}])
        self.assertEqual(report["edited"], [{"id": row["id"], "comment": "better"}])

    def test_done_made_before_a_plain_set_has_no_note(self):
        queue, row = self.queued()
        stamp = row["drafted"]
        q.set_state(queue, [row["id"]], "approved", "", None)
        report = q.apply_decisions(queue, [{"id": row["id"], "action": "done", "item_updated": stamp,
                                            "result": "https://example/5", "notes": []}])
        self.assertEqual(report["done"], [{"id": row["id"], "result": "https://example/5", "notes": []}])

    def test_rows_from_before_the_stamp_get_one_on_load(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        path = Path(folder) / "queue.json"
        path.write_text(json.dumps({"next_id": 2, "items": [{"id": 1, "updated": "2026-12-01T00:00:00+00:00"}]}))
        with mock.patch.object(q, "QUEUE", path):
            self.assertEqual(q.load()["items"][0]["drafted"], "2026-12-01T00:00:00+00:00")


class PickupPaths(unittest.TestCase):
    """How each kind of page decision comes back from apply_decisions."""

    def queued(self, **draft):
        queue = {"next_id": 1, "items": []}
        q.add(queue, [dict({"ticket": "PROJ-5", "source": "ticket-flow", "moment": "start"}, **draft)])
        return queue, queue["items"][0]

    def test_approved_and_posted_on_the_page(self):
        queue, row = self.queued(comment="c")
        report = q.apply_decisions(queue, [{"id": row["id"], "action": "posted", "approved": True,
                                            "item_updated": row["drafted"]}])
        self.assertEqual(report["claimed_posted"], [row["id"]])
        self.assertEqual(row["state"], "approved")

    def test_posted_without_approval_on_a_pending_row_is_stale(self):
        queue, row = self.queued(comment="c")
        report = q.apply_decisions(queue, [{"id": row["id"], "action": "posted", "item_updated": row["drafted"]}])
        self.assertEqual(report["stale"], [{"id": row["id"], "reason": "item is pending"}])

    def test_applying_comes_back_interrupted(self):
        queue, row = self.queued(status_to="In Progress")
        report = q.apply_decisions(queue, [{"id": row["id"], "action": "applying", "item_updated": row["drafted"]}])
        self.assertEqual(report["interrupted"], [{"id": row["id"]}])
        self.assertEqual(row["state"], "pending")

    def test_applying_keeps_the_new_ticket_key_after_claude_changed_the_row(self):
        queue, row = self.queued(new_ticket={"project": "PROJ", "type": "Task", "summary": "s", "description": "d"})
        drafted = row["drafted"]
        q.set_state(queue, [row["id"]], "rejected", "", None)
        report = q.apply_decisions(queue, [{"id": row["id"], "action": "applying", "item_updated": drafted,
                                            "created_key": "PROJ-500"}])
        self.assertEqual(report["interrupted"], [{"id": row["id"], "created_key": "PROJ-500"}])
        self.assertEqual(report["stale"], [])
        self.assertEqual(row["state"], "rejected")

    def test_a_key_outside_the_rows_project_comes_back_unverified(self):
        other = {"project": "OTHER", "type": "Task", "summary": "s", "description": "d"}
        drafts = {"another project": {"new_ticket": other},
                  "no new ticket": {"status_to": "In Progress"},
                  "a new ticket that isn't an object": {"new_ticket": "PROJ"}}
        for name, draft in drafts.items():
            with self.subTest(name):
                queue, row = self.queued(**draft)
                report = q.apply_decisions(queue, [{"id": row["id"], "action": "applying",
                                                    "item_updated": row["drafted"], "created_key": "PROJ-500"}])
                entry = report["interrupted"][0]
                self.assertEqual(entry["unverified_key"], "PROJ-500")
                self.assertNotIn("created_key", entry)
                self.assertIn("check it in Jira", entry["note"])

    def test_something_that_isnt_a_ticket_key_is_dropped_unrepeated(self):
        queue, row = self.queued(new_ticket={"project": "PROJ", "type": "Task", "summary": "s", "description": "d"})
        for junk in ["PROJ-500</b>", 500, ["PROJ-500"]]:
            with self.subTest(junk=junk):
                report = q.apply_decisions(queue, [{"id": row["id"], "action": "applying",
                                                    "item_updated": row["drafted"], "created_key": junk}])
                entry = report["interrupted"][0]
                self.assertEqual(set(entry), {"id", "note"})
                self.assertNotIn("500", entry["note"])

    def test_approving_a_row_with_no_comment_makes_it_ready(self):
        queue, row = self.queued(status_to="In Progress")
        report = q.apply_decisions(queue, [{"id": row["id"], "action": "approve", "item_updated": row["drafted"]}])
        self.assertEqual(report["ready"], [row["id"]])
        self.assertEqual(row["state"], "pending")

    def test_an_id_not_in_the_queue_is_stale(self):
        queue, _ = self.queued(comment="c")
        report = q.apply_decisions(queue, [{"id": 99, "action": "approve", "item_updated": "x"}])
        self.assertEqual(report["stale"], [{"id": 99, "reason": "no such item in the queue"}])


class ReadDecisions(unittest.TestCase):
    def read(self, text):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "decisions.json"
            path.write_text(text, encoding="utf-8")
            return q.read_decisions(path)

    def test_one_object_per_line_with_a_data_wrapper(self):
        text = '{"path": "decisions/1", "data": {"id": 1, "action": "approve"}}\n\n{"id": 2, "action": "reject"}\n'
        self.assertEqual(self.read(text), [{"id": 1, "action": "approve"}, {"id": 2, "action": "reject"}])

    def test_a_json_array(self):
        text = '[{"data": {"id": 1, "action": "approve"}}, "junk"]'
        self.assertEqual(self.read(text), [{"id": 1, "action": "approve"}, "junk"])

    def test_bad_json_names_the_file(self):
        with self.assertRaises(q.QueueError) as caught:
            self.read('{"id": 1,\n')
        self.assertIn("could not read decisions from", str(caught.exception))
        self.assertIn("decisions.json", str(caught.exception))


class QueueErrors(unittest.TestCase):
    def test_unknown_id_and_empty_draft_raise_queue_errors(self):
        queue = {"next_id": 1, "items": []}
        with self.assertRaises(q.QueueError):
            q.set_state(queue, [5], "approved", "", None)
        with self.assertRaises(q.QueueError):
            q.add(queue, [{"ticket": "PROJ-1"}])

    def test_page_asset_refuses_a_missing_file_and_a_closing_tag(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "queue_page.js").write_text("const a = '</SCRIPT>';", encoding="utf-8")
            with mock.patch.object(q, "ASSETS", Path(folder)):
                with self.assertRaisesRegex(q.QueueError, "holds </script"):
                    q.page_asset("queue_page.js")
                with self.assertRaisesRegex(q.QueueError, "cannot render the queue page"):
                    q.page_asset("queue_page.css")


class CommandLine(unittest.TestCase):
    """The script's own errors end it with their message, and leave queue.json as it was."""

    def run_script(self, *args, stdin=""):
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home)
        queue_file = Path(home) / ".claude" / "state" / "jira-ticket-flow" / "queue.json"
        queue_file.parent.mkdir(parents=True)
        queue_file.write_text(json.dumps({"next_id": 1, "items": []}), encoding="utf-8")
        before = queue_file.read_bytes()
        result = subprocess.run([sys.executable, str(Path(q.__file__)), *args], input=stdin, capture_output=True,
                                text=True, env={"HOME": home, "PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"})
        self.assertEqual(queue_file.read_bytes(), before)
        return result

    def test_bad_drafts_on_stdin_are_named(self):
        result = self.run_script("add", stdin="[{")
        self.assertEqual(result.returncode, 1)
        self.assertIn("could not read the drafts from stdin", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_an_unknown_number_is_named(self):
        result = self.run_script("show", "999")
        self.assertEqual(result.returncode, 1)
        self.assertIn("no queue item numbered 999", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


class Render(unittest.TestCase):
    def page(self, **over):
        row = item(id=7, comment="Done </script><b>here</b>", status_to=None, state="approved",
                   drafted="2026-12-11T09:30:00-05:00", **over)
        with mock.patch.object(q, "age_days", return_value=1):
            return q.render({"next_id": 8, "items": [row]}, CONFIG, "20261211T000000000000-aaaa1111"), row

    def test_cards_carry_the_draft_stamp(self):
        page, row = self.page()
        self.assertIn(f'data-updated="{q.draft_stamp(row)}"', page)
        self.assertEqual(q.draft_stamp(row), "2026-12-11T09:30:00-05:00")

    def test_comment_text_cannot_close_a_script_element(self):
        page, _ = self.page()
        self.assertNotIn("</script><b>", page)
        data = page.split('<script type="application/json" id="page-data">', 1)[1].split("</script>", 1)[0]
        self.assertEqual(json.loads(data)["auto"]["7"]["comment"], "Done </script><b>here</b>")

    def test_empty_log_names_its_day_count(self):
        page, _ = self.page()
        self.assertIn(f"in the last {q.SHOW_CLOSED_DAYS} days.", page)
        self.assertNotIn("{SHOW_CLOSED_DAYS}", page)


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

    def test_repo_labels_must_be_label_names(self):
        for labels in ("web", ["web", ""], [3]):
            with self.subTest(labels=labels):
                data = self.raw()
                data["repos"]["example-api"]["labels"] = labels
                self.assertRefused(data, "repo example-api: 'labels'")
        data = self.raw()
        data["repos"]["example-api"]["labels"] = ["web"]
        self.assertEqual(settings.check(data)["repos"]["example-api"]["labels"], ["web"])

    def test_default_days_must_be_a_whole_number(self):
        for days in (True, 0, -3, 2.5, "14"):
            with self.subTest(days=days):
                self.assertRefused(dict(self.raw(), default_days=days), "'default_days'")

    def test_project_that_is_not_an_object_is_refused(self):
        data = self.raw()
        data["projects"]["PROJ"] = ["To Do", "Done"]
        self.assertRefused(data, "project PROJ: 'flow'")

    def test_missing_file_says_to_run_setup(self):
        with self.assertRaises(settings.SettingsError) as caught:
            settings.load(HERE / "fixtures" / "no-such-settings.json")
        self.assertIn("setup", str(caught.exception))

    def test_repos_root_expands_home_and_must_be_absolute(self):
        self.assertEqual(settings.check(self.raw())["repos_root"], str(Path.home() / "repos"))
        for value in ("repos", "~no-such-user-here/repos"):
            with self.subTest(value=value):
                self.assertRefused(dict(self.raw(), repos_root=value), "'repos_root'")

    def test_notes_dir_is_optional(self):
        self.assertNotIn("notes_dir", settings.check(self.raw()))

    def test_notes_dir_expands_home(self):
        loaded = settings.check(dict(self.raw(), notes_dir="~/Plan Notes"))
        self.assertEqual(loaded["notes_dir"], str(Path.home() / "Plan Notes"))

    def test_notes_dir_must_be_an_absolute_folder(self):
        for value in ("", "  ", "none", "Plan Notes", 3):
            with self.subTest(value=value):
                self.assertRefused(dict(self.raw(), notes_dir=value), "'notes_dir'")

    def test_page_uses_the_configured_connector(self):
        config = dict(CONFIG, connector="Jira (Work)")
        data = json.loads(q.page_data({"items": []}, config, {}, "r1"))
        self.assertEqual(data["server"], "Jira (Work)")

if __name__ == "__main__":
    unittest.main()
