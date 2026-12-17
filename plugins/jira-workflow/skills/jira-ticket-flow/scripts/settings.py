"""Load and check the per-person settings both Jira skills read.

Setup writes ~/.claude/state/jira-ticket-flow/settings.json; nothing else does. A missing,
unreadable, or malformed file stops the caller with a message that names the problem,
so a bad file never turns into a page that silently does nothing.

  settings.py show                print the saved settings, or say there are none
  settings.py notes               print where plan notes go: "folder PATH", "claude-docs", or "none"
  settings.py notes-dir           print the plan notes folder as an absolute path, or "none"
  settings.py save --in FILE      check FILE and save it as the settings
  settings.py decline             stop the setup offer at session start until settings are saved
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import NoReturn

SETTINGS = Path.home() / ".claude" / "state" / "jira-ticket-flow" / "settings.json"
DECLINED = SETTINGS.with_name("setup-declined")  # the session-start hook skips its setup offer while this exists
DEFAULTS = {"default_days": 14, "connector": "Atlassian MCP"}
REQUIRED_TEXT = ("name", "repos_root", "jira_site", "github_owner")
ROLES = ("in_progress", "review", "done")
PROJECT_KEY = re.compile(r"[A-Z][A-Z0-9]*")  # as the page expects; use fullmatch with both
TICKET_KEY = re.compile(r"([A-Z][A-Z0-9]*)-\d+")  # group 1 is the project


class SettingsError(Exception):
    """The settings file is missing or doesn't hold what the skills need."""


def is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def check(settings: object) -> dict:
    """Return the settings with defaults filled in, or raise SettingsError naming the first bad key."""
    if not isinstance(settings, dict):
        raise SettingsError("settings must be a JSON object")
    for key in REQUIRED_TEXT:
        if not is_text(settings.get(key)):
            raise SettingsError(f"'{key}' is missing or empty")
    site = settings["jira_site"]  # saved as given, so stray spaces would reach every link
    if "://" in site or "/" in site or any(c.isspace() for c in site):
        raise SettingsError("'jira_site' must be the bare host name, such as example.atlassian.net")
    if "connector" in settings and not is_text(settings["connector"]):
        raise SettingsError("'connector' must be the Atlassian connector's name; leave it out for \"Atlassian MCP\"")
    projects = settings.get("projects")
    if not isinstance(projects, dict) or not projects:
        raise SettingsError("'projects' needs at least one Jira project")
    for key, project in projects.items():
        if not PROJECT_KEY.fullmatch(key):
            raise SettingsError(f"project {key}: the key must be capital letters and digits, such as PROJ")
        flow = project.get("flow") if isinstance(project, dict) else None
        if not (isinstance(flow, list) and flow and all(is_text(s) for s in flow)):
            raise SettingsError(f"project {key}: 'flow' must be a non-empty list of status names")
        for role in ROLES:
            if project.get(role) not in flow:
                raise SettingsError(f"project {key}: '{role}' must be one of the statuses in its flow")
    repos = settings.get("repos", {})
    if not isinstance(repos, dict):
        raise SettingsError("'repos' must be an object")
    filled = {}
    for name, repo in repos.items():
        if not (isinstance(repo, dict) and is_text(repo.get("dev_branch"))):
            raise SettingsError(f"repo {name}: 'dev_branch' is missing or empty")
        if "labels" in repo and not (isinstance(repo["labels"], list) and all(is_text(x) for x in repo["labels"])):
            raise SettingsError(f"repo {name}: 'labels' must be a list of label names")
        if "release_branch" in repo and not is_text(repo["release_branch"]):
            raise SettingsError(f"repo {name}: 'release_branch' must be a branch name; leave it out for main")
        ticket = repo.get("default_ticket")  # null means none, as leaving it out does
        if ticket is not None and not (isinstance(ticket, str) and TICKET_KEY.fullmatch(ticket)):
            raise SettingsError(f"repo {name}: 'default_ticket' must be a ticket key, such as PROJ-100")
        filled[name] = {"release_branch": "main", **repo}
    days = settings.get("default_days", DEFAULTS["default_days"])
    if not (isinstance(days, int) and not isinstance(days, bool) and days > 0):
        raise SettingsError("'default_days' must be a whole number above zero")
    if "plan_docs" in settings:
        if settings["plan_docs"] is not True:
            raise SettingsError("'plan_docs' must be true; leave it out to keep plan notes elsewhere")
        if "notes_dir" in settings:
            raise SettingsError("set 'notes_dir' or 'plan_docs', not both: plan notes go to one place")
    checked = {**DEFAULTS, **settings, "repos": filled}
    checked["repos_root"] = _folder("repos_root", settings["repos_root"], example="~/Code")
    if "notes_dir" in settings:
        checked["notes_dir"] = _folder("notes_dir", settings["notes_dir"], example="~/Documents/Plan Notes",
                                       if_empty="must be a folder path; leave it out for no plan notes")
    return checked


def _folder(key: str, value: object, *, example: str, if_empty: str = "is missing or empty") -> str:
    """A folder setting, absolute with ~ expanded; a relative path would depend on where a script runs."""
    if not is_text(value):
        raise SettingsError(f"'{key}' {if_empty}")
    try:
        path = Path(value.strip()).expanduser()
    except RuntimeError:  # ~name for a user that doesn't exist
        raise SettingsError(f"'{key}' starts with an unknown home folder: {value.strip()}") from None
    if not path.is_absolute():
        raise SettingsError(f"'{key}' must be an absolute path, such as {example}")
    return str(path)


def load(path: Path = SETTINGS) -> dict:
    """Read and check the settings file. Raises SettingsError if it can't be used."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SettingsError(f"no settings at {path}; run /jira-workflow:jira-ticket-flow setup") from None
    except (OSError, ValueError) as err:  # ValueError covers bad JSON and bytes that aren't UTF-8
        raise SettingsError(f"could not read {path}: {err}") from None
    return check(raw)


def load_or_exit() -> dict:
    """load() for a command-line script: a problem ends the script with its message."""
    try:
        return load()
    except SettingsError as error:
        exit_with(error)


def exit_with(error: SettingsError) -> NoReturn:
    """End a command-line script with a settings problem, worded the same everywhere."""
    sys.exit(f"jira-ticket-flow settings: {error}")


def save(settings: object, path: Path = SETTINGS) -> None:
    """Check the settings and write them as given (defaults stay implicit). Clears a decline."""
    check(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
    path.with_name(DECLINED.name).unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("show")
    sub.add_parser("notes")
    sub.add_parser("notes-dir")
    write = sub.add_parser("save")
    write.add_argument("--in", dest="infile", required=True, type=Path, help="the confirmed settings as JSON")
    sub.add_parser("decline")
    args = parser.parse_args()
    if args.command == "show":
        print(SETTINGS.read_text(encoding="utf-8") if SETTINGS.exists() else f"No settings yet at {SETTINGS}.")
    elif args.command == "notes":
        settings = load_or_exit()
        if settings.get("plan_docs"):
            print("claude-docs")
        else:
            print(f"folder {settings['notes_dir']}" if "notes_dir" in settings else "none")
    elif args.command == "notes-dir":
        print(load_or_exit().get("notes_dir", "none"))
    elif args.command == "save":
        try:
            save(json.loads(args.infile.expanduser().read_text(encoding="utf-8")))
        except (OSError, ValueError, SettingsError) as error:
            sys.exit(f"not saved: {error}")
        print(f"saved {SETTINGS}")
    elif args.command == "decline":
        DECLINED.parent.mkdir(parents=True, exist_ok=True)
        DECLINED.touch()
        print("setup offer turned off; run /jira-workflow:jira-ticket-flow setup any time")


if __name__ == "__main__":
    main()
