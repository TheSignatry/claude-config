"""Runs the queue page tests (page_test.mjs) under unittest, so the repo's test command covers them.

Run from the repo root:
    python3 -m unittest discover -s plugins/eng-jira-workflow/tests
Skipped when node isn't installed. All data in page_test.mjs is synthetic.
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
PAGE_SCRIPT = HERE.parent / "skills" / "jira-ticket-flow" / "assets" / "queue_page.js"
sys.path.insert(0, str(PAGE_SCRIPT.parent.parent / "scripts"))
import jira_queue as jq  # noqa: E402
import settings  # noqa: E402


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Page(unittest.TestCase):
    def test_page_checks_pass(self):
        # The page also loads rows that prepare wrote, so the two sides agree on field names.
        config = settings.load(HERE / "fixtures" / "settings.json")
        draft = jq.check({"ticket": "PROJ-1", "source": "ticket-flow", "moment": "start", "status_from": "To Do",
                          "status_to": "In Progress", "comment": "Work started in repo on branch proj1-x."}, config)
        ops, _ = jq.prepare({"rows": {}, "choices": {}, "meta": {}}, [draft], config)
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"db_write_calls": jq.batches(ops)}, f)
        self.addCleanup(os.unlink, f.name)
        env = {**os.environ, "QUEUE_OPS": f.name, "TZ": "America/New_York"}  # fixed, for the local-date check
        result = subprocess.run(["node", str(HERE / "page_test.mjs"), str(PAGE_SCRIPT)],
                                capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(result.returncode, 0, result.stdout[-2000:] + result.stderr[-4000:])
        self.assertIn("page checks passed", result.stdout)


if __name__ == "__main__":
    unittest.main()
