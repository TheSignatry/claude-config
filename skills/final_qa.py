#!/usr/bin/env python3
"""Run the full pre-commit/pre-PR QA pass across every skill under skills/.

Combines what skill_budget_audit.py/lint_skills.py/package_skill.py already
do individually, plus two cross-cutting checks that only make sense once
every skill's data is in hand:

  1. Lint every skill (lint_skills.py's lint_skill()) -- structural/schema/
     changelog-standard validation, IT15 Restricted-data scan.
  2. Budget-audit every skill (skill_budget_audit.py's analyze_skill()) --
     advisory context/token-budget check. Refreshes every skill's
     _exclude/skill_budget_audit.md and skills/skill_budget_stats.json,
     not just the ones with findings.
  3. Flag any skill with deferred content but no entry in
     skills/deferred_usage.json (silently defaulting to the more
     conservative deferred-full-use classification, unreviewed).
  4. Flag any skill whose frontmatter version/release_date don't match
     README.md's version table.
  5. Package every skill that passes lint (package_skill.py's build_zip())
     -- also refreshes any zip left over from a prior version, since
     build_zip() deletes old {slug}-*.zip files before writing the new one.
  6. Run the unit tests of every skill that has a tests/ directory
     (python3 -m unittest discover -s tests, from the skill's root). A
     failing or erroring suite is BLOCKING, like an ERROR lint finding. A
     passing suite that skipped tests shows PASS* and adds a warning.
     tests/ itself never ships -- package_skill.py excludes it.
  7. For each plugin under plugins/ (next to skills/): lint_skills.py's
     plugin checks (IT15 scan, fixture names, manifest, layout, each
     skill's SKILL.md), its tests/ suite, and, if it passes lint, a
     package_plugin.py build, as a plugins/{name} row of the same table and
     summary. The build here doesn't refuse uncommitted changes, since this
     pass runs before the commit; it notes them instead. Build the zip you
     upload with package_plugin.py itself, from the commit. Plugins aren't
     budget-audited or in README's skill table, so Budget shows n/a. A
     finding or failure there is BLOCKING too.

This does NOT check org-instructions/ (that needs an actual regenerate-
and-diff, not a static comparison) or whether README's prose descriptions
still read accurately (a judgment call, not something a script can
verify) -- see CLAUDE.md's "Final QA pass" section for those steps.

Usage:
  python3 skills/final_qa.py
  python3 skills/final_qa.py --path path/to/skills

Exit codes:
  0 - no ERROR/CRITICAL lint finding and no failing test suite (warnings may still print)
  1 - at least one ERROR/CRITICAL lint finding or failing test suite
"""
import argparse
import datetime
import json
import re
import statistics
import subprocess
import sys
from pathlib import Path

from lint_skills import SEVERITY_CRITICAL, SEVERITY_ERROR, SEVERITY_WARNING, discover_plugins, lint_plugin, lint_skill
from skill_budget_audit import (
    STATS_FILENAME,
    analyze_skill,
    build_corpus_index,
    classify_deferred_usage,
    load_deferred_usage_config,
    load_stats_store,
    record_skill_snapshot,
    render_markdown,
    save_stats_store,
    typical_total_for,
    write_report,
)
from package_plugin import build_plugin_zip, check_plugin_zip, uncommitted_changes
from package_skill import build_zip

README_SLUG_RE = re.compile(r"`([a-z0-9\-]+)`")


def discover_skills(root):
    return sorted(d for d in root.iterdir() if d.is_dir() and not d.name.startswith("."))


def run_lint_phase(skill_dirs, schema, allowlist):
    return {d.name: lint_skill(d, schema, allowlist) for d in skill_dirs}


def parse_readme_table(readme_text):
    """Returns {slug: (version, release_date)} parsed from the Skills table.
    Matches any table row whose first cell has a backtick-quoted slug --
    naturally skips the header/separator rows, which have neither."""
    entries = {}
    for line in readme_text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if len(cells) < 4:
            continue
        m = README_SLUG_RE.search(cells[0])
        if not m:
            continue
        entries[m.group(1)] = (cells[-2], cells[-1])
    return entries


def check_readme_freshness(root, budget_index):
    """Compares each skill's actual frontmatter version/release_date against
    README.md's version table. README.md is always resolved relative to
    this script's own location (matching how lint_skills.py resolves
    schemas/skill-schema.json) -- it's a repo-level file, not something
    that exists relative to an arbitrary --path fixture root."""
    readme_path = Path(__file__).parent.parent / "README.md"
    if not readme_path.exists():
        return ["README.md not found"]
    table = parse_readme_table(readme_path.read_text(encoding="utf-8"))

    issues = []
    for name, entry in sorted(budget_index.items()):
        frontmatter = entry.get("frontmatter")
        if not isinstance(frontmatter, dict):
            continue
        actual_version = str(frontmatter.get("version", ""))
        actual_date = str(frontmatter.get("release_date", ""))
        if name not in table:
            issues.append(f"{name}: missing from README.md's version table")
            continue
        readme_version, readme_date = table[name]
        if readme_version != actual_version or readme_date != actual_date:
            issues.append(
                f"{name}: README shows {readme_version}/{readme_date}, actual is {actual_version}/{actual_date}"
            )
    return issues


def check_deferred_usage_gap(budget_results, deferred_usage_config):
    issues = []
    for name in sorted(budget_results):
        deferred_tokens = budget_results[name]["composition"]["deferred"]["tokens"]
        if deferred_tokens > 0 and name not in deferred_usage_config:
            issues.append(
                f"{name}: {deferred_tokens:,} deferred tokens, no deferred_usage.json entry "
                "(defaults to deferred-full-use, unreviewed)"
            )
    return issues


def run_package_phase(skill_dirs, lint_results, budget_index):
    """Packages every skill that passes lint, returning {name: {"status", "note"/"reason"}}.
    Notes any pre-existing zip's version before build_zip() deletes and
    replaces it, so the summary can distinguish a stale rebuild from a
    first-time packaging or an already-current one."""
    results = {}
    for skill_dir in skill_dirs:
        name = skill_dir.name
        blocking = [i for i in lint_results.get(name, []) if i[0] in (SEVERITY_ERROR, SEVERITY_CRITICAL)]
        if blocking:
            results[name] = {"status": "skipped", "reason": "failed lint"}
            continue

        entry = budget_index.get(name)
        frontmatter = entry.get("frontmatter") if entry else None
        if not isinstance(frontmatter, dict) or not frontmatter.get("version"):
            results[name] = {"status": "skipped", "reason": "no usable frontmatter/version"}
            continue

        slug = frontmatter.get("name", name)
        version = str(frontmatter["version"])
        existing = sorted(skill_dir.glob(f"{slug}-*.zip"))
        previous_version = existing[0].stem[len(slug) + 1 :] if existing else None

        build_zip(skill_dir, slug, version)

        if previous_version is None:
            note = "packaged for the first time"
        elif previous_version == version:
            note = "already current"
        else:
            note = f"stale {previous_version}->{version}, refreshed"
        results[name] = {"status": "packaged", "note": note}
    return results


def run_plugin_package_phase(plugin_dirs, lint_results):
    """Packages every plugin that passes lint, returning {"plugins/{name}": {"status",
    "note"/"reason"}} like run_package_phase. Writes plugins/{name}/{name}-{version}.zip,
    replacing older ones, and notes uncommitted changes rather than refusing them."""
    results = {}
    for plugin_dir in plugin_dirs:
        key = f"plugins/{plugin_dir.name}"
        if any(s in (SEVERITY_ERROR, SEVERITY_CRITICAL) for s, _ in lint_results.get(key, [])):
            results[key] = {"status": "skipped", "reason": "failed lint"}
            continue
        manifest = json.loads((plugin_dir / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        out_path = plugin_dir / f"{manifest['name']}-{manifest['version']}.zip"
        for old in plugin_dir.glob(f"{manifest['name']}-*.zip"):
            old.unlink()
        build_plugin_zip(plugin_dir, out_path)
        problems = check_plugin_zip(out_path, plugin_dir.name)
        if problems:
            out_path.unlink()
            results[key] = {"status": "skipped", "reason": f"zip check failed: {problems[0]}"}
            continue
        dirty = " (uncommitted changes)" if uncommitted_changes(plugin_dir) else ""
        results[key] = {"status": "packaged", "note": f"packaged {out_path.name}{dirty}"}
    return results


def run_test_phase(dirs):
    """Runs the tests/ suite of each skill or plugin folder that has one, returning
    {name: {"ok", "skipped", "note"}}. The note is unittest's own last line ("OK",
    "FAILED (failures=2)") with the test count; skipped says some tests were skipped."""
    results = {}
    for folder in dirs:
        if not (folder / "tests").is_dir():
            continue
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
                cwd=folder, capture_output=True, text=True, timeout=600,
            )
        except subprocess.TimeoutExpired:
            results[folder.name] = {"ok": False, "skipped": False, "note": "timed out after 600s"}
            continue
        lines = [l.strip() for l in proc.stderr.splitlines() if l.strip()]
        ran = next((l for l in reversed(lines) if l.startswith("Ran ")), "no tests ran")
        status = lines[-1] if lines else "no output"
        results[folder.name] = {"ok": proc.returncode == 0, "skipped": "skipped=" in status,
                                "note": f"{ran.split(' in ')[0]}, {status}"}
    return results


def print_summary(names, lint_results, budget_results, package_results, deferred_gap_issues, readme_issues,
                  test_results):
    """Prints one row per skill or plugins/{name}, then the counts, BLOCKING, and WARNINGS."""
    print(f"{'Skill or plugin':<30} {'Lint':<8} {'Budget':<10} {'Tests':<8} Package")
    for name in names:
        issues = lint_results.get(name, [])
        blocking = [i for i in issues if i[0] in (SEVERITY_ERROR, SEVERITY_CRITICAL)]
        lint_status = "FAIL" if blocking else ("WARN" if issues else "PASS")

        budget_result = budget_results.get(name)
        if budget_result is None:
            budget_status = "n/a"
        else:
            budget_status = "OUTLIER" if budget_result["comparison"]["is_outlier"] else "ok"

        test = test_results.get(name)
        if test is None:
            test_status = "n/a"
        elif not test["ok"]:
            test_status = "FAIL"
        else:
            test_status = "PASS*" if test["skipped"] else "PASS"

        pkg = package_results.get(name, {})
        pkg_note = pkg.get("note") or pkg.get("reason") or "n/a"
        print(f"{name:<30} {lint_status:<8} {budget_status:<10} {test_status:<8} {pkg_note}")

    total = len(names)
    blocking_lines = [
        f"{name}: {severity} {message}"
        for name, issues in lint_results.items()
        for severity, message in issues
        if severity in (SEVERITY_ERROR, SEVERITY_CRITICAL)
    ]
    blocking_lines.extend(
        f"{name}: tests failed ({result['note']})"
        for name, result in sorted(test_results.items())
        if not result["ok"]
    )
    clean = total - len({name for name, issues in lint_results.items()
                          for severity, _ in issues if severity in (SEVERITY_ERROR, SEVERITY_CRITICAL)})

    warnings = [
        f"{name}: {message}"
        for name, issues in lint_results.items()
        for severity, message in issues
        if severity == SEVERITY_WARNING
    ]
    warnings.extend(
        f"{name}: token-budget outlier (see _exclude/skill_budget_audit.md)"
        for name, result in sorted(budget_results.items())
        if result["comparison"]["is_outlier"]
    )
    warnings.extend(
        f"{name}: tests passed, but some were skipped ({result['note']}); find out why before trusting the PASS"
        for name, result in sorted(test_results.items())
        if result["ok"] and result["skipped"]
    )
    warnings.extend(deferred_gap_issues)
    warnings.extend(f"README.md: {msg}" for msg in readme_issues)

    print()
    print(f"{clean}/{total} linted clean.  {len(blocking_lines)} blocking, {len(warnings)} warnings.")
    if blocking_lines:
        print()
        print("BLOCKING:")
        for line in blocking_lines:
            print(f"  - {line}")
    if warnings:
        print()
        print("WARNINGS:")
        for line in warnings:
            print(f"  - {line}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--path", default=str(Path(__file__).parent), help="Path to the skills/ directory")
    args = parser.parse_args()

    root = Path(args.path).resolve()
    if not root.is_dir():
        print(f"{root}: not a directory", file=sys.stderr)
        return 1

    schema_path = Path(__file__).parent.parent / "schemas" / "skill-schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))

    allowlist_path = Path(__file__).parent / "lint_allowlist.json"
    allowlist = {}
    if allowlist_path.exists():
        raw_allowlist = json.loads(allowlist_path.read_text(encoding="utf-8"))
        allowlist = {k: v for k, v in raw_allowlist.items() if not k.startswith("_")}

    skill_dirs = discover_skills(root)
    lint_results = run_lint_phase(skill_dirs, schema, allowlist)

    deferred_usage_config = load_deferred_usage_config()
    budget_index, budget_load_errors = build_corpus_index(root)
    for name, error in sorted(budget_load_errors.items()):
        print(f"[SKIP] {name}: {error}", file=sys.stderr)

    typical_pairs = [
        typical_total_for(entry, classify_deferred_usage(name, deferred_usage_config)[0])
        for name, entry in budget_index.items()
    ]
    sibling_count = len(budget_index)
    median_typical_tokens = statistics.median([t for t, l in typical_pairs]) if sibling_count >= 2 else None
    median_typical_lines = statistics.median([l for t, l in typical_pairs]) if sibling_count >= 2 else None

    today = datetime.date.today().isoformat()
    stats_path = root / STATS_FILENAME
    store = load_stats_store(stats_path)
    store["corpus"] = {
        "recorded_at": today,
        "sibling_count": sibling_count,
        "median_typical_lines": median_typical_lines,
        "median_typical_tokens": median_typical_tokens,
    }

    budget_results = {}
    for name, entry in sorted(budget_index.items()):
        result = analyze_skill(
            name, entry, median_typical_lines, median_typical_tokens, sibling_count, deferred_usage_config
        )
        result["version_delta"] = record_skill_snapshot(
            store, name, result["version"], result["release_date"], result["composition"], today
        )
        write_report(entry["skill_dir"], "skill_budget_audit.md", render_markdown(result))
        budget_results[name] = result
    save_stats_store(stats_path, store)

    deferred_gap_issues = check_deferred_usage_gap(budget_results, deferred_usage_config)
    readme_issues = check_readme_freshness(root, budget_index)
    package_results = run_package_phase(skill_dirs, lint_results, budget_index)
    test_results = run_test_phase(skill_dirs)

    plugin_dirs = discover_plugins(root)
    for plugin_dir in plugin_dirs:
        lint_results[f"plugins/{plugin_dir.name}"] = lint_plugin(plugin_dir, root)
    test_results.update({f"plugins/{name}": result for name, result in run_test_phase(plugin_dirs).items()})
    package_results.update(run_plugin_package_phase(plugin_dirs, lint_results))
    names = [d.name for d in skill_dirs] + [f"plugins/{d.name}" for d in plugin_dirs]

    print_summary(names, lint_results, budget_results, package_results, deferred_gap_issues, readme_issues,
                  test_results)
    for name, result in sorted(test_results.items()):
        print(f"\nTests, {name}: {result['note']}")

    has_error = any(
        severity in (SEVERITY_ERROR, SEVERITY_CRITICAL) for issues in lint_results.values() for severity, _ in issues
    ) or any(not r["ok"] for r in test_results.values())
    return 1 if has_error else 0


if __name__ == "__main__":
    sys.exit(main())
