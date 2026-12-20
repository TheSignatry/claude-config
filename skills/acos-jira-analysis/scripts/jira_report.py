#!/usr/bin/env python3
"""Deterministic engine for acos-jira-analysis.

This skill has no content judgment anywhere in it: every rule below — which
JQL to run, what counts as overdue vs. upcoming, how a row is formatted —
must produce the same answer for the same input every run. Claude's only job
(via SKILL.md) is to call the Atlassian MCP connector's
searchJiraIssuesUsingJql with the JQL this script hands back, then feed the
raw results back in here. No LLM reasoning ever touches the filtering,
counting, or markdown formatting.

Two-stage pipeline, each stage its own subcommand so the pieces stay
separately callable (acos-main's week-plan/month-retro perspectives import
build_report()/render_markdown() directly instead of parsing markdown):

  plan     Reads jira_workspaces out of acos-aboutme's profile.json and
            emits the exact JQL + field list for each fetch Claude needs to
            run via searchJiraIssuesUsingJql. Deterministic query-building,
            no Jira access itself — this script never calls Jira directly.
  report   Takes the plan plus the raw issues Claude fetched for each query
            id, computes the structured result (build_report), and either
            prints that structured JSON or renders it to markdown
            (render_markdown) depending on --format.

Field mapping (confirmed against signatry1.atlassian.net 2026-08-10):
  Standard fields (support + work groups): summary, status.name,
    priority.name, duedate (ISO date or null), assignee.displayName
    (falls back to "Unassigned" when null).
  Custom fields (product group only — Jira Product Discovery projects like
    TRM; re-verify these field IDs if `product` ever includes a
    differently-configured project):
    customfield_10149 "Project target" — JSON string {"start":...,"end":
      "YYYY-MM-DD"}; the parsed `end` date is this group's due-date
      equivalent (standard duedate is not populated on these issues).
    customfield_10156 "Product Area" — multi-select; rendered as a
      comma-joined list of each entry's `value`.
    customfield_10139 "Roadmap" — single-select ({"value": "Now"/"Next"/
      "Won't do"/"Merged", ...}, not a list like Product Area) — used both
      in the product-detail JQL filter (`"Roadmap" NOT IN (...)`, the list
      from product_fields.roadmap_exclude)
      and, added 2026-08-14, rendered directly as product_detail's "Roadmap"
      column in place of workflow status. The two can genuinely disagree —
      an issue's status can read "In Progress" while its Roadmap value is
      "Won't do" — so don't treat status as a stand-in for this field or
      vice versa.

Known wrinkle: TRM has a workflow *status* literally named "Parking lot",
distinct from the Roadmap *custom field*'s "Parking Lot" value. The JQL
below filters on the Roadmap field specifically (quoted field name) — never
on status name — to avoid conflating the two. Verified live 2026-08-10 that
"Roadmap" NOT IN (...) filters correctly without excluding items whose
*status* happens to also be called "Parking lot".

Unverified, flagged rather than assumed:
  - Whether the product-detail Roadmap exclusion should also exclude
    sub-tasks or other issue types. All TRM data observed so far is the
    "Idea" issue type, so this hasn't mattered in practice; revisit if the
    product group ever includes a project with a mixed issue-type set.
  - Whether IL/HSER/GE/DVR all use standard duedate uniformly the way TT
    does. Spot-checked live 2026-08-10: duedate is populated (if sparsely —
    IL had 3 issues, HSER had 2, against TT's several hundred) across all
    five, so the same query shape works, but a newly added `work` project
    should get the same spot-check before being trusted.

No subcommand here ever calls a Jira MCP tool, creates/edits/transitions an
issue, or writes anything back to acos-aboutme's profile — this script only
ever reads its input files/arguments and prints JSON or markdown to stdout.

Resolved-in-range (added 2026-08-13, for acos-main's month-retro): an
optional pair of extra queries, included only when `plan` is given both
`--since` and `--until` -- omit either and `plan`'s output is byte-identical
to before this existed. `support_resolved` measures team-wide throughput
(deliberately NOT assignee-scoped, same reasoning as `product_detail`) using
Jira's built-in `resolutiondate` field, which is populated on resolution
regardless of the specific status name a project uses -- more robust than
enumerating "Done"/"Resolved"/"Closed" per project. `product_delivered` uses
the Roadmap custom field's "Done" value instead (Jira Product Discovery
issues like TRM's don't reliably populate `resolutiondate` the way a
standard workflow does), then range-filters in Python against the same
Project-target end date `_parse_project_target_end` already parses -- JQL
can't filter inside that field's JSON string directly. Since JQL can't bound
`product_delivered` by that date, it's instead bounded by `updated >= since -
PRODUCT_DELIVERED_LOOKBACK_DAYS` (added 2026-08-15) purely to cap fetch
volume -- without it, this query re-fetches every Roadmap=Done TRM issue
ever, every month, forever. See PRODUCT_DELIVERED_LOOKBACK_DAYS's use-site
for why this bound is safe.
"""
import argparse
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

DEFAULT_WINDOW_DAYS = 14
PRODUCT_DELIVERED_LOOKBACK_DAYS = 180

# Jira Product Discovery custom-field IDs for the `product` group. Custom-field
# IDs are assigned per Jira site, so these are correct for every project on the
# site this skill was built against but meaningless on another one — which is
# why they are configuration, read from the profile's
# jira_workspaces.product_fields, not constants. These remain as the fallback so
# an existing profile that predates that block keeps working unchanged.
DEFAULT_PRODUCT_FIELDS = {
    "project_target": "customfield_10149",   # JSON string {"start":..., "end":"YYYY-MM-DD"}
    "project_start": "customfield_10148",    # same shape as project_target
    "product_area": "customfield_10156",     # multi-select
    "roadmap": "customfield_10139",          # single-select: Now / Next / Won't do / Merged
    "short_description": "customfield_10153",  # plain string
    "teams": "customfield_10143",            # multi-select
    "commitment_level": "customfield_10645",  # single-select: Planned / Flex
    "tshirt_size": "customfield_10646",      # single-select: Small / Medium / Large
    "idea_archived": "customfield_10261",    # option {"value": "Yes"} when archived, else null
    "roadmap_exclude": ["Done", "Parking Lot", "Merged"],
}


def resolve_product_fields(workspaces):
    """Profile-supplied Product Discovery field IDs, falling back per key.

    Merged key-by-key rather than all-or-nothing so a profile that sets only
    one ID still gets working defaults for the rest."""
    configured = (workspaces or {}).get("product_fields") or {}
    resolved = dict(DEFAULT_PRODUCT_FIELDS)
    for key, value in configured.items():
        if value:
            resolved[key] = value
    return resolved

GROUP_ORDER = ["product", "support", "work"]
GROUP_LABELS = {"product": "Product", "support": "Support", "work": "Work/Tasks"}


def _fail(message):
    print(json.dumps({"error": message}), file=sys.stderr)
    sys.exit(1)


# --- acos shared-defaults overlay -------------------------------------------
# Vendored identically into acos-jira-analysis, acos-calendar-analysis and
# acos-email-sort. These skills install as independent siblings and import
# nothing from each other, so this block is duplicated rather than shared;
# lint_skills.py checks the copies stay byte-identical.
ACOS_DEFAULTS_RELPATH = ("..", "references", "defaults.json")


def _acos_overlay(base, override):
    """Recursive dict merge where `override` wins. A non-dict value replaces
    whatever it lands on; only dicts are merged key by key."""
    out = dict(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _acos_overlay(out[key], value)
        else:
            out[key] = value
    return out


def load_acos_profile(aboutme_path):
    """acos-aboutme's org-wide defaults, overlaid by the person's own profile.

    acos-aboutme ships `references/defaults.json` holding every value that is
    identical for everyone -- the Jira site and its Product Discovery field
    IDs, the Functional Area tagging vocabulary, the time-allocation benchmark
    tables. `state/profile.json` holds only what is personal. Reading the
    defaults first and letting the profile override means a profile written
    before a default existed still receives it.

    That is the whole point: when the Functional Area regex vocabulary moved
    from module constants into the profile schema in acos-aboutme 0.4, every
    profile created before that kept working with zero tagging rules and no
    error, because `(cal.get(...) or {})` cannot tell "absent" from "empty".
    Shipping the shared half separately makes a stale profile impossible.

    Returns {} when the profile itself is absent, preserving each caller's
    existing not-enrolled behaviour -- defaults alone must never look like an
    enrolled profile. A missing or unparseable defaults file degrades to the
    profile alone rather than raising, so an older acos-aboutme still works.
    """
    profile_path = Path(aboutme_path)
    if not profile_path.exists():
        return {}
    try:
        profile = json.loads(profile_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    defaults_path = profile_path.parent.joinpath(*ACOS_DEFAULTS_RELPATH)
    defaults = {}
    if defaults_path.exists():
        try:
            defaults = json.loads(defaults_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            defaults = {}
    return _acos_overlay(defaults, profile)


# Where acos-aboutme's profile sits, relative to the consuming skill's own
# folder (the parent of scripts/). Two install layouts exist side by side:
#   flat   -- skills as siblings: a repo checkout's skills/, or a Console sync
#             folder ~/.claude/skills/synced/<id>/<skill>/
#   plugin -- one plugin per skill: ~/.claude/plugins/synced/<id>/<skill>/
#             skills/<skill>/, so acos-aboutme is three levels up, not one.
# The old instructions hardcoded the flat path relative to the working
# directory, which silently found nothing once skills moved to plugins.
ACOS_PROFILE_CANDIDATES = (
    ("..", "acos-aboutme", "state", "profile.json"),
    ("..", "..", "..", "acos-aboutme", "skills", "acos-aboutme", "state", "profile.json"),
)
ACOS_LEGACY_ABOUTME_ARG = "../acos-aboutme/state/profile.json"


def resolve_aboutme_path(arg=None, skill_dir=None):
    """The acos-aboutme profile path to read.

    An explicit path is honoured as given, so a missing one still produces the
    caller's own not-found message naming it. No path, or the legacy relative
    default that every SKILL.md used to pass, means "find it": the legacy path
    is kept if it exists from the working directory, otherwise each layout in
    ACOS_PROFILE_CANDIDATES is tried from the skill folder. When nothing
    exists, the flat candidate is returned so not-enrolled handling is
    unchanged."""
    if arg and arg != ACOS_LEGACY_ABOUTME_ARG:
        return arg
    if arg and Path(arg).exists():
        return arg
    base = Path(skill_dir) if skill_dir else Path(__file__).resolve().parent.parent
    candidates = [base.joinpath(*parts) for parts in ACOS_PROFILE_CANDIDATES]
    for cand in candidates:
        if cand.exists():
            return str(cand.resolve())
    return str(candidates[0])
# --- end acos shared-defaults overlay ---------------------------------------


def load_jira_workspaces(aboutme_path):
    """Read jira_workspaces out of acos-aboutme's profile.json. Raises a
    clear, catchable error rather than a stack trace if the profile doesn't
    exist or hasn't been enrolled with this section yet — this skill has no
    meaningful default project keys to fall back on."""
    path = Path(aboutme_path)
    if not path.exists():
        _fail(
            f"acos-aboutme profile not found at {aboutme_path}. This skill has no "
            "project keys to report on until jira_workspaces is set up there — "
            "ask the person to enroll in acos-aboutme first, or add a "
            "jira_workspaces section to an existing profile."
        )
    try:
        json.loads(path.read_text())
    except json.JSONDecodeError as e:
        _fail(f"acos-aboutme profile at {aboutme_path} is not valid JSON: {e}")

    # Org-wide defaults (the Jira site and its field IDs) underneath, this
    # person's profile on top. cloud_id and product_fields normally come from
    # defaults; a profile only needs them to override.
    profile = load_acos_profile(aboutme_path)
    workspaces = profile.get("jira_workspaces")
    if not workspaces or not any(workspaces.get(g) for g in GROUP_ORDER):
        _fail(
            f"acos-aboutme profile at {aboutme_path} has no jira_workspaces groups "
            "configured (product/support/work). Nothing to report on until at "
            "least one group has a project key."
        )
    return workspaces


def _quote_jql_list(keys):
    return ", ".join(keys)


def build_plan(aboutme_path, cloud_id, since=None, until=None):
    """Deterministic query builder: given jira_workspaces config, return the
    exact JQL + fields Claude must fetch via searchJiraIssuesUsingJql. Builds
    no more than one query per group, except product, which needs a second,
    differently-scoped query for its team-wide detail list (see mission:
    output 2 is deliberately not assignee-scoped, unlike every other output).

    `since`/`until` (both required together, both optional) add two more
    queries -- `support_resolved` and `product_delivered` -- for month-retro's
    ticket-performance/delivered-products sections. Omit both and this
    function's output is identical to before they existed.

    `cloud_id` has no built-in default -- if the caller didn't pass an
    explicit `--cloud-id` override, it must come from jira_workspaces.cloud_id
    in the aboutme profile; this skill has no meaningful Jira site to guess,
    the same reasoning load_jira_workspaces already applies to project keys."""
    workspaces = load_jira_workspaces(aboutme_path)
    if not cloud_id:
        cloud_id = workspaces.get("cloud_id")
    if not cloud_id:
        _fail(
            f"acos-aboutme profile at {aboutme_path} has no jira_workspaces.cloud_id "
            "set. This skill has no default Jira site to fall back on -- add "
            "cloud_id to that profile's jira_workspaces block, or pass --cloud-id "
            "explicitly for a one-off run."
        )
    window_days = workspaces.get("upcoming_window_days", DEFAULT_WINDOW_DAYS)
    groups = {g: workspaces.get(g) or [] for g in GROUP_ORDER}
    pf = resolve_product_fields(workspaces)
    # Project keys go into JQL bare (_quote_jql_list just joins them); Roadmap
    # values are strings and must be double-quoted, e.g. "Done", "Parking Lot".
    roadmap_exclude = ", ".join(f'"{v}"' for v in pf["roadmap_exclude"])
    # Archiving a Product Discovery idea leaves its Roadmap value and status
    # alone, so JQL can't tell it apart; build_report drops it on this field.
    archived = [pf["idea_archived"]] if isinstance(pf.get("idea_archived"), str) else []
    date_range = bool(since and until)

    queries = []

    if groups["product"]:
        keys = _quote_jql_list(groups["product"])
        queries.append({
            "id": "product",
            "group": "product",
            "scope": "assignee",
            "jql": f"assignee = currentUser() AND project in ({keys}) AND statusCategory != Done ORDER BY key ASC",
            "fields": [pf["project_target"]] + archived,
            "used_for": ["summary"],
            "description": "Product group, current user's own assignments — feeds the Summary row's overdue/upcoming counts only.",
        })
        queries.append({
            "id": "product_detail",
            "group": "product",
            "scope": "team",
            "jql": (
                f'project in ({keys}) AND statusCategory != Done '
                f'AND "Roadmap" NOT IN ({roadmap_exclude}) ORDER BY key ASC'
            ),
            "fields": ["summary", pf["project_target"], pf["product_area"], pf["roadmap"], "assignee"] + archived,
            "used_for": ["product_detail"],
            "description": "Product group, whole team (deliberately NOT assignee-scoped) — feeds the Product detail list.",
        })
        if date_range:
            lookback = (date.fromisoformat(since) - timedelta(days=PRODUCT_DELIVERED_LOOKBACK_DAYS)).isoformat()
            queries.append({
                "id": "product_delivered",
                "group": "product",
                "scope": "team",
                "jql": (
                    f'project in ({keys}) AND "Roadmap" = "Done" '
                    f'AND updated >= "{lookback}" ORDER BY key ASC'
                ),
                "fields": ["summary", pf["project_target"], pf["product_area"], "assignee", "status"] + archived,
                "used_for": ["delivered_in_range"],
                "description": (
                    "Product group, Roadmap marked Done — feeds month-retro's delivered-products "
                    "summary. Range-filtered in build_report() against each issue's Project-target "
                    "end date, not in JQL (that date lives inside a custom-field JSON string). The "
                    f"`updated >=` bound (since minus {PRODUCT_DELIVERED_LOOKBACK_DAYS} days) is a "
                    "fetch-volume guard, not a correctness filter -- without it this query re-fetches "
                    "every TRM issue ever marked Done, every month, forever (248 issues for a single "
                    "month-retro run in Aug 2026, and growing). It's safe because an issue can't be "
                    "marked Roadmap=Done without its `updated` timestamp moving to that moment, so any "
                    "issue delivered at or after `since` is always updated at or after `since` -- the "
                    f"{PRODUCT_DELIVERED_LOOKBACK_DAYS}-day lookback is slack for the (expected-rare) "
                    "case where an issue's target-end date lags the date it was actually marked Done."
                ),
            })

    if groups["support"]:
        keys = _quote_jql_list(groups["support"])
        queries.append({
            "id": "support",
            "group": "support",
            "scope": "assignee",
            "jql": f"assignee = currentUser() AND project in ({keys}) AND statusCategory != Done ORDER BY key ASC",
            "fields": ["summary", "status", "priority", "duedate"],
            "used_for": ["summary", "support_detail"],
            "description": "Support group, current user's own assignments — feeds both the Summary row and the Support detail list.",
        })
        if date_range:
            queries.append({
                "id": "support_resolved",
                "group": "support",
                "scope": "team",
                "jql": f'project in ({keys}) AND resolutiondate >= "{since}" AND resolutiondate <= "{until}" ORDER BY resolutiondate ASC',
                "fields": ["summary", "status", "priority", "resolutiondate", "created"],
                "used_for": ["resolved_in_range"],
                "description": (
                    "Support group, resolved within [since, until] — feeds month-retro's "
                    "support-ticket-performance summary. Deliberately NOT assignee-scoped — "
                    "team throughput, not just Trevor's own resolved count."
                ),
            })

    if groups["work"]:
        keys = _quote_jql_list(groups["work"])
        queries.append({
            "id": "work",
            "group": "work",
            "scope": "assignee",
            "jql": f"assignee = currentUser() AND project in ({keys}) AND statusCategory != Done ORDER BY key ASC",
            "fields": ["summary", "status", "priority", "duedate"],
            "used_for": ["summary", "work_detail"],
            "description": "Work group (all configured project keys), current user's own assignments — feeds both the Summary row and the Work/Tasks detail list.",
        })

    return {
        "cloud_id": cloud_id,
        "window_days": window_days,
        "since": since,
        "until": until,
        "groups": groups,
        # Carried through the plan so build_report reads the same field IDs the
        # queries asked for, without needing the profile a second time.
        "product_fields": pf,
        "queries": queries,
    }


def _parse_project_target_end(raw):
    """Extract the 'end' date from Project target JSON:
    '{"start":"...","end":"YYYY-MM-DD"}'. Returns None for absent, null, or
    malformed values rather than raising — a malformed custom field is data
    to skip, not a reason to crash the whole report."""
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    return parsed.get("end")


def _parse_resolution_date(raw):
    """`resolutiondate` comes back as a full timestamp
    ("2026-08-10T14:23:45.123-0500"), not a bare date — take just the
    YYYY-MM-DD prefix for date-range comparison. Returns None for absent or
    unexpectedly short values rather than raising."""
    if not raw or len(raw) < 10:
        return None
    return raw[:10]


def _bucket(due_date_str, today, window_end):
    """Returns 'overdue', 'upcoming', or None (not in window / no date)."""
    if not due_date_str:
        return None
    try:
        due = datetime.strptime(due_date_str, "%Y-%m-%d").date()
    except ValueError:
        return None
    if due < today:
        return "overdue"
    if due <= window_end:
        return "upcoming"
    return None


def _is_archived(fields, pf):
    """Jira Product Discovery's archived flag is an option ({"value": "Yes"})
    when set and null otherwise. A plan without the field ID never filters."""
    value = fields.get(pf.get("idea_archived") or "")
    if isinstance(value, dict):
        value = value.get("value")
    return bool(value)


def _display_name(assignee_field):
    if not assignee_field:
        return "Unassigned"
    return assignee_field.get("displayName") or "Unassigned"


def _product_area_str(product_area_field):
    if not product_area_field:
        return ""
    return ", ".join(entry.get("value", "") for entry in product_area_field if entry.get("value"))


def _roadmap_str(roadmap_field):
    """Roadmap (customfield_10139) is a single-select field -- {"value": "Now"/"Next"/"Won't do", ...},
    not a list like Product Area. Added 2026-08-14: this is the field Trevor actually wants
    surfaced for product_detail (Now/Next/Won't do), which can disagree meaningfully with the
    workflow status name -- e.g. an issue can read status "In Progress" while its Roadmap value
    is "Won't do"; don't conflate the two or assume one implies the other."""
    if not roadmap_field:
        return ""
    return roadmap_field.get("value", "") or ""


def _group_label(group, keys):
    return f"{GROUP_LABELS[group]} ({', '.join(keys)})"


def _issue_url(issue, site):
    """The issue's own webUrl when the connector sends one (v1), else the
    browse link built from the plan's site and the key (v2 sends none)."""
    return issue.get("webUrl") or (site + issue["key"] if site else "")


def build_report(plan, raw, today=None):
    """Structured, JSON-serializable result — the intermediate step acos-main
    consumes directly without parsing markdown.
    `raw` maps each plan query id to the list of issue nodes Claude fetched
    for it (each node the same shape searchJiraIssuesUsingJql returns:
    key, webUrl, fields)."""
    today = today or date.today()
    window_days = plan["window_days"]
    window_end = today + timedelta(days=window_days)
    groups = plan["groups"]
    # Falls back for a plan built before product_fields existed, e.g. one
    # round-tripped through an older acos-main run.
    pf = plan.get("product_fields") or DEFAULT_PRODUCT_FIELDS
    since, until = plan.get("since"), plan.get("until")
    date_range = bool(since and until)
    # The v2 Atlassian connector sends no webUrl, so links are built from the site.
    site = f"https://{plan['cloud_id']}/browse/" if plan.get("cloud_id") else ""

    summary = []
    product_detail = []
    support_detail = []
    work_detail = []
    delivered_in_range = []
    resolved_in_range = {}

    if groups.get("product"):
        overdue = upcoming = 0
        for issue in raw.get("product", []):
            if _is_archived(issue.get("fields", {}), pf):
                continue
            due = _parse_project_target_end(issue.get("fields", {}).get(pf["project_target"]))
            bucket = _bucket(due, today, window_end)
            if bucket == "overdue":
                overdue += 1
            elif bucket == "upcoming":
                upcoming += 1
        summary.append({"group": "product", "label": _group_label("product", groups["product"]), "overdue": overdue, "upcoming": upcoming})

        for issue in raw.get("product_detail", []):
            fields = issue.get("fields", {})
            if _is_archived(fields, pf):
                continue
            due = _parse_project_target_end(fields.get(pf["project_target"]))
            bucket = _bucket(due, today, window_end)
            if bucket is None:
                continue
            product_detail.append({
                "key": issue["key"],
                "url": _issue_url(issue, site),
                "summary": fields.get("summary", ""),
                "product_area": _product_area_str(fields.get(pf["product_area"])),
                "assignee": _display_name(fields.get("assignee")),
                "target_end": due,
                "roadmap": _roadmap_str(fields.get(pf["roadmap"])),
                "bucket": bucket,
            })
        product_detail.sort(key=lambda r: r["target_end"])

        if date_range:
            for issue in raw.get("product_delivered", []):
                fields = issue.get("fields", {})
                if _is_archived(fields, pf):
                    continue
                target_end = _parse_project_target_end(fields.get(pf["project_target"]))
                if not target_end or not (since <= target_end <= until):
                    continue
                delivered_in_range.append({
                    "key": issue["key"],
                    "url": _issue_url(issue, site),
                    "summary": fields.get("summary", ""),
                    "product_area": _product_area_str(fields.get(pf["product_area"])),
                    "assignee": _display_name(fields.get("assignee")),
                    "target_end": target_end,
                })
            delivered_in_range.sort(key=lambda r: r["target_end"])

    if groups.get("support"):
        overdue = upcoming = 0
        for issue in raw.get("support", []):
            fields = issue.get("fields", {})
            due = fields.get("duedate")
            bucket = _bucket(due, today, window_end)
            if bucket == "overdue":
                overdue += 1
            elif bucket == "upcoming":
                upcoming += 1
            if bucket is not None:
                support_detail.append({
                    "key": issue["key"],
                    "url": _issue_url(issue, site),
                    "summary": fields.get("summary", ""),
                    "status": (fields.get("status") or {}).get("name", ""),
                    "priority": (fields.get("priority") or {}).get("name", ""),
                    "due": due,
                    "bucket": bucket,
                })
        summary.append({"group": "support", "label": _group_label("support", groups["support"]), "overdue": overdue, "upcoming": upcoming})
        support_detail.sort(key=lambda r: r["due"])

        if date_range:
            resolved_rows = []
            for issue in raw.get("support_resolved", []):
                fields = issue.get("fields", {})
                resolved = _parse_resolution_date(fields.get("resolutiondate"))
                if not resolved:
                    continue
                resolved_rows.append({
                    "key": issue["key"],
                    "url": _issue_url(issue, site),
                    "summary": fields.get("summary", ""),
                    "status": (fields.get("status") or {}).get("name", ""),
                    "priority": (fields.get("priority") or {}).get("name", ""),
                    "resolved": resolved,
                })
            resolved_rows.sort(key=lambda r: r["resolved"])
            resolved_in_range["support"] = {
                "since": since, "until": until,
                "count": len(resolved_rows),
                "detail": resolved_rows,
            }

    if groups.get("work"):
        overdue = upcoming = 0
        for issue in raw.get("work", []):
            fields = issue.get("fields", {})
            due = fields.get("duedate")
            bucket = _bucket(due, today, window_end)
            if bucket == "overdue":
                overdue += 1
            elif bucket == "upcoming":
                upcoming += 1
            if bucket is not None:
                work_detail.append({
                    "key": issue["key"],
                    "url": _issue_url(issue, site),
                    "summary": fields.get("summary", ""),
                    "status": (fields.get("status") or {}).get("name", ""),
                    "priority": (fields.get("priority") or {}).get("name", ""),
                    "due": due,
                    "bucket": bucket,
                })
        summary.append({"group": "work", "label": _group_label("work", groups["work"]), "overdue": overdue, "upcoming": upcoming})
        work_detail.sort(key=lambda r: r["due"])

    report = {
        "generated_date": today.isoformat(),
        "window_days": window_days,
        "summary": summary,
        "product_detail": product_detail,
        "support_detail": support_detail,
        "work_detail": work_detail,
    }
    if date_range:
        report["delivered_in_range"] = {"since": since, "until": until, "items": delivered_in_range}
        report["resolved_in_range"] = resolved_in_range
    return report


def _md_table(headers, rows):
    if not rows:
        return "_None._\n"
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines) + "\n"


def _escape(text):
    return (text or "").replace("|", "\\|").replace("\n", " ")


def _render_detail_section(title, rows, headers, row_fn):
    overdue_rows = [r for r in rows if r["bucket"] == "overdue"]
    upcoming_rows = [r for r in rows if r["bucket"] == "upcoming"]
    out = [f"## {title}\n"]
    out.append("**Overdue**\n")
    out.append(_md_table(headers, [row_fn(r) for r in overdue_rows]))
    out.append("\n**Upcoming**\n")
    out.append(_md_table(headers, [row_fn(r) for r in upcoming_rows]))
    return "\n".join(out)


def render_markdown(report):
    parts = [f"# Jira Report — {report['generated_date']}\n"]

    parts.append(f"## Summary — my assigned items (overdue / upcoming within {report['window_days']} days)\n")
    summary_rows = [
        [_escape(r["label"]), str(r["overdue"]), str(r["upcoming"])]
        for r in report["summary"]
    ]
    parts.append(_md_table(["Workspace", "Overdue", "Upcoming"], summary_rows))

    if report["product_detail"] or any(r["group"] == "product" for r in report["summary"]):
        parts.append("")
        parts.append(_render_detail_section(
            "Product Roadmap — whole team",
            report["product_detail"],
            ["Key", "Summary", "Product Area", "Assignee", "Target End", "Roadmap"],
            lambda r: [
                f"[{r['key']}]({r['url']})", _escape(r["summary"]), _escape(r["product_area"]),
                _escape(r["assignee"]), r["target_end"], _escape(r["roadmap"]),
            ],
        ))

    if report["support_detail"] or any(r["group"] == "support" for r in report["summary"]):
        parts.append("")
        parts.append(_render_detail_section(
            "Support — my assignments",
            report["support_detail"],
            ["Key", "Summary", "Status", "Priority", "Due"],
            lambda r: [
                f"[{r['key']}]({r['url']})", _escape(r["summary"]), _escape(r["status"]),
                _escape(r["priority"]), r["due"],
            ],
        ))

    if report["work_detail"] or any(r["group"] == "work" for r in report["summary"]):
        parts.append("")
        parts.append(_render_detail_section(
            "Work/Tasks — my assignments",
            report["work_detail"],
            ["Key", "Summary", "Status", "Priority", "Due"],
            lambda r: [
                f"[{r['key']}]({r['url']})", _escape(r["summary"]), _escape(r["status"]),
                _escape(r["priority"]), r["due"],
            ],
        ))

    if "delivered_in_range" in report:
        dr = report["delivered_in_range"]
        parts.append(f"\n## Delivered products — {dr['since']} to {dr['until']}\n")
        parts.append(_md_table(
            ["Key", "Summary", "Product Area", "Assignee", "Target End"],
            [[f"[{i['key']}]({i['url']})", _escape(i["summary"]), _escape(i["product_area"]),
              _escape(i["assignee"]), i["target_end"]] for i in dr["items"]],
        ))

    if "resolved_in_range" in report and report["resolved_in_range"].get("support"):
        sr = report["resolved_in_range"]["support"]
        parts.append(f"\n## Support ticket performance — {sr['since']} to {sr['until']}\n")
        parts.append(f"\n**Resolved**: {sr['count']}\n\n")
        parts.append(_md_table(
            ["Key", "Summary", "Status", "Priority", "Resolved"],
            [[f"[{i['key']}]({i['url']})", _escape(i["summary"]), _escape(i["status"]),
              _escape(i["priority"]), i["resolved"]] for i in sr["detail"]],
        ))

    return "\n".join(parts) + "\n"


# Every query runs with the connector's "full" view. The v2 compact default
# leaves out issuelinks, comments, and statusCategory.key, which the QA and
# focus reports need; explicit `fields` still bound what comes back.
QUERY_VIEW = "full"


def _with_view(plan):
    for q in plan.get("queries") or []:
        if isinstance(q, dict):
            q.setdefault("view", QUERY_VIEW)
    return plan


def cmd_plan(args):
    if bool(args.since) != bool(args.until):
        _fail("--since and --until must be given together, or not at all.")
    plan = build_plan(args.aboutme, args.cloud_id, since=args.since, until=args.until)
    print(json.dumps(_with_view(plan), indent=2))


def cmd_report(args):
    plan = json.loads(Path(args.plan).read_text())
    raw = json.loads(Path(args.raw).read_text())
    today = datetime.strptime(args.today, "%Y-%m-%d").date() if args.today else None
    report = build_report(plan, raw, today=today)
    if args.format == "json":
        print(json.dumps(report, indent=2))
    else:
        print(render_markdown(report))


def _read_text(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError as e:
        _fail(f"Could not read {path}: {e.strerror}.")


# --- collect: connector pages -> one raw file ---------------------------------
# A searchJiraIssuesUsingJql page for these reports runs 100-450k characters,
# past the tool-result limit, so the host saves it to a file instead of
# returning it. `collect` turns those saved files (or inline pages written to
# disk) into the {"<query id>": [...issues]} raw file every report reads, so
# no run has to stitch pages together by hand.

class CollectError(Exception):
    pass


def _page_payload(text, source):
    """Parse one saved page. Some hosts save the tool result as a list of
    content blocks ([{"type": "text", "text": "<json>"}]); unwrap that."""
    try:
        data = json.loads(text)
    except ValueError:
        raise CollectError(f"{source} is not JSON. Pass the saved tool-result file or a page written verbatim.")
    if isinstance(data, list) and data and all(isinstance(b, dict) and "text" in b for b in data):
        try:
            data = json.loads("".join(b["text"] for b in data))
        except ValueError:
            raise CollectError(f"{source} holds text blocks that are not JSON.")
    # The v2 Atlassian connector wraps every page in {"data": {...}}.
    if isinstance(data, dict) and "issues" not in data and isinstance(data.get("data"), dict):
        data = data["data"]
    if not isinstance(data, dict) or "issues" not in data:
        raise CollectError(f"{source} has no `issues`; is it a searchJiraIssuesUsingJql result?")
    return data


def _page_issues(data):
    """Return (issues, has_more) for either page shape the connector returns:
    {"issues": {"nodes": [...], "pageInfo": {"hasNextPage": ...}}} or
    {"issues": [...], "isLast": ..., "nextPageToken": ...}."""
    issues = data["issues"]
    if isinstance(issues, dict):
        info = issues.get("pageInfo") or {}
        return issues.get("nodes") or [], bool(info.get("hasNextPage"))
    has_more = data.get("isLast") is False or (data.get("isLast") is None and bool(data.get("nextPageToken")))
    return issues or [], has_more


# statusCategory names the v2 connector's compact view sends without a key.
STATUS_CATEGORY_KEYS = {"To Do": "new", "In Progress": "indeterminate", "Done": "done"}


def normalize_issue(issue):
    """Return an issue node in the v1 field layout every report reads.

    The v2 Atlassian connector nests custom fields by display label,
    fields.customFields["Roadmap"] = {"id": "customfield_10139", "value": ...},
    where v1 put the value at fields.customfield_10139. Each one is moved back
    to its id; an id already present at the top level wins. A statusCategory
    with a name but no key (v2 compact view) gets the key from that name.
    Nothing else about the issue changes, and a v1 node passes through as is."""
    fields = issue.get("fields")
    if not isinstance(fields, dict):
        return issue
    custom = fields.pop("customFields", None)
    if isinstance(custom, dict):
        for entry in custom.values():
            if isinstance(entry, dict) and entry.get("id"):
                fields.setdefault(entry["id"], entry.get("value"))
    category = (fields.get("status") or {}).get("statusCategory") if isinstance(fields.get("status"), dict) else None
    if isinstance(category, dict) and "key" not in category and category.get("name") in STATUS_CATEGORY_KEYS:
        category["key"] = STATUS_CATEGORY_KEYS[category["name"]]
    return issue


def collect_pages(pages, plan=None, base=None):
    """`pages` is an ordered list of (query_id, text, source). Returns the raw
    dict: `base` (if any) plus each query id's pages concatenated in order.
    With `plan`, every plan query must be covered and no other id is allowed."""
    fresh, last_has_more = {}, {}
    for qid, text, source in pages:
        issues, has_more = _page_issues(_page_payload(text, source))
        fresh.setdefault(qid, []).extend(normalize_issue(i) for i in issues)
        last_has_more[qid] = has_more
    for qid, more in last_has_more.items():
        if more:
            raise CollectError(f"The last page given for {qid} says more pages follow. "
                               "Fetch the next page with its nextPageToken and pass it after this one.")
    raw = {**(base or {}), **fresh}
    if plan is not None:
        expected = [q["id"] for q in plan.get("queries", [])]
        unknown = sorted(set(fresh) - set(expected))
        if unknown:
            raise CollectError(f"Pages given for {', '.join(unknown)}, which the plan does not list.")
        missing = [q for q in expected if q not in raw]
        if missing:
            raise CollectError(f"No pages given for {', '.join(missing)}. Pass one --page per fetched page.")
    return raw


def cmd_collect(args):
    pages = []
    for spec in args.page:
        qid, sep, path = spec.partition("=")
        if not sep or not qid or not path:
            _fail(f"--page {spec!r} must be <query id>=<path>.")
        pages.append((qid, _read_text(path), path))
    plan = json.loads(_read_text(args.plan)) if args.plan else None
    base = None
    if args.merge and Path(args.out).exists():
        base = json.loads(_read_text(args.out))
    try:
        raw = collect_pages(pages, plan, base)
    except CollectError as e:
        _fail(str(e))
    try:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    except OSError as e:
        _fail(f"Could not write {args.out}: {e.strerror}.")
    print(json.dumps({"out": args.out, "issues": {k: len(v) for k, v in raw.items() if isinstance(v, list)}}))


def cmd_qa_plan(args):
    # Imported here so the existing plan/report path never depends on it.
    import product_qa
    workspaces = load_jira_workspaces(args.aboutme)
    cloud_id = args.cloud_id or workspaces.get("cloud_id")
    if not cloud_id:
        _fail(f"acos-aboutme profile at {args.aboutme} has no jira_workspaces.cloud_id set; pass --cloud-id for a one-off run.")
    today = datetime.strptime(args.today, "%Y-%m-%d").date() if args.today else date.today()
    agenda = _read_text(args.agenda) if args.agenda else None
    try:
        plan = product_qa.build_qa_plan(workspaces, resolve_product_fields(workspaces),
                                        load_acos_profile(args.aboutme), cloud_id, today, agenda)
    except product_qa.QAError as e:
        _fail(str(e))
    print(json.dumps(_with_view(plan), indent=2, ensure_ascii=False))


def cmd_qa_report(args):
    import product_qa
    plan = json.loads(_read_text(args.plan))
    raw = json.loads(_read_text(args.raw))
    agenda = _read_text(args.agenda) if args.agenda else None
    today = datetime.strptime(args.today, "%Y-%m-%d").date() if args.today else date.today()
    try:
        payload = product_qa.build_qa_report(plan, raw, agenda, today)
        if args.format == "json":
            text = json.dumps(payload, indent=2, ensure_ascii=False)
        elif args.format == "md":
            text = product_qa.render_markdown(payload)
        else:
            text = product_qa.render_html(payload, plan, fonts_dir=args.fonts_dir)
    except product_qa.QAError as e:
        _fail(str(e))
    _write_output(args, text, f"product-qa-{today.isoformat()}.html", payload["counts"])


def _write_output(args, text, default_name, counts, warnings=()):
    """html defaults to /mnt/user-data/outputs/<default_name>; md/json print
    to stdout unless --out is given."""
    for w in warnings:
        print(json.dumps({"warning": w}), file=sys.stderr)
    out = args.out or (f"/mnt/user-data/outputs/{default_name}" if args.format == "html" else None)
    if not out:
        print(text)
        return
    try:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(text, encoding="utf-8")
    except OSError as e:
        _fail(f"Could not write {out}: {e.strerror}. Pass --out with a writable path.")
    print(json.dumps({"out": out, "format": args.format, **counts}))


def cmd_archive_qa_plan(args):
    import archive_qa
    import qa_common
    workspaces = load_jira_workspaces(args.aboutme)
    cloud_id = args.cloud_id or workspaces.get("cloud_id")
    if not cloud_id:
        _fail(f"acos-aboutme profile at {args.aboutme} has no jira_workspaces.cloud_id set; pass --cloud-id for a one-off run.")
    try:
        plan = archive_qa.build_archive_plan(workspaces, resolve_product_fields(workspaces), cloud_id)
    except qa_common.QAError as e:
        _fail(str(e))
    print(json.dumps(_with_view(plan), indent=2, ensure_ascii=False))


def cmd_archive_qa_report(args):
    import archive_qa
    import qa_common
    plan = json.loads(_read_text(args.plan))
    raw = json.loads(_read_text(args.raw))
    today = datetime.strptime(args.today, "%Y-%m-%d").date() if args.today else date.today()
    try:
        payload = archive_qa.build_archive_report(plan, raw, today)
        if args.format == "json":
            text = json.dumps(payload, indent=2, ensure_ascii=False)
        elif args.format == "md":
            text = archive_qa.render_markdown(payload)
        else:
            text = archive_qa.render_html(payload, plan, fonts_dir=args.fonts_dir)
    except qa_common.QAError as e:
        _fail(str(e))
    _write_output(args, text, f"archive-qa-{today.isoformat()}.html", payload["counts"])


def cmd_support_qa_plan(args):
    import qa_common
    import support_qa
    workspaces = load_jira_workspaces(args.aboutme)
    cloud_id = args.cloud_id or workspaces.get("cloud_id")
    if not cloud_id:
        _fail(f"acos-aboutme profile at {args.aboutme} has no jira_workspaces.cloud_id set; pass --cloud-id for a one-off run.")
    today = datetime.strptime(args.today, "%Y-%m-%d").date() if args.today else date.today()
    try:
        plan = support_qa.build_support_plan(workspaces, qa_common.resolve_fields(workspaces.get("support_fields")),
                                             load_acos_profile(args.aboutme), cloud_id, today)
    except qa_common.QAError as e:
        _fail(str(e))
    print(json.dumps(_with_view(plan), indent=2, ensure_ascii=False))


def cmd_support_qa_report(args):
    import qa_common
    import support_qa
    plan = json.loads(_read_text(args.plan))
    raw = json.loads(_read_text(args.raw))
    today = datetime.strptime(args.today, "%Y-%m-%d").date() if args.today else date.today()
    try:
        payload = support_qa.build_support_report(plan, raw, today)
        if args.format == "json":
            text = json.dumps(payload, indent=2, ensure_ascii=False)
        elif args.format == "md":
            text = support_qa.render_markdown(payload)
        else:
            text = support_qa.render_html(payload, plan, fonts_dir=args.fonts_dir)
    except qa_common.QAError as e:
        _fail(str(e))
    _write_output(args, text, f"support-qa-{today.isoformat()}.html", payload["counts"], payload["warnings"])


DIRECTORY_CACHE_PATH = Path(__file__).resolve().parent.parent / "state" / "directory_cache.json"


def _load_cache(path):
    p = Path(path)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def cmd_work_qa_plan(args):
    import qa_common
    import work_qa
    workspaces = load_jira_workspaces(args.aboutme)
    cloud_id = args.cloud_id or workspaces.get("cloud_id")
    if not cloud_id:
        _fail(f"acos-aboutme profile at {args.aboutme} has no jira_workspaces.cloud_id set; pass --cloud-id for a one-off run.")
    today = datetime.strptime(args.today, "%Y-%m-%d").date() if args.today else date.today()
    try:
        plan = work_qa.build_work_plan(workspaces, qa_common.resolve_fields(workspaces.get("work_fields")),
                                       load_acos_profile(args.aboutme), cloud_id, today)
    except qa_common.QAError as e:
        _fail(str(e))
    print(json.dumps(_with_view(plan), indent=2, ensure_ascii=False))


def cmd_work_qa_lookups(args):
    import work_qa
    plan = json.loads(_read_text(args.plan))
    raw = json.loads(_read_text(args.raw))
    today = datetime.strptime(args.today, "%Y-%m-%d").date() if args.today else date.today()
    print(json.dumps({"lookups": work_qa.directory_lookups(plan, raw, _load_cache(args.cache), today)}, indent=2, ensure_ascii=False))


def cmd_work_qa_report(args):
    import qa_common
    import work_qa
    plan = json.loads(_read_text(args.plan))
    raw = json.loads(_read_text(args.raw))
    today = datetime.strptime(args.today, "%Y-%m-%d").date() if args.today else date.today()
    cache = _load_cache(args.cache)
    try:
        payload = work_qa.build_work_report(plan, raw, today, cache)
        if args.format == "json":
            text = json.dumps(payload, indent=2, ensure_ascii=False)
        elif args.format == "md":
            text = work_qa.render_markdown(payload)
        else:
            text = work_qa.render_html(payload, plan, fonts_dir=args.fonts_dir)
    except qa_common.QAError as e:
        _fail(str(e))
    if payload["directoryState"] == "ok" and not args.no_cache_write:
        try:
            Path(args.cache).parent.mkdir(parents=True, exist_ok=True)
            fresh = work_qa.normalize_directory(raw.get("directory"))
            Path(args.cache).write_text(json.dumps(work_qa.updated_cache(cache, fresh, today), indent=2, ensure_ascii=False))
        except OSError as e:
            print(json.dumps({"warning": f"Could not write directory cache {args.cache}: {e.strerror}"}), file=sys.stderr)
    _write_output(args, text, f"work-qa-{today.isoformat()}.html", payload["counts"], payload["warnings"])


def cmd_focus_plan(args):
    import focus
    import qa_common
    workspaces = load_jira_workspaces(args.aboutme)
    cloud_id = args.cloud_id or workspaces.get("cloud_id")
    if not cloud_id:
        _fail(f"acos-aboutme profile at {args.aboutme} has no jira_workspaces.cloud_id set; pass --cloud-id for a one-off run.")
    today = datetime.strptime(args.today, "%Y-%m-%d").date() if args.today else date.today()
    try:
        plan = focus.build_focus_plan(workspaces, resolve_product_fields(workspaces),
                                      qa_common.resolve_fields(workspaces.get("support_fields")),
                                      qa_common.resolve_fields(workspaces.get("work_fields")),
                                      load_acos_profile(args.aboutme), cloud_id, today)
    except qa_common.QAError as e:
        _fail(str(e))
    print(json.dumps(_with_view(plan), indent=2, ensure_ascii=False))


def cmd_focus_comments(args):
    import focus
    import qa_common
    plan = json.loads(_read_text(args.plan))
    raw = json.loads(_read_text(args.raw))
    today = datetime.strptime(args.today, "%Y-%m-%d").date() if args.today else date.today()
    try:
        q = focus.focus_comments_query(plan, raw, today)
    except qa_common.QAError as e:
        _fail(str(e))
    if q:
        q.setdefault("view", QUERY_VIEW)
    print(json.dumps({"query": q}, indent=2, ensure_ascii=False))


def cmd_focus_report(args):
    import focus
    import qa_common
    plan = json.loads(_read_text(args.plan))
    raw = json.loads(_read_text(args.raw))
    today = datetime.strptime(args.today, "%Y-%m-%d").date() if args.today else date.today()
    try:
        payload = focus.build_focus_report(plan, raw, today)
        if args.format == "json":
            text = json.dumps(payload, indent=2, ensure_ascii=False)
        elif args.format == "md":
            text = focus.render_markdown(payload)
        else:
            text = focus.render_html(payload, plan, fonts_dir=args.fonts_dir)
    except qa_common.QAError as e:
        _fail(str(e))
    _write_output(args, text, f"focus-{today.isoformat()}.html", payload["counts"])


def main():
    parser = argparse.ArgumentParser(description="Deterministic engine for acos-jira-analysis.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_plan = sub.add_parser("plan", help="Emit the JQL + fields Claude must fetch via searchJiraIssuesUsingJql.")
    p_plan.add_argument("--aboutme", default=None, help="Path to acos-aboutme's state/profile.json (default: found next to this skill, flat or plugin layout)")
    p_plan.add_argument("--cloud-id", default=None, help="Override the Jira Cloud site hostname; omit to read jira_workspaces.cloud_id from the aboutme profile")
    p_plan.add_argument("--since", default=None, help="Start date YYYY-MM-DD for the optional resolved/delivered-in-range queries (month-retro). Omit both --since and --until to get output identical to before this flag existed.")
    p_plan.add_argument("--until", default=None, help="End date YYYY-MM-DD, paired with --since.")
    p_plan.set_defaults(func=cmd_plan)

    p_report = sub.add_parser("report", help="Compute the structured report from fetched issues and render it.")
    p_report.add_argument("--plan", required=True, help="Path to the JSON emitted by the plan subcommand")
    p_report.add_argument("--raw", required=True, help="Path to JSON mapping each plan query id to its fetched issue nodes")
    p_report.add_argument("--today", help="Override today's date, YYYY-MM-DD (for testing only)")
    p_report.add_argument("--format", choices=["markdown", "json"], default="markdown")
    p_report.set_defaults(func=cmd_report)

    p_col = sub.add_parser("collect", help="Join fetched searchJiraIssuesUsingJql pages (saved tool-result files or pages written to disk) into one raw file.")
    p_col.add_argument("--page", action="append", required=True, help="<query id>=<path>, once per page, in fetch order")
    p_col.add_argument("--plan", help="Plan JSON; every plan query must then have pages, and no other id is allowed")
    p_col.add_argument("--out", required=True, help="Raw JSON to write")
    p_col.add_argument("--merge", action="store_true", help="Add to an existing --out file instead of replacing it (second-stage fetches)")
    p_col.set_defaults(func=cmd_collect)

    p_qa_plan = sub.add_parser("qa-plan",help="Emit the JQL + fields for the Product QA report.")
    p_qa_plan.add_argument("--aboutme", default=None, help="Path to acos-aboutme's state/profile.json (default: found next to this skill, flat or plugin layout)")
    p_qa_plan.add_argument("--cloud-id", default=None, help="Override the Jira Cloud site hostname")
    p_qa_plan.add_argument("--agenda", help="Agenda text file; adds the product_qa_agenda query for its keys")
    p_qa_plan.add_argument("--today", help="Override today's date, YYYY-MM-DD (for testing only)")
    p_qa_plan.set_defaults(func=cmd_qa_plan)

    p_qa = sub.add_parser("qa-report", help="Build and render the Product QA report from fetched issues.")
    p_qa.add_argument("--plan", required=True, help="Path to the JSON emitted by qa-plan")
    p_qa.add_argument("--raw", required=True, help="Path to JSON mapping each qa-plan query id to its fetched issues")
    p_qa.add_argument("--agenda", help="Agenda text file, passed verbatim")
    p_qa.add_argument("--format", choices=["html", "json", "md"], default="html")
    p_qa.add_argument("--out", help="Output path; html defaults to /mnt/user-data/outputs/product-qa-<date>.html, md/json print to stdout")
    p_qa.add_argument("--fonts-dir", help="Override the signatry-brand-core fonts directory")
    p_qa.add_argument("--today", help="Override today's date, YYYY-MM-DD (for testing only)")
    p_qa.set_defaults(func=cmd_qa_report)

    p_aqp = sub.add_parser("archive-qa-plan", help="Emit the query for the Archive QA report.")
    p_aqp.add_argument("--aboutme", default=None, help="Path to acos-aboutme's state/profile.json (default: found next to this skill, flat or plugin layout)")
    p_aqp.add_argument("--cloud-id", default=None, help="Override the Jira Cloud site hostname")
    p_aqp.set_defaults(func=cmd_archive_qa_plan)

    p_aq = sub.add_parser("archive-qa-report", help="Build and render the Archive QA report from fetched ideas.")
    p_aq.add_argument("--plan", required=True, help="Path to the JSON emitted by archive-qa-plan")
    p_aq.add_argument("--raw", required=True, help="Path to JSON holding the archive_qa issues")
    p_aq.add_argument("--format", choices=["html", "json", "md"], default="html")
    p_aq.add_argument("--out", help="Output path; html defaults to /mnt/user-data/outputs/archive-qa-<date>.html, md/json print to stdout")
    p_aq.add_argument("--fonts-dir", help="Override the signatry-brand-core fonts directory")
    p_aq.add_argument("--today", help="Override today's date, YYYY-MM-DD (for testing only)")
    p_aq.set_defaults(func=cmd_archive_qa_report)

    p_sqp = sub.add_parser("support-qa-plan", help="Emit the JQL + fields for the Support QA report.")
    p_sqp.add_argument("--aboutme", default=None, help="Path to acos-aboutme's state/profile.json (default: found next to this skill, flat or plugin layout)")
    p_sqp.add_argument("--cloud-id", default=None, help="Override the Jira Cloud site hostname")
    p_sqp.add_argument("--today", help="Override today's date, YYYY-MM-DD (for testing only)")
    p_sqp.set_defaults(func=cmd_support_qa_plan)

    p_sq = sub.add_parser("support-qa-report", help="Build and render the Support QA report from fetched tickets.")
    p_sq.add_argument("--plan", required=True, help="Path to the JSON emitted by support-qa-plan")
    p_sq.add_argument("--raw", required=True, help="Path to JSON mapping each support-qa-plan query id to its fetched issues")
    p_sq.add_argument("--format", choices=["html", "json", "md"], default="html")
    p_sq.add_argument("--out", help="Output path; html defaults to /mnt/user-data/outputs/support-qa-<date>.html, md/json print to stdout")
    p_sq.add_argument("--fonts-dir", help="Override the signatry-brand-core fonts directory")
    p_sq.add_argument("--today", help="Override today's date, YYYY-MM-DD (for testing only)")
    p_sq.set_defaults(func=cmd_support_qa_report)

    p_wqp = sub.add_parser("work-qa-plan", help="Emit the JQL + fields for the Work Boards QA report.")
    p_wqp.add_argument("--aboutme", default=None, help="Path to acos-aboutme's state/profile.json (default: found next to this skill, flat or plugin layout)")
    p_wqp.add_argument("--cloud-id", default=None, help="Override the Jira Cloud site hostname")
    p_wqp.add_argument("--today", help="Override today's date, YYYY-MM-DD (for testing only)")
    p_wqp.set_defaults(func=cmd_work_qa_plan)

    p_wql = sub.add_parser("work-qa-lookups", help="List the slack_search_users lookups still needed after the Jira fetch.")
    p_wql.add_argument("--plan", required=True, help="Path to the JSON emitted by work-qa-plan")
    p_wql.add_argument("--raw", required=True, help="Path to the fetched raw JSON")
    p_wql.add_argument("--cache", default=str(DIRECTORY_CACHE_PATH), help="Directory cache path")
    p_wql.add_argument("--today", help="Override today's date, YYYY-MM-DD (for testing only)")
    p_wql.set_defaults(func=cmd_work_qa_lookups)

    p_wq = sub.add_parser("work-qa-report", help="Build and render the Work Boards QA report.")
    p_wq.add_argument("--plan", required=True, help="Path to the JSON emitted by work-qa-plan")
    p_wq.add_argument("--raw", required=True, help="Path to JSON with work_qa issues and the directory results")
    p_wq.add_argument("--format", choices=["html", "json", "md"], default="html")
    p_wq.add_argument("--out", help="Output path; html defaults to /mnt/user-data/outputs/work-qa-<date>.html, md/json print to stdout")
    p_wq.add_argument("--fonts-dir", help="Override the signatry-brand-core fonts directory")
    p_wq.add_argument("--cache", default=str(DIRECTORY_CACHE_PATH), help="Directory cache path")
    p_wq.add_argument("--no-cache-write", action="store_true", help="Don't update the directory cache (tests)")
    p_wq.add_argument("--today", help="Override today's date, YYYY-MM-DD (for testing only)")
    p_wq.set_defaults(func=cmd_work_qa_report)

    p_fp = sub.add_parser("focus-plan", help="Emit the first-stage query for the Personal Focus dashboard.")
    p_fp.add_argument("--aboutme", default=None, help="Path to acos-aboutme's state/profile.json (default: found next to this skill, flat or plugin layout)")
    p_fp.add_argument("--cloud-id", default=None, help="Override the Jira Cloud site hostname")
    p_fp.add_argument("--today", help="Override today's date, YYYY-MM-DD (for testing only)")
    p_fp.set_defaults(func=cmd_focus_plan)

    p_fc = sub.add_parser("focus-comments", help="Emit the second-stage comments query from the fetched focus_items.")
    p_fc.add_argument("--plan", required=True, help="Path to the JSON emitted by focus-plan")
    p_fc.add_argument("--raw", required=True, help="Path to the raw JSON holding focus_items")
    p_fc.add_argument("--today", help="Override today's date, YYYY-MM-DD (for testing only)")
    p_fc.set_defaults(func=cmd_focus_comments)

    p_fr = sub.add_parser("focus-report", help="Build and render the Personal Focus dashboard.")
    p_fr.add_argument("--plan", required=True, help="Path to the JSON emitted by focus-plan")
    p_fr.add_argument("--raw", required=True, help="Path to JSON with focus_items and focus_comments")
    p_fr.add_argument("--format", choices=["html", "json", "md"], default="html")
    p_fr.add_argument("--out", help="Output path; html defaults to /mnt/user-data/outputs/focus-<date>.html, md/json print to stdout")
    p_fr.add_argument("--fonts-dir", help="Override the signatry-brand-core fonts directory")
    p_fr.add_argument("--today", help="Override today's date, YYYY-MM-DD (for testing only)")
    p_fr.set_defaults(func=cmd_focus_report)

    args = parser.parse_args()
    if hasattr(args, "aboutme"):
        args.aboutme = resolve_aboutme_path(args.aboutme)
    args.func(args)


if __name__ == "__main__":
    main()
