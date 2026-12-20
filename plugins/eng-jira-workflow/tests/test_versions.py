"""Tests that the plugin's version is the same everywhere it is written.

Run from the repo root:
    python3 -m unittest discover -s plugins/eng-jira-workflow/tests
The version and release date live in .claude-plugin/plugin.json (`version`, and
`release_date` under `metadata`, since the manifest has no top-level date key), in both
skills' SKILL.md frontmatter (flat `version` and `release_date` keys, as the repo's skills
use), and in the newest heading of _exclude/CHANGELOG.md. README.md, "Updating", says to change them together.
"""

import json
import re
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
SKILLS = ["jira-ticket-flow", "jira-pr-sync"]
VERSION_HEADING = re.compile(r"^## (\d+\.\d+\.\d+) — (\d{4}-\d{2}-\d{2})\b", re.MULTILINE)


def frontmatter(skill):
    """The top-level keys of a SKILL.md frontmatter block, as raw strings without quotes."""
    text = (PLUGIN / "skills" / skill / "SKILL.md").read_text(encoding="utf-8")
    match = re.match(r"---\n(.*?)\n---\n", text, re.DOTALL)
    if not match:
        raise AssertionError(f"{skill}/SKILL.md has no frontmatter block")
    keys = {}
    for line in match.group(1).splitlines():
        key = re.match(r"([A-Za-z_][\w-]*):\s*(.*)$", line)
        if key:
            keys[key.group(1)] = key.group(2).strip().strip('"').strip("'")
    return keys


class Versions(unittest.TestCase):
    def setUp(self):
        manifest = PLUGIN / ".claude-plugin" / "plugin.json"
        data = json.loads(manifest.read_text(encoding="utf-8"))
        self.version = data["version"]
        self.release_date = (data.get("metadata") or {}).get("release_date", "")

    def test_manifest_has_a_release_date(self):
        self.assertRegex(self.release_date, r"^\d{4}-\d{2}-\d{2}$", "plugin.json metadata.release_date")

    def test_skills_carry_the_plugin_version_and_release_date(self):
        dates = set()
        for skill in SKILLS:
            keys = frontmatter(skill)
            self.assertNotIn("metadata", keys, f"{skill}: version and release_date are flat keys")
            self.assertEqual(keys.get("version"), self.version, skill)
            self.assertRegex(keys.get("release_date", ""), r"^\d{4}-\d{2}-\d{2}$", skill)
            dates.add(keys["release_date"])
        self.assertEqual(dates, {self.release_date}, "the skills' release dates must match plugin.json")

    def test_changelog_leads_with_this_release(self):
        changelog = (PLUGIN / "_exclude" / "CHANGELOG.md").read_text(encoding="utf-8")
        newest = VERSION_HEADING.search(changelog)
        self.assertIsNotNone(newest, "_exclude/CHANGELOG.md has no '## X.Y.Z — YYYY-MM-DD' heading")
        self.assertEqual(newest.group(1), self.version)
        self.assertEqual(newest.group(2), self.release_date)


if __name__ == "__main__":
    unittest.main()
