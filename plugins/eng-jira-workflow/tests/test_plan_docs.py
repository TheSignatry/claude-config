"""Tests for plan_docs.py, the cached index of a person's plan docs in Claude Docs.

Run from the repo root:
    python3 -m unittest discover -s plugins/eng-jira-workflow/tests
The command-line tests run the script with a throwaway home folder. All data here is synthetic.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "skills" / "jira-ticket-flow" / "scripts" / "plan_docs.py"
sys.path.insert(0, str(SCRIPT.parent))
import plan_docs as pd  # noqa: E402

SLUG = "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"
SHORT = "AbCdEfGhJkLmNpQrStUvWx"
URL = f"https://claude.ai/artifact/{SHORT}"
TICKET = "https://example.atlassian.net/browse/PROJ-12"
OTHER = "https://example.atlassian.net/browse/PROJ-123"


def doc(n, **kw):
    """Entry n, with its own slug and link."""
    base = {"slug": f"abcdef{n:02d}-abcd-4abc-8abc-abcdefabcdef", "url": f"https://claude.ai/artifact/{'x' * 20}{n:02d}",
            "title": f"Plan: doc {n}", "project": "example-api", "status": "active", "jira": [], "branches": [], "prs": []}
    base.update(kw)
    return pd.entry(**base)


class DocId(unittest.TestCase):
    def test_every_link_form_gives_the_same_id(self):
        for value in (SHORT, URL, URL + "/", f"https://claude.ai/code/artifact/{SHORT}",
                      f"https://claude.ai/artifact/Plan-PROJ-12-Retry-uploads-{SHORT}", URL + "?tab=1"):
            with self.subTest(value=value):
                self.assertEqual(pd.doc_id(value), SHORT)
        self.assertEqual(pd.doc_id(SLUG.upper()), SLUG)
        self.assertEqual(pd.doc_id(f"https://claude.ai/artifact/{SLUG}"), SLUG)


class Entry(unittest.TestCase):
    def test_refusals(self):
        cases = [
            ("slug", {"slug": SHORT}, "isn't a doc slug"),
            ("link", {"url": "claude.ai/artifact/x"}, "isn't a doc link"),
            ("title", {"title": " "}, "needs its title"),
            ("status", {"status": "finished"}, "status must be one of"),
            ("list", {"jira": TICKET}, "jira must be a list"),
            ("empty value", {"prs": [""]}, "prs must be a list"),
        ]
        for name, change, words in cases:
            with self.subTest(name), self.assertRaises(pd.PlanDocsError) as caught:
                doc(1, **change)
            self.assertIn(words, str(caught.exception))

    def test_values_are_trimmed_and_kept_once(self):
        item = doc(1, slug=SLUG.upper(), jira=[TICKET, f" {TICKET} "])
        self.assertEqual((item["slug"], item["jira"]), (SLUG, [TICKET]))


class Find(unittest.TestCase):
    def test_rules_in_order(self):
        by_branch = doc(1, jira=[TICKET, OTHER], branches=["example-api proj12-fix"])
        only_ticket = doc(2, jira=[TICKET])
        parent = doc(3, jira=[OTHER, TICKET])
        gone = doc(4, jira=[TICKET], status="gone")
        docs = [by_branch, only_ticket, parent, gone]
        self.assertEqual(pd.find(docs, TICKET, plan=parent["url"]), parent["url"], "rule 1: the row's plan")
        self.assertEqual(pd.find(docs, TICKET, plan=parent["slug"]), parent["url"], "a slug works as the plan")
        self.assertEqual(pd.find(docs, TICKET, branch="example-api proj12-fix"), by_branch["url"], "rule 2")
        self.assertEqual(pd.find(docs, TICKET, branch="other-repo proj12-fix"), only_ticket["url"], "rule 3")
        self.assertEqual(pd.find(docs, TICKET), only_ticket["url"], "a parent plan never matches by URL")

    def test_none_and_several(self):
        self.assertEqual(pd.find([doc(1, jira=[OTHER])], TICKET), "none", "PROJ-123 never matches PROJ-12")
        self.assertEqual(pd.find([doc(1, jira=[TICKET]), doc(2, jira=[TICKET])], TICKET), "several")
        self.assertEqual(pd.find([doc(1, jira=[TICKET], status="gone")], TICKET), "none")


class Rebuild(unittest.TestCase):
    def test_refusals(self):
        for raw, words in (({"docs": []}, "JSON list"), (["x"], "JSON object"),
                           ([doc(1), doc(1)], "listed twice"), ([dict(doc(1), status="finished")], "status")):
            with self.subTest(words), self.assertRaises(pd.PlanDocsError) as caught:
                pd.rebuild(raw)
            self.assertIn(words, str(caught.exception))

    def test_missing_lists_and_project_default(self):
        item = pd.rebuild([{"slug": SLUG, "url": URL, "title": "Plan: PROJ-12 Retry uploads"}])[0]
        self.assertEqual((item["status"], item["jira"], item["project"]), ("draft", [], ""))


class CommandLine(unittest.TestCase):
    """The script against a throwaway home folder."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home)
        self.index = self.home / ".claude" / "state" / "jira-ticket-flow" / "plan-docs.json"

    def run_script(self, *args, ok=True):
        result = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                                env={"HOME": str(self.home), "PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"})
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def test_no_index_until_the_first_doc(self):
        self.assertEqual(self.run_script("find", "--ticket", TICKET).stdout, "no-index\n")
        self.assertEqual(self.run_script("open").stdout, "no-index\n")
        self.assertFalse(self.index.exists())

    def test_a_plan_from_creation_to_done(self):
        self.run_script("add", "--slug", SLUG, "--url", URL, "--title", "Plan: Retry uploads", "--project", "example-api")
        self.run_script("set", URL, "--title", "Plan: PROJ-12 Retry uploads")
        self.run_script("add-to", SLUG, "jira", TICKET)
        self.run_script("add-to", f"https://claude.ai/artifact/Plan-PROJ-12-{SHORT}", "branches", "example-api proj12-fix")
        self.run_script("set", SLUG, "--status", "active")
        self.assertEqual(self.run_script("find", "--ticket", TICKET).stdout, URL + "\n")
        opened = json.loads(self.run_script("open").stdout)
        self.assertEqual([(d["title"], d["jira"], d["branches"]) for d in opened],
                         [("Plan: PROJ-12 Retry uploads", [TICKET], ["example-api proj12-fix"])])
        self.run_script("set", SLUG, "--status", "done")
        self.assertEqual(json.loads(self.run_script("open").stdout), [])
        written = sorted(str(p.relative_to(self.home)) for p in self.home.rglob("*") if p.is_file())
        self.assertEqual(written, [".claude/state/jira-ticket-flow/plan-docs.json"], "nothing else written")

    def test_mistakes_are_named_and_change_nothing(self):
        self.run_script("add", "--slug", SLUG, "--url", URL, "--title", "Plan: Retry uploads")
        before = self.index.read_text()
        for args, words in ((("add", "--slug", SLUG, "--url", URL, "--title", "T"), "already in the index"),
                            (("set", "https://claude.ai/artifact/" + "y" * 22, "--status", "done"), "isn't in the index"),
                            (("set", SLUG), "needs --status"),
                            (("add-to", SLUG, "prs", " "), "prs must be a list")):
            with self.subTest(words):
                result = self.run_script(*args, ok=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(words, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(self.index.read_text(), before)

    def test_a_damaged_index_says_to_rebuild_and_rebuild_replaces_it(self):
        self.index.parent.mkdir(parents=True)
        self.index.write_text("{not json")
        result = self.run_script("open", ok=False)
        self.assertIn("rebuild it from the docs", result.stderr)
        rebuilt = self.home / "rebuilt.json"
        rebuilt.write_text(json.dumps([{"slug": SLUG, "url": URL, "title": "Plan: PROJ-12 Retry uploads",
                                        "status": "active", "jira": [TICKET]}]))
        self.assertEqual(self.run_script("rebuild", "--from", str(rebuilt)).stdout, "indexed 1 plan docs\n")
        self.assertEqual(self.run_script("find", "--ticket", TICKET).stdout, URL + "\n")
        self.assertEqual(list(self.index.parent.glob(self.index.name + ".*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
