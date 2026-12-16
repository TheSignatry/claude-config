"""Tests for jira_queue.py (draft checks, the db writes prepare prints, status, render, and
its error exits) and for settings.py, the loader both skills use.

Run from the repo root:
    python3 -m unittest discover -s plugins/jira-workflow/tests
All data here is synthetic.
"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "skills" / "jira-ticket-flow" / "scripts"))
import jira_queue as jq  # noqa: E402
import settings  # noqa: E402

FIXTURE = HERE / "fixtures" / "settings.json"
CONFIG = settings.load(FIXTURE)
SCRIPT = Path(jq.__file__)


def draft(**kw):
    base = {"ticket": "PROJ-1", "title": "A ticket", "repo": "repo", "source": "ticket-flow", "moment": "start",
            "comment": "Work started in repo on branch tt1-x."}
    base.update(kw)
    return base


def doc(id_, data, version=1):
    return {"id": str(id_), "data": data, "version": version}


def rows_split_across_calls(calls):
    """Rows whose ops land in more than one db_write call, and calls over the limit."""
    where = {}
    for n, call in enumerate(calls):
        for op in call:
            if not op["path"].startswith("meta/"):
                where.setdefault(op["path"].split("/", 1)[1], set()).add(n)
    split = sorted(row for row, seen in where.items() if len(seen) > 1)
    return split, [len(call) for call in calls if len(call) > jq.BATCH]


def empty_db(**kw):
    db = {"rows": {}, "choices": {}, "meta": {}}
    for name, docs in kw.items():
        db[name] = {d["id"]: {"data": d["data"], "version": d["version"]} for d in docs}
    return db


NEW_TICKET = {"project": "PROJ", "type": "Task", "summary": "S", "description": "D",
              "links": [{"type": "Blocks", "inward": "NEW", "outward": "PROJ-5"}]}


def new_row(**kw):
    return draft(ticket="NEW-1", comment=None, new_ticket={**NEW_TICKET, **kw})


class Check(unittest.TestCase):
    def test_refusals(self):
        cases = [
            ("not a dict", ["PROJ-1"], "a JSON object"),
            ("unknown key", draft(colour="red"), "unknown keys"),
            ("no ticket", draft(ticket=" "), "a draft needs a ticket"),
            ("nothing to do", draft(comment=""), "needs a comment, status_to"),
            ("text key", draft(title=3), "title must be text"),
            ("flags", draft(flags=["ok", ""]), "flags must be a list"),
            ("bad key", draft(ticket="proj-1"), "isn't a ticket key"),
            ("key with a newline", draft(ticket="PROJ-1\n"), "isn't a ticket key"),
            ("new row key with a newline", draft(ticket="NEW-1\n", comment=None, new_ticket=NEW_TICKET), "NEW-n"),
            ("move, unconfigured project", draft(ticket="ABC-9", status_to="Done"), "only a comment"),
            ("move outside flow", draft(status_to="Blocked"), "isn't in PROJ's flow"),
            ("others' move", draft(others_ticket=True, status_to="Review"), "someone else's ticket"),
            ("others' fields", draft(others_ticket=True, fields={"labels": ["x"]}), "someone else's ticket"),
            ("field not editable", draft(fields={"priority": "High"}, base={"priority": "Low"}), "can't edit priority"),
            ("field without base", draft(fields={"summary": "New"}), "needs its live value in base"),
            ("rich base", draft(fields={"description": "New"}, base={"description": "<p>old</p>"}), "rich content"),
            ("assignee", draft(fields={"assignee": "abc"}, base={"assignee": None}), "accountId"),
            ("new row key", draft(comment=None, new_ticket=NEW_TICKET), "NEW-n"),
            ("new row comment", draft(ticket="NEW-1", new_ticket=NEW_TICKET), "carries no comment"),
            ("new row extra key", new_row(colour="red"), "new_ticket takes only"),
            ("new row project", new_row(project="ABC"), "isn't in the settings"),
            ("new row HTML", new_row(description="<p>D</p>"), "not HTML"),
            ("new row labels", new_row(labels="api"), "labels must be a list"),
            ("new row links", new_row(links={"type": "Blocks"}), "links must be a list"),
            ("new row link ends", new_row(links=[{"type": "Blocks", "inward": "PROJ-2", "outward": "PROJ-5"}]),
             "one end of each link"),
        ]
        for name, bad, words in cases:
            with self.subTest(name), self.assertRaises(jq.Refused) as ctx:
                jq.check(bad, CONFIG)
            self.assertIn(words, str(ctx.exception), name)

    def test_passes(self):
        out = jq.check(draft(), CONFIG)
        self.assertEqual(out["comment"], "Work started in repo on branch tt1-x.")
        self.assertFalse(out["others_ticket"])
        jq.check(draft(ticket="ABC-9"), CONFIG)  # a comment on a project not in the settings
        jq.check(draft(others_ticket=True), CONFIG)
        jq.check(new_row(), CONFIG)
        jq.check(new_row(links=[{"type": "Blocks", "inward": "NEW", "outward": "NEW-2"}]), CONFIG)
        out = jq.check(draft(fields={"labels": ["api"], "summary": "New"}, base={"summary": "Old", "extra": "x"}), CONFIG)
        self.assertEqual(out["base"], {"summary": "Old"})


class Prepare(unittest.TestCase):
    def ops(self, db, *drafts):
        checked = [jq.check(d, CONFIG) for d in drafts]
        return jq.prepare(db, checked, CONFIG)

    def test_new_rows_take_the_next_numbers(self):
        db = empty_db(meta=[doc("next", {"value": 115}, 4)])
        ops, report = self.ops(db, draft(), draft(moment="plan"))
        self.assertEqual(report["queued"], [115, 116])
        paths = [o["path"] for o in ops]
        self.assertEqual(paths, ["meta/next", "rows/115", "drafts/115", "rows/116", "drafts/116", "meta/config"])
        nxt = ops[0]
        self.assertEqual((nxt["data"], nxt["ifVersion"]), ({"value": 117}, 4))
        self.assertNotIn("ifVersion", ops[1])
        self.assertEqual(ops[1]["data"]["draft_version"], 1)
        self.assertNotIn("comment", ops[1]["data"])  # the index stays small
        self.assertEqual(ops[2]["data"]["comment"], "Work started in repo on branch tt1-x.")

    def test_numbers_are_reserved_in_the_first_call(self):
        # 30 new rows take two db_write calls; the first must claim their numbers.
        db = empty_db(meta=[doc("next", {"value": 1}, 2)])
        ops, report = self.ops(db, *[draft(moment=f"m{i}") for i in range(30)])
        calls = jq.batches(ops)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0], {"op": "set", "path": "meta/next", "data": {"value": 31}, "ifVersion": 2})
        self.assertEqual(report["queued"], list(range(1, 31)))

    def test_a_rows_writes_share_one_call(self):
        for count in (25, 30):
            ops, _ = self.ops(empty_db(meta=[doc("next", {"value": 1}, 2)]), *[draft(moment=f"m{i}") for i in range(count)])
            calls = jq.batches(ops)
            self.assertEqual(rows_split_across_calls(calls), ([], []))
            self.assertEqual(calls[0][0]["path"], "meta/next")
            self.assertEqual(sum(map(len, calls)), len(ops))
        pending = [doc(i, {"id": i, "ticket": "PROJ-1", "source": "ticket-flow", "moment": f"m{i}", "drafted": "d",
                           "draft_version": 1, "body_hash": "old", "logged": False}) for i in range(1, 27)]
        ops, report = self.ops(empty_db(rows=pending), *[draft(moment=f"m{i}") for i in range(1, 27)])
        self.assertEqual(len(report["replaced"]), 26)
        self.assertEqual(rows_split_across_calls(jq.batches(ops)), ([], []))

    def test_small_runs_stay_in_one_call(self):
        ops, _ = self.ops(empty_db(meta=[doc("next", {"value": 1}, 2)]), draft())
        self.assertEqual(jq.batches(ops), [ops])

    def test_pending_row_is_replaced_in_place(self):
        row = {"id": 7, "ticket": "PROJ-1", "source": "ticket-flow", "moment": "start", "drafted": "d1",
               "draft_version": 2, "body_hash": "old", "logged": False}
        db = empty_db(rows=[doc(7, row, 3)], meta=[doc("next", {"value": 8}, 1)])
        ops, report = self.ops(db, draft(comment="New words."))
        self.assertEqual(report["replaced"], [7])
        by = {o["path"]: o for o in ops}
        self.assertEqual(by["rows/7"]["ifVersion"], 3)
        self.assertEqual(by["rows/7"]["data"]["draft_version"], 3)
        self.assertEqual(by["drafts/7"]["ifVersion"], 2)
        self.assertNotIn("meta/next", by)

    def test_same_draft_again_changes_nothing(self):
        checked = jq.check(draft(), CONFIG)
        body = {k: checked[k] for k in ("status_from", "status_to", "comment", "new_ticket", "fields", "base",
                                        "flags", "others_ticket")}
        row = {"id": 7, "ticket": "PROJ-1", "title": "A ticket", "repo": "repo", "source": "ticket-flow",
               "moment": "start", "plan": "", "drafted": "d1", "draft_version": 1,
               "body_hash": jq.body_hash(body), "logged": False}
        cfg = jq.page_config(CONFIG)
        db = empty_db(rows=[doc(7, row)], meta=[doc("config", cfg)])
        ops, report = jq.prepare(db, [checked], CONFIG)
        self.assertEqual(ops, [])
        self.assertEqual(report["unchanged"], [7])

    def test_approved_row_is_kept(self):
        row = {"id": 7, "ticket": "PROJ-1", "source": "ticket-flow", "moment": "start", "drafted": "d1",
               "draft_version": 1, "logged": False}
        db = empty_db(rows=[doc(7, row)], choices=[doc(7, {"id": 7, "action": "approve", "item_updated": "d1"})])
        ops, report = self.ops(db, draft(comment="Other words."))
        self.assertEqual(report["kept_decided"], [7])
        self.assertFalse([o for o in ops if o["path"].startswith(("rows/", "drafts/"))])

    def test_stale_decision_does_not_keep_the_row(self):
        row = {"id": 7, "ticket": "PROJ-1", "source": "ticket-flow", "moment": "start", "drafted": "d2",
               "draft_version": 1, "logged": False}
        db = empty_db(rows=[doc(7, row)], choices=[doc(7, {"id": 7, "action": "approve", "item_updated": "d1"})])
        _, report = self.ops(db, draft(comment="Other words."))
        self.assertEqual(report["replaced"], [7])

    def test_closed_row_gets_a_new_one(self):
        row = {"id": 7, "ticket": "PROJ-1", "source": "ticket-flow", "moment": "start", "drafted": "d1",
               "draft_version": 1, "logged": False}
        db = empty_db(rows=[doc(7, row)], choices=[doc(7, {"id": 7, "action": "done", "item_updated": "d1"})],
                      meta=[doc("next", {"value": 8}, 1)])
        _, report = self.ops(db, draft())
        self.assertEqual(report["queued"], [8])

    def test_config_written_only_when_changed(self):
        cfg = jq.page_config(CONFIG)
        ops, _ = self.ops(empty_db(meta=[doc("config", cfg, 5), doc("next", {"value": 1}, 1)]), draft())
        self.assertNotIn("meta/config", [o["path"] for o in ops])
        stale = {**cfg, "hash": "old"}
        ops, _ = self.ops(empty_db(meta=[doc("config", stale, 5), doc("next", {"value": 1}, 1)]), draft())
        self.assertEqual([o for o in ops if o["path"] == "meta/config"][0]["ifVersion"], 5)


class Status(unittest.TestCase):
    def test_open_to_log_and_prune(self):
        rows = [doc(1, {"id": 1, "ticket": "PROJ-1", "drafted": "a", "draft_version": 1, "logged": False}, 2),
                doc(2, {"id": 2, "ticket": "PROJ-2", "drafted": "b", "draft_version": 1, "logged": False}, 1),
                doc(3, {"id": 3, "ticket": "PROJ-3", "drafted": "c", "draft_version": 2, "logged": True,
                        "closed": "2026-01-01T10:00:00.000Z"}, 4),
                doc(4, {"id": 4, "ticket": "PROJ-4", "drafted": "d2", "draft_version": 1, "logged": False}, 1)]
        choices = [doc(2, {"action": "done", "item_updated": "b", "at": "2026-12-14T10:00:00Z",
                             "result": "https://x/browse/PROJ-2?focusedCommentId=5", "comment": "Edited."}, 3),
                     doc(3, {"action": "reject", "item_updated": "c", "at": "2026-01-01T10:00:00Z"}, 2),
                     doc(4, {"action": "done", "item_updated": "d1", "at": "2026-12-14T10:00:00Z"}, 1)]
        report = jq.status(empty_db(rows=rows, choices=choices))
        self.assertEqual([(r["id"], r["state"]) for r in report["open"]], [(1, "pending"), (4, "decide again")])
        self.assertEqual([(r["id"], r["outcome"], r["comment"]) for r in report["to_log"]], [(2, "posted", "Edited.")])
        self.assertEqual(report["log_ops"], [{"op": "update", "path": "rows/2", "data": {"logged": True, "closed": "2026-12-14T10:00:00Z"}, "ifVersion": 1}])
        self.assertEqual([(o["path"], o["ifVersion"]) for o in report["prune_ops"]],
                         [("rows/3", 4), ("drafts/3", 2), ("choices/3", 2)])

    def test_logged_rows_are_never_open_and_prune_only_when_closed_long_ago(self):
        logged = {"drafted": "a", "draft_version": 1, "logged": True}
        rows = [doc(5, {"id": 5, "ticket": "PROJ-5", **logged, "closed": "2026-01-01T10:00:00.000Z"}, 3),
                doc(6, {"id": 6, "ticket": "PROJ-6", **logged, "closed": jq.utc_stamp(jq.dt.datetime.now(jq.dt.timezone.utc))}, 2),
                doc(7, {"id": 7, "ticket": "PROJ-7", **logged}, 2)]
        report = jq.status(empty_db(rows=rows))
        self.assertEqual((report["open"], report["to_log"], report["log_ops"]), ([], [], []))
        # Row 5's choice wasn't read, so it is left: deleting it would need its version.
        self.assertEqual([(o["path"], o["ifVersion"]) for o in report["prune_ops"]], [("rows/5", 3), ("drafts/5", 1)])

    def test_a_pruned_rows_deletes_share_one_call(self):
        logged = {"drafted": "a", "draft_version": 1, "logged": True, "closed": "2026-01-01T10:00:00.000Z"}
        rows = [doc(i, {"id": i, "ticket": "PROJ-1", **logged}) for i in range(1, 18)]
        choices = [doc(i, {"action": "done", "item_updated": "a", "at": "2026-01-01T10:00:00.000Z"}) for i in range(1, 18)]
        ops = jq.status(empty_db(rows=rows, choices=choices))["prune_ops"]
        self.assertEqual(len(ops), 51)
        calls = jq.batches(ops)
        self.assertEqual([len(call) for call in calls], [48, 3])
        self.assertEqual(rows_split_across_calls(calls), ([], []))

    def test_cutoff_is_thirty_days_ago_as_the_page_writes_times(self):
        stamp = jq.cutoff()
        self.assertRegex(stamp, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")
        self.assertAlmostEqual(jq.age_days(stamp), jq.KEEP_CLOSED_DAYS, places=3)


class CommandLine(unittest.TestCase):
    """The script against a throwaway home folder holding the test settings."""

    def run_script(self, *args, stdin="", with_settings=True, settings_changes=None):
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home)
        if with_settings:
            target = Path(home) / ".claude" / "state" / "jira-ticket-flow" / "settings.json"
            target.parent.mkdir(parents=True)
            data = json.loads(FIXTURE.read_text(encoding="utf-8"))
            data.update(settings_changes or {})
            target.write_text(json.dumps(data), encoding="utf-8")
        return subprocess.run([sys.executable, str(SCRIPT), *args], input=stdin, capture_output=True, text=True,
                              env={"HOME": home, "PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"})

    def test_check_reports_refusals(self):
        out = self.run_script("check", stdin=json.dumps([{"ticket": "PROJ-1", "comment": "x", "status_to": "Blocked"}]))
        self.assertEqual(out.returncode, 1)
        self.assertIn("draft 1 (PROJ-1)", out.stderr)

    def test_bad_drafts_on_stdin_are_named(self):
        out = self.run_script("check", stdin="[{")
        self.assertEqual(out.returncode, 1)
        self.assertIn("could not read the drafts from stdin", out.stderr)
        self.assertNotIn("Traceback", out.stderr)

    def test_unreadable_db_file_is_named(self):
        out = self.run_script("status", "--db", "/no/such/file.json")
        self.assertEqual(out.returncode, 1)
        self.assertIn("could not read the db reads", out.stderr)
        self.assertNotIn("Traceback", out.stderr)

    def test_missing_settings_stop_check_but_not_status(self):
        out = self.run_script("check", stdin="[]", with_settings=False)
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("setup", out.stderr)
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"rows": [], "choices": []}, f)
        self.addCleanup(Path(f.name).unlink)
        self.assertEqual(self.run_script("status", "--db", f.name, with_settings=False).returncode, 0)
        cutoff = self.run_script("cutoff", with_settings=False)
        self.assertEqual(cutoff.returncode, 0, cutoff.stderr)
        self.assertRegex(cutoff.stdout.strip(), r"Z$")

    def test_render_has_no_row_data_and_inlines_assets(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.run_script("render", "--out", tmp)
            self.assertEqual(out.returncode, 0, out.stderr)
            page = (Path(tmp) / "index.html").read_text()
        self.assertIn("render id:", out.stdout)
        self.assertIn("onSnapshot", page)
        self.assertIn(".only{", page)
        data = page.split('<script type="application/json" id="page-data">', 1)[1].split("</script>", 1)[0]
        self.assertEqual(set(json.loads(data)), {"render_id", "server"})

    def test_render_and_declaration_use_the_configured_connector(self):
        work = {"connector": "Jira (Work)"}
        with tempfile.TemporaryDirectory() as tmp:
            out = self.run_script("render", "--out", tmp, settings_changes=work)
            self.assertEqual(out.returncode, 0, out.stderr)
            page = (Path(tmp) / "index.html").read_text()
        data = page.split('<script type="application/json" id="page-data">', 1)[1].split("</script>", 1)[0]
        self.assertEqual(json.loads(data)["server"], "Jira (Work)")
        out = self.run_script("declaration", settings_changes=work)
        self.assertEqual(json.loads(out.stdout)["mcp"]["servers"][0]["server"], "Jira (Work)")

    def test_prepare_reads_the_db_as_the_tools_print_it(self):
        pending = {"ticket": "PROJ-2", "source": "ticket-flow", "moment": "start", "drafted": "d2",
                   "draft_version": 2, "body_hash": "old", "logged": False}
        reads = {"rows": [{"id": "1", "data": {"id": 1, "ticket": "PROJ-1", "source": "ticket-flow", "moment": "start",
                                               "drafted": "d1", "draft_version": 1, "logged": False}, "version": 3},
                          {"id": 2, "data": {"id": 2, **pending}, "version": 5},
                          {"id": "9"}, {"id": "10", "data": "not a document"}, "junk"],
                 "choices": [{"id": 1, "data": {"action": "approve", "item_updated": "d1"}, "version": 2}],
                 "meta": [{"id": "next", "data": {"value": 7}, "version": 4}]}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(reads, f)
        self.addCleanup(Path(f.name).unlink)
        drafts = [draft(ticket="PROJ-1"), draft(ticket="PROJ-2"), draft(ticket="PROJ-3")]
        out = self.run_script("prepare", "--db", f.name, stdin=json.dumps(drafts))
        self.assertEqual(out.returncode, 0, out.stderr)
        result = json.loads(out.stdout)
        report = result["report"]
        self.assertEqual((report["kept_decided"], report["replaced"], report["queued"]), ([1], [2], [7]))
        ops = {o["path"]: o for call in result["db_write_calls"] for o in call}
        self.assertEqual((ops["meta/next"]["data"], ops["meta/next"]["ifVersion"]), ({"value": 8}, 4))
        self.assertEqual((ops["rows/2"]["ifVersion"], ops["drafts/2"]["ifVersion"]), (5, 2))
        self.assertNotIn("ifVersion", ops["rows/7"])
        self.assertFalse({"rows/1", "drafts/1", "rows/9", "rows/10"} & set(ops))

    def test_the_declaration_names_every_tool_the_page_calls(self):
        script = (SCRIPT.parent.parent / "assets" / "queue_page.js").read_text()
        # Every connector call goes through call(), and each names its tool in quotes.
        self.assertEqual(script.count("callTool("), 1)
        self.assertEqual(re.findall(r"\bcall\((?!')", script), ["call("])  # the definition only
        self.assertEqual(set(re.findall(r"\bcall\('(\w+)'", script)), set(jq.PAGE_TOOLS))
        # executeWrite only makes links (D2 b).
        self.assertEqual(script.count("call('executeWrite'"), 1)
        self.assertEqual(re.findall(r"\bcall\('executeWrite', \{name: '(\w+)'", script), ["createJiraIssueLink"])

    def test_render_has_every_id_the_page_script_uses(self):
        page = jq.render("r1", "Atlassian MCP")
        script = (SCRIPT.parent.parent / "assets" / "queue_page.js").read_text()
        # $() and getElementById() name ids directly, set() names the counts, and section()'s
        # return values are ids too; page_test.mjs's PAGE_IDS lists the ids its fake page has.
        used = set()
        for pattern in (r"\$\('([\w-]+)'\)", r"getElementById\('([\w-]+)'\)", r"\bset\('([\w-]+)'"):
            used |= set(re.findall(pattern, script))
        section = re.search(r"function section\(id\) \{(.*?)\n\}", script, re.S).group(1)
        used |= set(re.findall(r"return '([\w-]+)';", section))
        fake = re.search(r"const PAGE_IDS = \[(.*?)\];", (HERE / "page_test.mjs").read_text(), re.S).group(1)
        used |= set(re.findall(r"'([\w-]+)'", fake))
        self.assertTrue({"n-post", "to-post", "log"} <= used)
        missing = sorted(i for i in used if f'id="{i}"' not in page)
        self.assertEqual(missing, [], "ids the script uses but render() lacks")


class PageAsset(unittest.TestCase):
    def test_a_missing_file_and_a_closing_tag_are_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "queue_page.js").write_text("const a = '</SCRIPT>';", encoding="utf-8")
            with mock.patch.object(jq, "ASSETS", Path(folder)):
                with self.assertRaisesRegex(jq.QueueError, "holds </script"):
                    jq.page_asset("queue_page.js")
                with self.assertRaisesRegex(jq.QueueError, "cannot render the queue page"):
                    jq.page_asset("queue_page.css")



class PageFreshness(unittest.TestCase):
    """prepare tells Claude when the live page was built from other code or another declaration."""

    def db(self, render_id=None):
        return empty_db(meta=[doc("render", {"id": render_id})] if render_id else [])

    def test_render_id_keeps_the_page_format_and_ends_with_the_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = CommandLine.run_script(self, "render", "--out", tmp)
        self.assertEqual(out.returncode, 0, out.stderr)
        render_id = out.stdout.split("render id:", 1)[1].strip()
        self.assertRegex(render_id, r"^\d{8}T\d{12}-[0-9a-f]+$")  # renderTime() in queue_page.js
        self.assertTrue(render_id.endswith("-" + jq.page_hash("Atlassian MCP")))
        self.assertEqual(jq.page_state(self.db(render_id), "Atlassian MCP"), "current")

    def test_other_or_missing_pages_need_publishing(self):
        self.assertEqual(jq.page_state(self.db(), "Atlassian MCP"), "publish and declare")
        self.assertEqual(jq.page_state(self.db("20261214T120000000000-1a2b3c4d"), "Atlassian MCP"), "publish and declare")
        current = "20261214T120000000000-" + jq.page_hash("Atlassian MCP")
        self.assertEqual(jq.page_state(self.db(current), "Jira (Work)"), "publish and declare")

    def test_hash_follows_the_code_and_the_declaration(self):
        before = jq.page_hash("Atlassian MCP")
        with mock.patch.object(jq, "PAGE_TOOLS", jq.PAGE_TOOLS[:-1]):
            self.assertNotEqual(jq.page_hash("Atlassian MCP"), before)
        with mock.patch.object(jq, "page_asset", lambda name: "/* other code */"):
            self.assertNotEqual(jq.page_hash("Atlassian MCP"), before)

    def test_unreadable_page_files_say_unknown(self):
        def missing(name):
            raise jq.QueueError("cannot render the queue page: gone")
        with mock.patch.object(jq, "page_asset", missing):
            self.assertEqual(jq.page_state(self.db("x"), "Atlassian MCP"), "unknown")

    def test_declaration_names_the_connector_and_its_tools(self):
        out = CommandLine.run_script(self, "declaration")
        self.assertEqual(out.returncode, 0, out.stderr)
        server = json.loads(out.stdout)["mcp"]["servers"][0]
        self.assertEqual(server["server"], "Atlassian MCP")
        self.assertIn("createJiraIssue", server["tools"])
        self.assertIn("executeWrite", server["tools"])

    def test_prepare_reports_the_page(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"rows": [], "choices": [], "meta": []}, f)
        self.addCleanup(Path(f.name).unlink)
        out = CommandLine.run_script(self, "prepare", "--db", f.name, stdin=json.dumps([draft()]))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout)["report"]["page"], "publish and declare")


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

    def test_jira_site_must_be_a_bare_host(self):
        for value in ("https://example.atlassian.net", "example.atlassian.net/", "example atlassian.net", " example.atlassian.net"):
            with self.subTest(value=value):
                self.assertRefused(dict(self.raw(), jira_site=value), "'jira_site'")

    def test_project_keys_must_be_capitals_and_digits(self):
        for key in ("proj", "P-1", "1PROJ", "PR OJ", "PROJ\n"):
            with self.subTest(key=key):
                data = self.raw()
                data["projects"][key] = data["projects"].pop("PROJ")
                self.assertRefused(data, f"project {key}: the key")

    def test_connector_when_given_must_be_a_name(self):
        for value in ("", "  ", None, 3):
            with self.subTest(value=value):
                self.assertRefused(dict(self.raw(), connector=value), "'connector'")
        self.assertEqual(settings.check(dict(self.raw(), connector="Jira (Work)"))["connector"], "Jira (Work)")

    def test_release_branch_when_given_must_be_a_name(self):
        for value in ("", None, 3):
            with self.subTest(value=value):
                data = self.raw()
                data["repos"]["example-api"]["release_branch"] = value
                self.assertRefused(data, "repo example-api: 'release_branch'")

    def test_default_ticket_must_be_a_ticket_key_in_any_project(self):
        for value in ("", "PROJ", "proj-1", "PROJ-1\n", 100):
            with self.subTest(value=value):
                data = self.raw()
                data["repos"]["example-api"]["default_ticket"] = value
                self.assertRefused(data, "repo example-api: 'default_ticket'")
        data = self.raw()
        data["repos"]["example-api"]["default_ticket"] = "OPS-12"  # comment-only rows may name a project outside the settings
        self.assertEqual(settings.check(data)["repos"]["example-api"]["default_ticket"], "OPS-12")
        data["repos"]["example-api"]["default_ticket"] = None  # none, as leaving it out
        settings.check(data)

    def test_optional_keys_can_be_left_out(self):
        data = self.raw()
        data.pop("connector", None)
        for repo in data["repos"].values():
            repo.pop("release_branch", None)
            repo.pop("default_ticket", None)
        settings.check(data)

    def test_a_saved_file_with_a_bad_value_does_not_load(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            path.write_text(json.dumps(dict(self.raw(), jira_site="https://example.atlassian.net")), encoding="utf-8")
            with self.assertRaises(settings.SettingsError) as caught:
                settings.load(path)
        self.assertIn("'jira_site'", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
