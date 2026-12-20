#!/usr/bin/env python3
"""List recent pull requests in the user's GitHub repos and the Jira keys they reference.

Read-only: it runs `git remote`, `gh pr list`, `gh pr view` and `gh api user`, nothing else.
Prints compact JSON to stdout; each repo's settings appear once, under "repo_settings".

    gather_prs.py [--since YYYY-MM-DD | --days N] [REPO ...]
"""

import argparse
import datetime
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL_DIR.parent / "jira-ticket-flow" / "scripts"))  # the shared settings loader
from settings import SettingsError, exit_with, load_or_exit as load_settings  # noqa: E402

PR_FIELDS = "number,title,url,state,isDraft,baseRefName,headRefName,author,createdAt,mergedAt,closedAt,body"
OPEN_PR_FIELDS = "title,url,headRefName"  # open PRs are only matched to keys
GH_TIMEOUT = 120  # seconds for one gh call, so one hung call can't stall the whole run
PR_LIMIT = 200
GITHUB_COMMIT_CAP = 250  # GitHub returns at most this many commits for one PR


def run_gh(*args):
    try:
        result = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=GH_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"gh {args[0]} gave no answer in {GH_TIMEOUT} seconds") from None
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"gh {args[0]} failed")
    return result.stdout


def github_slug(repo_dir):
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_dir), "remote", "get-url", "origin"],
            capture_output=True, text=True, timeout=10,
        )
    except subprocess.TimeoutExpired:
        return None
    # The host is github.com itself or an SSH alias of it (github.com-work), never a longer host name.
    match = re.search(r"(?:^|[@/])github\.com(?:-[^:/]+)?[:/](.+?)(?:\.git)?$", result.stdout.strip())
    return match.group(1) if match else None


def find_repos(config):
    """One folder per GitHub repo owned by github_owner under repos_root, and the names each answers to.

    A worktree or second clone of a repo is skipped, so its PRs are listed once. The folder kept is
    the one named in settings repos, else a full clone (its .git is a folder), else the first by name.
    Returns the kept (folder, slug) pairs and a map from each lowercase folder name and repo name
    to the kept folder, for REPO arguments."""
    root = Path(config["repos_root"])
    if not root.is_dir():
        raise SettingsError(f"'repos_root' {root} is not a folder; "
                            "fix it with /eng-jira-workflow:jira-ticket-flow setup")
    owner = config["github_owner"].lower() + "/"
    clones = {}
    for repo_dir in sorted(root.iterdir()):
        if not (repo_dir / ".git").exists():
            continue
        slug = github_slug(repo_dir)
        if slug and slug.lower().startswith(owner):
            clones.setdefault(slug.lower(), []).append((repo_dir, slug))
    repos, repo_names, folder_names = [], {}, {}
    for found in clones.values():
        kept, slug = min(found, key=lambda clone: (clone[0].name not in config["repos"],
                                                   not (clone[0] / ".git").is_dir()))
        repos.append((kept.name, slug))
        repo_names[slug.rsplit("/", 1)[-1].lower()] = kept.name
        folder_names.update({repo_dir.name.lower(): kept.name for repo_dir, _ in found})
    return sorted(repos), {**repo_names, **folder_names}  # a folder's own name wins over another repo's name


def list_prs(slug, fields, *extra):
    return json.loads(run_gh("pr", "list", "-R", slug, "--limit", str(PR_LIMIT), "--json", fields, *extra))


def repo_listings(slug, in_scope, since):
    """A repo's open PRs and, when in scope, those updated since the window start.
    Open PRs are read from every repo, even when the run is limited to some,
    so a ticket is never called done while a PR elsewhere is still open."""
    still_open = list_prs(slug, OPEN_PR_FIELDS, "--state", "open")
    recent = list_prs(slug, PR_FIELDS, "--state", "all", "--search", f"updated:>={since}") if in_scope else []
    return still_open, recent


def jira_keys(text, project_keys):
    """Keys like PROJ-123 in text; also proj123 in branch names, which drop the dash."""
    pattern = r"(?<![A-Za-z0-9])(" + "|".join(project_keys) + r")[-_]?(\d{1,6})(?!\d)"
    keys = []
    for prefix, number in re.findall(pattern, text or "", flags=re.IGNORECASE):
        key = f"{prefix.upper()}-{number}"
        if key not in keys:
            keys.append(key)
    return keys


def release_commits(slug, number):
    """Commit headlines of a release PR. Merge commits name the branch each change came from."""
    headlines = run_gh("pr", "view", str(number), "-R", slug, "--json", "commits",
                       "--jq", ".commits[].messageHeadline").splitlines()
    return headlines, len(headlines) >= GITHUB_COMMIT_CAP


def first_paragraph(body, limit=400):
    body = re.sub(r"<!--.*?-->", "", body or "", flags=re.DOTALL)
    for paragraph in re.split(r"\n\s*\n", body):
        text = " ".join(paragraph.split())
        if text and not text.startswith("#"):
            return text[:limit]
    return ""


def events_in_window(pr, since):
    events = []
    if pr["createdAt"] >= since:
        events.append({"event": "opened", "at": pr["createdAt"]})
    if pr["mergedAt"] and pr["mergedAt"] >= since:
        events.append({"event": "merged", "at": pr["mergedAt"]})
    elif pr["state"] == "CLOSED" and pr["closedAt"] and pr["closedAt"] >= since:
        events.append({"event": "closed", "at": pr["closedAt"]})
    return events


def window_start(args, config):
    if args.since:
        return args.since.isoformat()
    days = config["default_days"] if args.days is None else args.days
    return (datetime.date.today() - datetime.timedelta(days=days)).isoformat()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("repos", nargs="*", help="limit to these repos, by folder or repo name")
    window = parser.add_mutually_exclusive_group()
    window.add_argument("--since", type=datetime.date.fromisoformat, help="YYYY-MM-DD")
    window.add_argument("--days", type=int)
    args = parser.parse_args()

    config = load_settings()
    since = window_start(args, config)
    project_keys = list(config["projects"])

    try:
        github_login = run_gh("api", "user", "--jq", ".login").strip()
    except RuntimeError as error:
        sys.exit(f"gh api user failed (is gh signed in?): {error}")

    try:
        repos, names = find_repos(config)
    except SettingsError as error:
        exit_with(error)
    only = {names[name.lower()] for name in args.repos if name.lower() in names}
    errors = [{"repo": name, "error": "no repo by that name owned by github_owner under repos_root"}
              for name in args.repos if name.lower() not in names]
    warnings, pull_requests, open_prs_by_key, unconfigured, settings_by_repo = [], [], {}, {}, {}

    with ThreadPoolExecutor(max_workers=8) as pool:  # each gh call is a network round trip
        futures = [pool.submit(repo_listings, slug, not args.repos or name in only, since) for name, slug in repos]

    for (name, slug), future in zip(repos, futures):
        repo_config = config["repos"].get(name)
        try:
            still_open, recent = future.result()
        except RuntimeError as error:
            errors.append({"repo": name, "error": str(error)})
            continue
        for listing, label in ((still_open, "open"), (recent, "recent")):
            if len(listing) >= PR_LIMIT:
                warnings.append(f"{name}: {label} PR list hit the {PR_LIMIT} limit; some PRs are missing")

        for pr in still_open:
            for key in jira_keys(pr["title"] + " " + pr["headRefName"], project_keys):
                open_prs_by_key.setdefault(key, []).append(pr["url"])

        for pr in recent:
            events = events_in_window(pr, since)
            if not events:
                continue
            if repo_config is None:
                unconfigured.setdefault(name, set()).add(pr["baseRefName"])
            repo_settings = repo_config or {}
            release_branch = repo_settings.get("release_branch", "main")
            linked = jira_keys(pr["title"] + " " + pr["headRefName"], project_keys)

            is_release_pr = (
                any(e["event"] == "merged" for e in events)
                and pr["baseRefName"] == release_branch
                and pr["headRefName"] == repo_settings.get("dev_branch")
            )
            release_keys, truncated = [], False
            if is_release_pr:
                try:
                    headlines, truncated = release_commits(slug, pr["number"])
                    release_keys = [k for k in jira_keys("\n".join(headlines), project_keys) if k not in linked]
                except RuntimeError as error:
                    errors.append({"repo": name, "error": f"commits of #{pr['number']}: {error}"})

            settings_by_repo[name] = {
                "slug": slug,
                "configured": repo_config is not None,
                "dev_branch": repo_settings.get("dev_branch"),
                "release_branch": release_branch,
                "default_ticket": repo_settings.get("default_ticket"),
            }
            pull_requests.append({
                "repo": name,
                "number": pr["number"],
                "url": pr["url"],
                "title": pr["title"],
                "state": pr["state"],
                "draft": pr["isDraft"],
                "base": pr["baseRefName"],
                "head": pr["headRefName"],
                "author": (pr.get("author") or {}).get("login"),
                "events": events,
                "linked_keys": linked,
                "is_release_pr": is_release_pr,
                "release_keys": release_keys,
                "release_commits_truncated": truncated,
                "body_keys": [k for k in jira_keys(pr["body"], project_keys) if k not in linked + release_keys],
                "summary": first_paragraph(pr["body"]),
            })

    json.dump({
        "since": since,
        "github_login": github_login,
        "pull_requests": pull_requests,
        "repo_settings": settings_by_repo,
        "open_prs_by_key": open_prs_by_key,
        "unconfigured_repos": {name: sorted(bases) for name, bases in unconfigured.items()},
        "warnings": warnings,
        "errors": errors,
    }, sys.stdout, separators=(",", ":"))
    print()


if __name__ == "__main__":
    main()
