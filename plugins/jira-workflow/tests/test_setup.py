"""Tests for setup: the session-start hook's setup offer, and settings.py's writer.

Run from the repo root:
    python3 -m unittest discover -s plugins/jira-workflow/tests
The hook runs as Claude Code would run it, with a throwaway home folder and a PATH that
does or doesn't hold stand-in git and gh commands. All data here is synthetic.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parent
HOOK = PLUGIN / "hooks" / "session_start.py"
SCRIPTS = PLUGIN / "skills" / "jira-ticket-flow" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import settings  # noqa: E402

GOOD = json.loads((HERE / "fixtures" / "settings.json").read_text(encoding="utf-8"))


class Hook(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home)
        self.state = self.home / ".claude" / "state" / "jira-ticket-flow"
        self.state.mkdir(parents=True)
        self.tools = self.home / "bin"
        self.tools.mkdir()
        for name in ("git", "gh"):
            tool = self.tools / name
            tool.write_text("#!/bin/sh\n")
            tool.chmod(0o755)

    def run_hook(self, source="startup", tools=True):
        env = {"HOME": str(self.home), "PATH": str(self.tools) if tools else str(self.home / "empty")}
        result = subprocess.run([sys.executable, str(HOOK)], input=json.dumps({"source": source}),
                                capture_output=True, text=True, env=env, check=True)
        if not result.stdout:
            return None
        return json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]

    def write_settings(self, text):
        (self.state / "settings.json").write_text(text, encoding="utf-8")

    def test_missing_settings_offer_setup_on_startup(self):
        text = self.run_hook()
        self.assertIn("Jira is the system of record", text)
        self.assertIn("jira-workflow setup", text)

    def test_bad_settings_offer_setup_with_the_reason(self):
        # Every bad file takes one path: load() raises and its message goes into the offer.
        # settings.check() has the full list of refusals; these are one of each kind.
        cases = [
            ("not JSON", "{not json", "jira-workflow setup"),
            ("not UTF-8", b'{"name": "Test Person \xe9"}', "could not read"),
            ("a refused value", json.dumps(dict(GOOD, repos_root="~no-such-user-here/Code")),
             "'repos_root' starts with an unknown home folder"),
            ("two places for plan notes", json.dumps(dict(GOOD, notes_dir="~/Plan Notes", plan_docs=True)), "not both"),
        ]
        for name, content, words in cases:
            with self.subTest(name):
                if isinstance(content, bytes):
                    (self.state / "settings.json").write_bytes(content)
                else:
                    self.write_settings(content)
                text = self.run_hook()
                self.assertIn("jira-workflow setup", text)
                self.assertIn(words, text)

    def test_good_settings_give_rules_only(self):
        self.write_settings(json.dumps(GOOD))
        text = self.run_hook()
        self.assertIn("Jira is the system of record", text)
        self.assertNotIn("jira-workflow setup", text)

    def test_notes_command_prints_where_plan_notes_go(self):
        env = {"HOME": str(self.home), "PATH": os.environ["PATH"]}
        command = [sys.executable, str(SCRIPTS / "settings.py"), "notes"]
        for changes, printed in (({}, "none\n"), ({"notes_dir": "~/Plan Notes"}, f"folder {self.home / 'Plan Notes'}\n"),
                                 ({"plan_docs": True}, "claude-docs\n")):
            with self.subTest(changes=changes):
                self.write_settings(json.dumps(dict(GOOD, **changes)))
                self.assertEqual(subprocess.run(command, capture_output=True, text=True, env=env, check=True).stdout,
                                 printed)

    def test_notes_dir_command_prints_the_folder_or_none(self):
        env = {"HOME": str(self.home), "PATH": os.environ["PATH"]}
        command = [sys.executable, str(SCRIPTS / "settings.py"), "notes-dir"]
        self.write_settings(json.dumps(GOOD))
        self.assertEqual(subprocess.run(command, capture_output=True, text=True, env=env, check=True).stdout, "none\n")
        self.write_settings(json.dumps(dict(GOOD, notes_dir="~/Plan Notes")))
        printed = subprocess.run(command, capture_output=True, text=True, env=env, check=True).stdout
        self.assertEqual(printed, str(self.home / "Plan Notes") + "\n")

    def test_no_offer_after_resume_clear_or_compact(self):
        for source in ("resume", "clear", "compact"):
            text = self.run_hook(source)
            self.assertIn("Jira is the system of record", text)
            self.assertNotIn("jira-workflow setup", text, source)

    def test_silent_without_git_and_gh(self):
        self.assertIsNone(self.run_hook(tools=False))

    def test_decline_command_writes_the_marker_the_hook_reads(self):
        subprocess.run([sys.executable, str(SCRIPTS / "settings.py"), "decline"], check=True, capture_output=True,
                       env={"HOME": str(self.home), "PATH": os.environ.get("PATH", "")})
        self.assertTrue((self.state / "setup-declined").exists())
        self.assertNotIn("jira-workflow setup", self.run_hook())


class Save(unittest.TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        self.path = Path(folder) / "state" / "settings.json"

    def test_empty_name_is_not_saved(self):
        with self.assertRaises(settings.SettingsError):
            settings.save(dict(GOOD, name=" "), self.path)
        self.assertFalse(self.path.exists())

    def test_saved_settings_load_back_and_clear_a_decline(self):
        self.path.parent.mkdir(parents=True)
        declined = self.path.with_name("setup-declined")
        declined.touch()
        settings.save(GOOD, self.path)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), GOOD)
        self.assertEqual(settings.load(self.path)["name"], GOOD["name"])
        self.assertFalse(declined.exists())


if __name__ == "__main__":
    unittest.main()
