#!/usr/bin/env python3
"""Tests for reading pages from the v2 Atlassian connector. Run from the skill
directory:

    python3 -m unittest discover -s tests

v2 differs from v1 in four ways the reports care about: every page is wrapped
in {"data": {...}}; custom fields sit under fields.customFields keyed by
display label ({"id": "customfield_N", "value": ...}); the compact view sends
statusCategory with a name but no key; and no issue carries a webUrl.

The equivalence test converts the existing pseudonymized focus fixture to the
v2 shape, so no new connector data enters the repo.
"""
import copy
import json
import sys
import unittest
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
sys.path.insert(0, str(SKILL / "scripts"))

import focus  # noqa: E402
import jira_report  # noqa: E402
from jira_report import collect_pages, normalize_issue  # noqa: E402

FIX = HERE / "fixtures" / "focus_2026-10-24"
TODAY = date(2026, 10, 24)
CATEGORY_NAMES = {v: k for k, v in jira_report.STATUS_CATEGORY_KEYS.items()}


def to_v2_issue(issue):
    """One v1 node rewritten the way the v2 compact view returns it."""
    issue = copy.deepcopy(issue)
    issue.pop("webUrl", None)
    fields = issue.get("fields", {})
    custom = {}
    for k in [k for k in fields if k.startswith("customfield_")]:
        value = fields.pop(k)
        entry = {"id": k}
        if value is not None:
            entry["value"] = value
        custom[f"Label {k}"] = entry
    if custom:
        fields["customFields"] = custom
    category = (fields.get("status") or {}).get("statusCategory")
    if isinstance(category, dict) and category.get("key") in CATEGORY_NAMES:
        fields["status"]["statusCategory"] = {"name": CATEGORY_NAMES[category["key"]]}
    return issue


def pages_of(raw_value):
    """The fixture stores each query as a list of v1 pages; flatten to nodes."""
    nodes = []
    for page in raw_value:
        nodes.extend(page["issues"] if isinstance(page, dict) and "issues" in page else [page])
    return nodes


class NormalizeIssue(unittest.TestCase):
    def test_custom_fields_move_to_their_ids(self):
        issue = {"key": "TRM-1", "fields": {"summary": "x", "customFields": {
            "Roadmap": {"id": "customfield_10139", "value": {"value": "Now"}},
            "Idea archived": {"id": "customfield_10261"}}}}
        f = normalize_issue(issue)["fields"]
        self.assertEqual(f["customfield_10139"], {"value": "Now"})
        self.assertIsNone(f["customfield_10261"])
        self.assertNotIn("customFields", f)
        self.assertEqual(f["summary"], "x")

    def test_top_level_id_wins(self):
        issue = {"key": "TRM-1", "fields": {"customfield_10139": "v1", "customFields": {
            "Roadmap": {"id": "customfield_10139", "value": "v2"}}}}
        self.assertEqual(normalize_issue(issue)["fields"]["customfield_10139"], "v1")

    def test_status_category_key_from_name(self):
        for name, key in jira_report.STATUS_CATEGORY_KEYS.items():
            issue = {"key": "SUP-1", "fields": {"status": {"name": "x", "statusCategory": {"name": name}}}}
            self.assertEqual(normalize_issue(issue)["fields"]["status"]["statusCategory"]["key"], key)

    def test_existing_key_and_unknown_name_untouched(self):
        kept = {"key": "SUP-1", "fields": {"status": {"statusCategory": {"key": "done", "name": "To Do"}}}}
        self.assertEqual(normalize_issue(kept)["fields"]["status"]["statusCategory"]["key"], "done")
        odd = {"key": "SUP-1", "fields": {"status": {"statusCategory": {"name": "Odd"}}}}
        self.assertNotIn("key", normalize_issue(odd)["fields"]["status"]["statusCategory"])

    def test_v1_node_passes_through(self):
        issue = {"key": "TRM-1", "webUrl": "u", "fields": {"customfield_10139": {"value": "Now"},
                                                          "status": {"statusCategory": {"key": "new"}}}}
        self.assertEqual(normalize_issue(copy.deepcopy(issue)), issue)

    def test_issue_without_fields(self):
        self.assertEqual(normalize_issue({"key": "TRM-1"}), {"key": "TRM-1"})


class DataEnvelope(unittest.TestCase):
    def test_inline_v2_page_collects(self):
        page = json.dumps({"data": {"isLast": True, "issues": [
            {"key": "TRM-1", "fields": {"customFields": {"Roadmap": {"id": "customfield_10139", "value": "Now"}}}}]}})
        raw = collect_pages([("product", page, "p.json")], {"queries": [{"id": "product"}]})
        self.assertEqual(raw["product"][0]["fields"]["customfield_10139"], "Now")

    def test_saved_v2_page_in_content_blocks(self):
        inner = json.dumps({"data": {"isLast": True, "issues": [{"key": "TRM-1", "fields": {}}]}})
        page = json.dumps([{"type": "text", "text": inner}])
        raw = collect_pages([("product", page, "p.json")])
        self.assertEqual([i["key"] for i in raw["product"]], ["TRM-1"])

    def test_v2_last_page_with_more_fails(self):
        page = json.dumps({"data": {"isLast": False, "nextPageToken": "t", "issues": []}})
        with self.assertRaises(jira_report.CollectError):
            collect_pages([("product", page, "p.json")])


class FocusEquivalence(unittest.TestCase):
    """The focus fixture read as v1 and as v2 gives the same, golden, report."""

    def test_v2_matches_golden(self):
        plan = json.loads((FIX / "plan.json").read_text())
        raw = json.loads((FIX / "raw.json").read_text())
        expected = json.loads((FIX / "expected_payload.json").read_text())
        results = {}
        for label, convert in (("v1", lambda i: i), ("v2", to_v2_issue)):
            pages = []
            for qid, value in raw.items():
                nodes = [convert(copy.deepcopy(i)) for i in pages_of(value)]
                body = {"isLast": True, "issues": nodes}
                pages.append((qid, json.dumps({"data": body} if label == "v2" else body), f"{qid}.json"))
            collected = collect_pages(pages)
            payload = focus.build_focus_report(plan, collected, TODAY)
            results[label] = json.loads(json.dumps(payload, ensure_ascii=False))
        self.assertEqual(results["v2"], results["v1"])
        self.assertEqual(results["v1"], expected)


class IssueUrls(unittest.TestCase):
    def test_url_built_from_site_without_weburl(self):
        self.assertEqual(jira_report._issue_url({"key": "SUP-9"}, "https://x.atlassian.net/browse/"),
                         "https://x.atlassian.net/browse/SUP-9")

    def test_weburl_kept_when_present(self):
        self.assertEqual(jira_report._issue_url({"key": "SUP-9", "webUrl": "u"}, "https://x/browse/"), "u")

    def test_report_rows_link_without_weburl(self):
        plan = {"cloud_id": "x.atlassian.net", "window_days": 14,
                "groups": {"product": [], "support": ["SUP"], "work": []}, "queries": []}
        raw = {"support": [{"key": "SUP-9", "fields": {"summary": "s", "status": {"name": "Open"},
                                                      "priority": {"name": "High"}, "duedate": "2026-10-01"}}]}
        report = jira_report.build_report(plan, raw, today=date(2026, 10, 24))
        self.assertEqual(report["support_detail"][0]["url"], "https://x.atlassian.net/browse/SUP-9")


class QueryView(unittest.TestCase):
    def test_every_query_gets_full_view(self):
        plan = {"queries": [{"id": "a"}, {"id": "b", "view": "evidence"}]}
        jira_report._with_view(plan)
        self.assertEqual([q["view"] for q in plan["queries"]], ["full", "evidence"])


if __name__ == "__main__":
    unittest.main()
