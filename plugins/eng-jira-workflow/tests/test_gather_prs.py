"""Tests for gather_prs.py: matching PRs to tickets, the event window, and the output.

Run from the repo root:
    python3 -m unittest discover -s plugins/eng-jira-workflow/tests
gh and git are never run: the tests stand in for them. All data here is synthetic.
"""

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "skills" / "jira-pr-sync" / "scripts" / "gather_prs.py"
sys.path.insert(0, str(SCRIPT.parent))
import gather_prs as g  # noqa: E402

sys.path.insert(0, str(HERE.parent / "skills" / "jira-ticket-flow" / "scripts"))
import settings  # noqa: E402

CONFIG = settings.load(HERE / "fixtures" / "settings.json")


class JiraKeys(unittest.TestCase):
    def test_key_forms(self):
        cases = {
            "PROJ-12: fix totals": ["PROJ-12"],
            "proj12-fix-totals": ["PROJ-12"],
            "proj_12_fix": ["PROJ-12"],
            "Proj-12 and PROJ-12 again": ["PROJ-12"],
            "PROJ-12 then PROJ-9": ["PROJ-12", "PROJ-9"],
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(g.jira_keys(text, ["PROJ"]), want)

    def test_no_match_inside_a_word_or_on_long_numbers(self):
        for text in ("XPROJ-12", "subproj12", "PROJ-1234567", "PROJECT-12", "", None):
            with self.subTest(text=text):
                self.assertEqual(g.jira_keys(text, ["PROJ"]), [])

    def test_a_key_that_starts_another_key(self):
        self.assertEqual(g.jira_keys("PR-5 and PRX-6", ["PR", "PRX"]), ["PR-5", "PRX-6"])
        self.assertEqual(g.jira_keys("prx6-branch", ["PR", "PRX"]), ["PRX-6"])


def pr(**over):
    base = {"number": 20, "title": "PROJ-12: fix totals", "url": "https://github.com/example-org/example-api/pull/20",
            "state": "OPEN", "isDraft": False, "baseRefName": "dev", "headRefName": "proj12-fix-totals",
            "author": {"login": "someone"}, "createdAt": "2026-12-01T00:00:00Z", "mergedAt": None,
            "closedAt": None, "body": ""}
    base.update(over)
    return base


MERGED = {"state": "MERGED", "mergedAt": "2026-12-03T00:00:00Z", "closedAt": "2026-12-03T00:00:00Z"}


def main_exit(test, **fakes):
    """main()'s exit message, with the named module functions replaced by fakes."""
    with mock.patch.object(g, "load_settings", return_value=CONFIG), mock.patch.object(sys, "argv", ["gather_prs.py"]), \
            mock.patch.multiple(g, **fakes):
        with test.assertRaises(SystemExit) as caught:
            g.main()
    return str(caught.exception)


class EventsInWindow(unittest.TestCase):
    def test_events_since_the_first_day(self):
        earlier = "2026-11-20T00:00:00Z"
        cases = [
            ("opened on the first day", pr(), [{"event": "opened", "at": "2026-12-01T00:00:00Z"}]),
            ("opened the day before", pr(createdAt="2026-11-30T23:59:59Z"), []),
            ("merged inside", pr(createdAt=earlier, **MERGED), [{"event": "merged", "at": "2026-12-03T00:00:00Z"}]),
            ("closed without merging", pr(createdAt=earlier, state="CLOSED", closedAt="2026-12-03T00:00:00Z"),
             [{"event": "closed", "at": "2026-12-03T00:00:00Z"}]),
        ]
        for name, listing, events in cases:
            with self.subTest(name):
                self.assertEqual(g.events_in_window(listing, "2026-12-01"), events)


class FirstParagraph(unittest.TestCase):
    def test_skips_comments_and_headings(self):
        body = "<!-- template note -->\n\n## Summary\n\nFixes the totals\nin the report.\n\nMore."
        self.assertEqual(g.first_paragraph(body), "Fixes the totals in the report.")

    def test_empty_and_capped(self):
        self.assertEqual(g.first_paragraph(None), "")
        self.assertEqual(len(g.first_paragraph("x" * 1000)), 400)


class Main(unittest.TestCase):
    """The whole run, with gh answered from canned listings."""

    def run_main(self, listings, commits=(), repo_args=(), names=None):
        names = names or {"example-api": "example-api"}
        def fake_gh(*args):
            if args[:2] == ("api", "user"):
                return "me\n"
            if args[:2] == ("pr", "view"):
                return "".join(f"{c}\n" for c in commits)
            state = args[args.index("--state") + 1]
            fields = args[args.index("--json") + 1].split(",")  # gh returns only the fields asked for
            return json.dumps([{k: p[k] for k in fields if k in p} for p in listings.get(state, [])])

        out = io.StringIO()
        with mock.patch.object(g, "load_settings", return_value=CONFIG), \
                mock.patch.object(g, "find_repos", return_value=([("example-api", "example-org/example-api")], names)), \
                mock.patch.object(g, "run_gh", side_effect=fake_gh), \
                mock.patch.object(sys, "argv", ["gather_prs.py", "--since", "2026-12-01", *repo_args]), \
                redirect_stdout(out):
            g.main()
        return json.loads(out.getvalue())

    def test_release_pr_collects_the_keys_its_commits_name(self):
        release = pr(number=30, title="Release", baseRefName="main", headRefName="dev",
                     createdAt="2026-12-02T00:00:00Z", **MERGED)
        result = self.run_main({"all": [release]}, commits=["Merge pull request 20 from example-org/proj12-fix",
                                                           "PROJ-14: tidy"])
        row = result["pull_requests"][0]
        self.assertTrue(row["is_release_pr"])
        self.assertEqual(row["release_keys"], ["PROJ-12", "PROJ-14"])

    def test_a_merge_into_dev_is_not_a_release(self):
        row = self.run_main({"all": [pr(**MERGED)]})["pull_requests"][0]
        self.assertFalse(row["is_release_pr"])
        self.assertEqual(row["linked_keys"], ["PROJ-12"])

    def test_repo_settings_appear_once_per_repo(self):
        result = self.run_main({"all": [pr(**MERGED), pr(number=21)]})
        self.assertEqual(result["repo_settings"], {"example-api": {
            "slug": "example-org/example-api", "configured": True, "dev_branch": "dev",
            "release_branch": "main", "default_ticket": None}})
        self.assertNotIn("dev_branch", result["pull_requests"][0])

    def test_open_prs_are_indexed_by_key(self):
        result = self.run_main({"open": [pr()]})
        self.assertEqual(result["open_prs_by_key"], {"PROJ-12": [pr()["url"]]})

    def test_a_repo_named_by_its_worktree_folder_stays_in_scope(self):
        names = {"example-api": "example-api", "example-api-pr12": "example-api"}
        result = self.run_main({"all": [pr()]}, repo_args=["Example-API-PR12"], names=names)
        self.assertEqual(result["errors"], [])
        self.assertEqual([row["number"] for row in result["pull_requests"]], [pr()["number"]])

    def test_an_unknown_repo_name_is_an_error_and_lists_nothing(self):
        result = self.run_main({"all": [pr()]}, repo_args=["nowhere"])
        self.assertEqual([e["repo"] for e in result["errors"]], ["nowhere"])
        self.assertEqual(result["pull_requests"], [])


class Login(unittest.TestCase):
    def test_a_failed_first_call_is_named_as_it_happened(self):
        message = main_exit(self, run_gh=mock.Mock(side_effect=RuntimeError("gh api gave no answer in 120 seconds")))
        self.assertIn("gh api user failed", message)
        self.assertIn("no answer", message)


class GithubSlug(unittest.TestCase):
    def slug(self, url):
        answer = subprocess.CompletedProcess([], 0, stdout=url + "\n", stderr="")
        with mock.patch.object(g.subprocess, "run", return_value=answer):
            return g.github_slug(Path("repo"))

    def test_remote_forms(self):
        for url in ("git@github.com:Org/repo.git", "https://github.com/Org/repo.git", "https://github.com/Org/repo",
                    "ssh://git@github.com/Org/repo.git", "https://someone@github.com/Org/repo.git",
                    "git@github.com-work:Org/repo.git"):
            with self.subTest(url=url):
                self.assertEqual(self.slug(url), "Org/repo")

    def test_other_hosts_give_none(self):
        for url in ("git@notgithub.com:Org/repo.git", "https://github.com.evil.example/Org/repo",
                    "git@gitlab.com:Org/repo.git", ""):
            with self.subTest(url=url):
                self.assertIsNone(self.slug(url))


class FindRepos(unittest.TestCase):
    def found(self, folders, config=CONFIG):
        """find_repos over a throwaway repos folder; folders maps a name to (slug, .git is a folder)."""
        with tempfile.TemporaryDirectory() as root:
            for name, (_, full_clone) in folders.items():
                (Path(root) / name).mkdir()
                git = Path(root) / name / ".git"
                git.mkdir() if full_clone else git.write_text("gitdir: elsewhere\n")
            slugs = {name: slug for name, (slug, _) in folders.items()}
            with mock.patch.object(g, "github_slug", side_effect=lambda d: slugs[d.name]):
                return g.find_repos(dict(config, repos_root=root))

    def test_a_worktree_and_a_second_clone_count_once(self):
        repos, names = self.found({
            "example-api": ("example-org/example-api", True),
            "example-api-pr12": ("example-org/example-api", False),
            "api-copy": ("Example-Org/Example-API", True),
            "elsewhere": ("other-org/elsewhere", True),
        })
        self.assertEqual(repos, [("example-api", "example-org/example-api")])
        self.assertEqual(names, {"example-api": "example-api", "example-api-pr12": "example-api",
                                 "api-copy": "example-api"})

    def test_the_folder_named_in_settings_is_kept(self):
        repos, _ = self.found({"a-clone": ("example-org/example-api", True),
                               "example-api": ("example-org/example-api", False)})
        self.assertEqual(repos, [("example-api", "example-org/example-api")])

    def test_a_full_clone_beats_a_worktree_then_the_first_name_wins(self):
        unnamed = dict(CONFIG, repos={})
        repos, _ = self.found({"a-worktree": ("example-org/web", False), "b-clone": ("example-org/web", True)}, unnamed)
        self.assertEqual(repos, [("b-clone", "example-org/web")])
        repos, _ = self.found({"a-clone": ("example-org/web", True), "b-clone": ("example-org/web", True)}, unnamed)
        self.assertEqual(repos, [("a-clone", "example-org/web")])

    def test_the_repo_name_finds_a_folder_named_otherwise(self):
        _, names = self.found({"api-main": ("example-org/example-api", True)}, dict(CONFIG, repos={}))
        self.assertEqual(names, {"example-api": "api-main", "api-main": "api-main"})

    def test_a_missing_repos_folder_raises_a_settings_error(self):
        with tempfile.TemporaryDirectory() as folder:
            config = dict(CONFIG, repos_root=str(Path(folder) / "gone"))
            with self.assertRaises(settings.SettingsError) as caught:
                g.find_repos(config)
        self.assertIn("'repos_root'", str(caught.exception))

    def test_main_stops_with_the_settings_message(self):
        missing = settings.SettingsError("'repos_root' /gone is not a folder")
        message = main_exit(self, run_gh=mock.Mock(return_value="me\n"), find_repos=mock.Mock(side_effect=missing))
        self.assertEqual(message, "jira-ticket-flow settings: 'repos_root' /gone is not a folder")


class RunGh(unittest.TestCase):
    def test_a_hung_call_becomes_an_error_the_run_reports(self):
        with mock.patch.object(g.subprocess, "run", side_effect=subprocess.TimeoutExpired("gh", 120)):
            with self.assertRaises(RuntimeError) as caught:
                g.run_gh("pr", "list")
        self.assertIn("no answer", str(caught.exception))


class Settings(unittest.TestCase):
    def test_missing_settings_stop_the_script_with_a_message(self):
        with tempfile.TemporaryDirectory() as home:
            result = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True,
                                    env={"HOME": home, "PATH": "/usr/bin:/bin"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("jira-ticket-flow settings: no settings", result.stderr)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
