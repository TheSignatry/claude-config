"""Runs the queue page tests (page_test.mjs) under unittest, so the repo's test command covers them.

Run from the repo root:
    python3 -m unittest discover -s plugins/jira-workflow/tests
Skipped when node isn't installed. All data in page_test.mjs is synthetic.
"""

import shutil
import subprocess
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
PAGE_SCRIPT = HERE.parent / "skills" / "jira-ticket-flow" / "assets" / "queue_page.js"


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Page(unittest.TestCase):
    def test_page_checks_pass(self):
        result = subprocess.run(["node", str(HERE / "page_test.mjs"), str(PAGE_SCRIPT)],
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout[-2000:] + result.stderr[-4000:])
        self.assertIn("page checks passed", result.stdout)


if __name__ == "__main__":
    unittest.main()
