"""The index of a person's plan docs in Claude Docs, kept as a cache of what the docs say.

Claude Docs can't list or search docs, so the skills keep this index to find a ticket's plan
and the open plans. Each doc's Details table is the truth: Claude corrects the index from it
before changing a plan, and rebuilds the whole index from list_artifacts when it is missing.
It lives in ~/.claude/state/jira-ticket-flow/plan-docs.json, beside the settings.

A DOC argument is a doc's slug (UUID) or its claude.ai link in any form. Ticket and PR values
are full URLs and branches are "{repo} {branch}", as plan notes keep them.

  plan_docs.py add --slug S --url U --title T [--project P] [--ticket URL]
                                    index a new doc (status draft)
  plan_docs.py set DOC [--status S] [--title T] [--project P]
  plan_docs.py add-to DOC {jira,branches,prs} VALUE
  plan_docs.py find --ticket URL [--branch "REPO BRANCH"] [--plan DOC]
                                    print the plan's link, "none", "several", or "no-index"
  plan_docs.py open                 print the open plans as JSON, or "no-index"
  plan_docs.py rebuild --from FILE  replace the index with FILE's JSON list of entries
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

INDEX = Path.home() / ".claude" / "state" / "jira-ticket-flow" / "plan-docs.json"
STATUSES = ("draft", "open", "active", "blocked", "done", "superseded", "abandoned", "gone")
OPEN = ("draft", "open", "active", "blocked")
LISTS = ("jira", "branches", "prs")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
NO_INDEX = "no-index"


class PlanDocsError(Exception):
    """The index or an argument can't be used; the message says why."""


def doc_id(value: str) -> str:
    """A doc's id from its slug or any form of its link: claude.ai/[code/]artifact/[title-]id,
    where id is a UUID or 22 characters."""
    value = value.strip().split("?", 1)[0].split("#", 1)[0].rstrip("/")
    found = UUID.search(value.lower())
    if found and value.lower().endswith(found.group()):
        return found.group()
    return value.rsplit("/", 1)[-1][-22:]


def read(path: Path = INDEX) -> list[dict] | None:
    """The index entries, or None when there is no index yet."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as err:
        raise PlanDocsError(f"could not read {path}: {err}; rebuild it from the docs") from None
    if not (isinstance(data, dict) and isinstance(data.get("docs"), list)):
        raise PlanDocsError(f"{path} isn't a plan-docs index; rebuild it from the docs")
    return data["docs"]


def write(docs: list[dict], path: Path = INDEX) -> None:
    """Replace the index in one step, so a crash never leaves half a file. The temp name
    carries the process ID, so two sessions writing at once never share one temp file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps({"docs": docs}, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def entry(slug: str, url: str, title: str, project: str = "", status: str = "draft", jira=(), branches=(), prs=()) -> dict:
    """A checked index entry."""
    if not UUID.fullmatch(slug.strip().lower()):
        raise PlanDocsError(f"{slug!r} isn't a doc slug (a UUID, as list_artifacts gives it)")
    if not url.strip().startswith("https://"):
        raise PlanDocsError(f"{url!r} isn't a doc link")
    if not title.strip():
        raise PlanDocsError("a doc needs its title")
    if status not in STATUSES:
        raise PlanDocsError(f"status must be one of {', '.join(STATUSES)}")
    lists = {"jira": jira, "branches": branches, "prs": prs}
    for name, values in lists.items():
        if not (isinstance(values, (list, tuple)) and all(isinstance(v, str) and v.strip() for v in values)):
            raise PlanDocsError(f"{name} must be a list of non-empty text")
    return {"slug": slug.strip().lower(), "url": url.strip(), "title": title.strip(), "project": project.strip(),
            "status": status, **{name: list(dict.fromkeys(v.strip() for v in values)) for name, values in lists.items()}}


def lookup(docs: list[dict], doc: str) -> dict:
    """The entry for a slug or link; an unknown doc is an error, never a guess."""
    wanted = doc_id(doc)
    for item in docs:
        if wanted in (item["slug"], doc_id(item["url"])):
            return item
    raise PlanDocsError(f"{doc} isn't in the index; add it, or rebuild the index from the docs")


def find(docs: list[dict], ticket: str, branch: str = "", plan: str = "") -> str:
    """notes.md's three rules, in order; the first that gives exactly one plan wins."""
    live = [d for d in docs if d["status"] != "gone"]
    wanted = doc_id(plan) if plan else None
    rules = [
        [d for d in live if wanted in (d["slug"], doc_id(d["url"]))] if plan else [],
        [d for d in live if branch in d["branches"] and ticket in d["jira"]] if branch else [],
        [d for d in live if d["jira"] == [ticket]],  # plans listing several tickets never match by URL
    ]
    for matches in rules:
        if len(matches) == 1:
            return matches[0]["url"]
    return "several" if any(len(m) > 1 for m in rules) else "none"


def rebuild(raw: object) -> list[dict]:
    """Checked entries from the list Claude built out of list_artifacts and the Details tables."""
    if not isinstance(raw, list):
        raise PlanDocsError("rebuild takes a JSON list of entries")
    docs = []
    for item in raw:
        if not isinstance(item, dict):
            raise PlanDocsError("each entry is a JSON object")
        docs.append(entry(str(item.get("slug", "")), str(item.get("url", "")), str(item.get("title", "")),
                          str(item.get("project") or ""), item.get("status", "draft"),
                          item.get("jira", []), item.get("branches", []), item.get("prs", [])))
    if len({d["slug"] for d in docs}) != len(docs):
        raise PlanDocsError("the same doc is listed twice")
    return docs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add")
    add.add_argument("--slug", required=True)
    add.add_argument("--url", required=True)
    add.add_argument("--title", required=True)
    add.add_argument("--project", default="")
    add.add_argument("--ticket", action="append", default=[])
    change = sub.add_parser("set")
    change.add_argument("doc")
    change.add_argument("--status", choices=STATUSES)
    change.add_argument("--title")
    change.add_argument("--project")
    extend = sub.add_parser("add-to")
    extend.add_argument("doc")
    extend.add_argument("field", choices=LISTS)
    extend.add_argument("value")
    search = sub.add_parser("find")
    search.add_argument("--ticket", required=True)
    search.add_argument("--branch", default="")
    search.add_argument("--plan", default="")
    sub.add_parser("open")
    restore = sub.add_parser("rebuild")
    restore.add_argument("--from", dest="infile", required=True, type=Path)
    args = parser.parse_args()
    try:
        if args.command == "rebuild":
            try:
                raw = json.loads(args.infile.expanduser().read_text(encoding="utf-8"))
            except (OSError, ValueError) as err:
                raise PlanDocsError(f"could not read {args.infile}: {err}") from None
            docs = rebuild(raw)
            write(docs)
            print(f"indexed {len(docs)} plan docs")
            return
        docs = read()
        if args.command in ("find", "open") and docs is None:
            print(NO_INDEX)
            return
        docs = docs or []
        if args.command == "find":
            print(find(docs, args.ticket.strip(), args.branch.strip(), args.plan.strip()))
        elif args.command == "open":
            print(json.dumps([d for d in docs if d["status"] in OPEN], indent=2))
        elif args.command == "add":
            new = entry(args.slug, args.url, args.title, args.project, jira=args.ticket)
            if any(d["slug"] == new["slug"] for d in docs):
                raise PlanDocsError(f"{args.slug} is already in the index")
            write(docs + [new])
            print(f"indexed {new['url']}")
        else:
            item = lookup(docs, args.doc)
            if args.command == "set":
                changes = {k: v for k, v in (("status", args.status), ("title", args.title), ("project", args.project))
                           if v is not None}
                if not changes:
                    raise PlanDocsError("set needs --status, --title, or --project")
                updated = entry(**{**item, **changes})
            else:
                updated = entry(**{**item, args.field: item[args.field] + [args.value]})
            write([updated if d is item else d for d in docs])
            print(f"updated {updated['url']}")
    except PlanDocsError as err:
        sys.exit(f"plan docs: {err}")


if __name__ == "__main__":
    main()
