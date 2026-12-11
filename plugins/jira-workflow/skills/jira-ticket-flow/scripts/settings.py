"""Load and check the per-person settings both Jira skills read.

Setup writes ~/.claude/state/jira-ticket-flow/settings.json; nothing else does. A missing,
unreadable, or malformed file stops the caller with a message that names the problem,
so a bad file never turns into a page that silently does nothing.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

SETTINGS = Path.home() / ".claude" / "state" / "jira-ticket-flow" / "settings.json"
DEFAULTS = {"default_days": 14, "connector": "Atlassian MCP"}
REQUIRED_TEXT = ("name", "repos_root", "jira_site", "github_owner")
ROLES = ("in_progress", "review", "done")


class SettingsError(Exception):
    """The settings file is missing or doesn't hold what the skills need."""


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def check(settings: object) -> dict:
    """Return the settings with defaults filled in, or raise SettingsError naming the first bad key."""
    if not isinstance(settings, dict):
        raise SettingsError("settings must be a JSON object")
    for key in REQUIRED_TEXT:
        if not _text(settings.get(key)):
            raise SettingsError(f"'{key}' is missing or empty")
    projects = settings.get("projects")
    if not isinstance(projects, dict) or not projects:
        raise SettingsError("'projects' needs at least one Jira project")
    for key, project in projects.items():
        flow = project.get("flow") if isinstance(project, dict) else None
        if not (isinstance(flow, list) and flow and all(_text(s) for s in flow)):
            raise SettingsError(f"project {key}: 'flow' must be a non-empty list of status names")
        for role in ROLES:
            if project.get(role) not in flow:
                raise SettingsError(f"project {key}: '{role}' must be one of the statuses in its flow")
    repos = settings.get("repos", {})
    if not isinstance(repos, dict):
        raise SettingsError("'repos' must be an object")
    filled = {}
    for name, repo in repos.items():
        if not (isinstance(repo, dict) and _text(repo.get("dev_branch"))):
            raise SettingsError(f"repo {name}: 'dev_branch' is missing or empty")
        if "labels" in repo and not (isinstance(repo["labels"], list) and all(_text(x) for x in repo["labels"])):
            raise SettingsError(f"repo {name}: 'labels' must be a list of label names")
        filled[name] = {"release_branch": "main", **repo}
    days = settings.get("default_days", DEFAULTS["default_days"])
    if not (isinstance(days, int) and not isinstance(days, bool) and days > 0):
        raise SettingsError("'default_days' must be a whole number above zero")
    return {**DEFAULTS, **settings, "repos": filled}


def load(path: Path = SETTINGS) -> dict:
    """Read and check the settings file. Raises SettingsError if it can't be used."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SettingsError(f"no settings at {path}; run /jira-ticket-flow setup") from None
    except (OSError, json.JSONDecodeError) as err:
        raise SettingsError(f"could not read {path}: {err}") from None
    return check(raw)


def load_or_exit() -> dict:
    """load() for a command-line script: a problem ends the script with its message."""
    try:
        return load()
    except SettingsError as error:
        sys.exit(f"jira-ticket-flow settings: {error}")
