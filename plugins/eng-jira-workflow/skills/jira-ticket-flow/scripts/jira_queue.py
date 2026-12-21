#!/usr/bin/env python3
"""Check drafted Jira updates, turn them into db writes for the queue page, and render the page.

The queue lives in the queue page's artifact db, which only the owner can read or write.
The page is where every row is decided and finished: the user approves, rejects, edits,
and marks comments posted there, and the page makes the other changes in Jira through
their own Atlassian connector. It posts a comment only when the user's own switch on the
page is on and they click Apply now on a plan that names the post, or to finish a post
a click already started, whatever the switch says by then; otherwise they post it by
hand. Nothing here talks to Jira or to the db: Claude runs the db reads and writes this
script prints.

  jira_queue.py check < drafts.json               refuse drafts the page couldn't finish
  jira_queue.py prepare --db FILE < drafts.json   print the db_write ops that queue them
  jira_queue.py status --db FILE                  open rows, rows to log, and the ops after logging
  jira_queue.py cutoff                            print the time before which logged rows are pruned
  jira_queue.py render --out DIR                  write the page to DIR/index.html, print its render id
  jira_queue.py declaration                       print the page's capability declaration

check, prepare, render, and declaration read the settings (settings.py) and stop if they are missing
or broken; status reads only the db.

The db (one writer per document):
  rows/{n}       Claude. Small index: id, ticket, title, repo, source, moment, plan,
                 created, drafted, draft_version (the drafts/{n} document's db version,
                 so it can be replaced or pruned without reading it), body_hash, logged,
                 and once logged, closed (the decision's "at"), which pruning queries on.
  drafts/{n}     Claude. The body: id, drafted, status_from, status_to, comment,
                 new_ticket, fields, base, flags, others_ticket.
  choices/{n}    The page. The user's decision and the page's progress:
                 {"id", "action": "approve" | "reject" | "applying" | "done" | "failed",
                  "item_updated": the draft's drafted stamp, "at", and optionally
                  "comment" (edited wording), "comment_only", "comment_id", "result",
                  "notes", "reason" (failed), "created_key", "before", and while the page
                  posts a comment, "posting_at" (the first try's time), "claimed_at"
                  (the latest claim's), and "posting_tab" (the tab that claimed it)}.
  meta/next      Claude. {"value": next row number}.
  meta/config    Claude. {"site", "base", "projects": {"PROJ": {"flow": [...]}}, "hash"}. The
                 connector's name is in the page itself (render), so it is set in one place.
  meta/render    The page claims it for its render id, under the db's short lease so two
                 tabs can't both claim it; Claude saves it after a publish. A render id is
                 the render's UTC time, then a hash of the page's code and declaration, so
                 prepare can tell when the live page was built from others.
  meta/prefs     The page. {"post_comments": bool}: the user's switch for posting approved
                 comments. Claude never writes it, and prepare ignores it.

A row's state comes from its decision: none is pending; approve on a comment row is
waiting for the user to post, or for the page to post it on their click; done is posted;
reject, rejected; failed, failed; applying, interrupted (or, with "posting_at", the page
posting it, which waits for nobody, so it is not listed as to post). A decision whose
item_updated isn't the draft's drafted stamp is stale: the draft changed after it, and
the page asks for a new decision.

What the page does in Jira, on the user's clicks only. Before any write it re-reads the
ticket, so the rules hold as of the click: status moves only forward along the project's
flow, never out of Blocked, Canceled, ARCHIVED, or a Done-category status, and someone
else's ticket gets no move or field edit. A field edit is made only while the field still
holds its base (its value when drafted); one already holding the approved value is
skipped; a description Jira returns as HTML (images, mentions, panels) stops the row.
With the switch on, "Approve and post in Jira" (on a pending row) or "Post it for me" (on
an approved one) checks first for the user's own comment (as Mark posted does) and records
it if found. Approve and post saves nothing until Apply now, as with a row that has no
comment: the row stays pending, and its approval, Comment only included, is saved as
Apply now claims the post. Otherwise Apply now claims the post for its tab (the row read
fresh from the server, refused while another tab's claim is under 2 minutes old, the claim
read back), uses a comment another tab or device has already recorded, looks once more,
posts the approved wording as markdown through addOrEditJiraIssueComment, never with a
commentId, and saves the new comment's id before any other change. A retry after the
comment's id was saved uses that id. A retry of a post that did not finish never posts
again when any comment of the user's has appeared on the ticket since the first try; it
asks the user to pick. A comment with an @Name stays by hand, since posted as markdown it
would notify nobody. Mark posted never posts.
Mark posted finds the user's own comment on the ticket: made no earlier than 2 minutes
before the row was queued, sharing at least 80% of the words in the two texts together,
and not already recorded for another row; with several matches the user picks one. For
a new ticket it first searches for one the user created with the same summary since the
day before the row was queued, so a retry never makes a duplicate. It saves "applying"
(with the values it replaces, and a new ticket's key once it has one) before its writes,
and "done" after. It acts only while meta/render holds its render id or an older one, so
a tab left open on an older render can't write to Jira.

Publishing the page: declaration prints its whole declaration, with the settings' connector
as the server. The page calls executeWrite only with createJiraIssueLink, to make a new
ticket's links. prepare's report says "page": "current"; "publish and declare" when the live
page was built from other code, another declaration, or another connector name (a plugin
update or rollback, or a settings change); or "unknown" when the page's files can't be read.
references/queue.md has the steps.

A draft (the JSON Claude pipes in):
  {"ticket": "PROJ-123", "title": "Retry uploads", "repo": "example-api",
   "source": "ticket-flow" | "pr-sync", "moment": "start", "status_from": "To Do",
   "status_to": "In Progress", "comment": "text", "new_ticket": {...},
   "fields": {"labels": ["api"]}, "base": {"description": "live text when drafted"},
   "flags": ["..."], "others_ticket": false, "plan": "path relative to the notes folder, or a plan doc's link"}
A new ticket looks like:
  {"project": "PROJ", "type": "Task", "summary": "...", "description": "...",
   "labels": ["web"], "assignee": {"accountId": "..."}, "parent": "PROJ-1",
   "links": [{"type": "Blocks", "inward": "NEW", "outward": "PROJ-140", "wording": "blocks"}]}
with "ticket": "NEW-1" (any NEW-n label) on its row. "NEW" in a link is the ticket
being created; the other end is a ticket that exists or another row's NEW-n, which
the page uses once that row is done.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import itertools
import json
import re
import sys
from pathlib import Path

from settings import TICKET_KEY, is_text, load_or_exit as load_settings

ASSETS = Path(__file__).resolve().parent.parent / "assets"  # page script and styles; logos from signatry-brand-core
KEEP_CLOSED_DAYS = 30
BATCH = 50  # db_write takes at most 50 ops a call
PAGE_FIELDS = ("description", "summary", "labels", "assignee")  # the field edits the page makes
ROW_KEYS = ("ticket", "title", "repo", "source", "moment", "plan")  # a draft's rows/{n} index
BODY_KEYS = ("status_from", "status_to", "comment", "new_ticket", "fields", "base", "flags", "others_ticket")  # drafts/{n}
DRAFT_KEYS = set(ROW_KEYS + BODY_KEYS)
NEW_TICKET_KEYS = {"project", "type", "summary", "description", "labels", "assignee", "parent", "links"}
OPEN_ACTIONS = ("approve", "applying")  # decided but not finished: the row is kept, never redrafted
CLOSED_ACTIONS = ("done", "reject", "failed")
NEW_KEY = re.compile(r"NEW-\d+")
# Jira returns a body as HTML when it holds media, mentions, panels, and the like; the
# page can't edit those without dropping them. Same test as isRich() in queue_page.js.
RICH = re.compile(r"</?(p|div|span|a|img|table|ul|ol|li|h[1-6]|br|pre|code|strong|em)\b[^>]*>", re.I)


class Refused(Exception):
    """A draft the page couldn't finish; the message says why."""


class QueueError(Exception):
    """Input or files this script can't use; main() ends with the message, no traceback."""


def now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def page_config(config: dict) -> dict:
    """What the page needs from the settings, with a hash so prepare rewrites it only on change."""
    site = config.get("jira_site") or ""
    projects = {key: {"flow": list(p.get("flow") or [])} for key, p in (config.get("projects") or {}).items()}
    body = {"site": site, "base": f"https://{site}/browse/" if site else "", "projects": projects}
    body["hash"] = body_hash(body)
    return body


def account_id(value: object) -> str | None:
    """An assignee as drafted ({"accountId": ...} or {"id": ...}), or None if it isn't one."""
    if isinstance(value, dict):
        found = value.get("accountId") or value.get("id")
        return found if isinstance(found, str) and found else None
    return None


def check_fields(draft: dict) -> None:
    fields, base = draft.get("fields"), draft.get("base") or {}
    if not isinstance(fields, dict) or not fields or not isinstance(base, dict):
        raise Refused("fields must be a non-empty object and base an object")
    for name, value in fields.items():
        if name not in PAGE_FIELDS:
            raise Refused(f"the page can't edit {name}; only {', '.join(PAGE_FIELDS)}. Give the user the change to make in Jira by hand")
        if name == "labels":
            if not (isinstance(value, list) and value and all(is_text(x) for x in value)):
                raise Refused("labels must be a non-empty list of names (the page only adds labels)")
            continue
        if name not in base:
            raise Refused(f"{name} needs its live value in base, as getJiraIssue returns it now")
        if name == "assignee":
            if not account_id(value) or not (base[name] is None or account_id(base[name])):
                raise Refused('assignee and its base must be {"accountId": "..."} (base may be null)')
            continue
        if not is_text(value) or not isinstance(base[name], str):
            raise Refused(f"{name} and its base must be text")
        if RICH.search(base[name]):
            raise Refused(f"the ticket's {name} has rich content (images, mentions, or panels) that the edit would drop. "
                          "Give the user the change to make in Jira by hand")


def check_new_ticket(draft: dict, config: dict) -> None:
    ticket = draft["new_ticket"]
    if not NEW_KEY.fullmatch(draft["ticket"]):
        raise Refused('a new ticket row needs "ticket": "NEW-n"')
    if draft.get("comment") or draft.get("status_to") or draft.get("fields"):
        raise Refused("a new ticket row carries no comment, status move, or field edits; queue those as their own rows once it exists")
    if not isinstance(ticket, dict) or not set(ticket) <= NEW_TICKET_KEYS:
        raise Refused(f"new_ticket takes only {', '.join(sorted(NEW_TICKET_KEYS))}")
    if ticket.get("project") not in (config.get("projects") or {}):
        raise Refused(f"new_ticket project {ticket.get('project')!r} isn't in the settings")
    for key in ("type", "summary", "description"):
        if not is_text(ticket.get(key)):
            raise Refused(f"new_ticket needs {key}")
    if RICH.search(ticket["description"]):
        raise Refused("new_ticket description must be plain text or Markdown, not HTML")
    labels = ticket.get("labels", [])
    if not (isinstance(labels, list) and all(is_text(x) for x in labels)):
        raise Refused("new_ticket labels must be a list of names")
    if "assignee" in ticket and not account_id(ticket["assignee"]):
        raise Refused('new_ticket assignee must be {"accountId": "..."}')
    if "parent" in ticket and not TICKET_KEY.fullmatch(str(ticket["parent"])):
        raise Refused("new_ticket parent must be a ticket key")
    links = ticket.get("links", [])
    if not isinstance(links, list):
        raise Refused("new_ticket links must be a list")
    for link in links:
        if not (isinstance(link, dict) and {"type", "inward", "outward"} <= set(link) <= {"type", "inward", "outward", "wording"}
                and is_text(link["type"]) and isinstance(link.get("wording", ""), str)):
            raise Refused('each link is {"type", "inward", "outward", "wording"}')
        ends = [str(link["inward"]), str(link["outward"])]
        other = [e for e in ends if e != "NEW"]
        if len(other) != 1 or not (TICKET_KEY.fullmatch(other[0]) or NEW_KEY.fullmatch(other[0])) or other[0] == draft["ticket"]:
            raise Refused('one end of each link is "NEW" (this ticket); the other is a ticket key or another row\'s NEW-n')


def check(draft: dict, config: dict) -> dict:
    """The draft, normalised, if the page can finish it; otherwise raise Refused with the reason."""
    if not isinstance(draft, dict):
        raise Refused("a draft is a JSON object")
    unknown = set(draft) - DRAFT_KEYS
    if unknown:
        raise Refused(f"unknown keys: {', '.join(sorted(unknown))}")
    if not is_text(draft.get("ticket")):
        raise Refused("a draft needs a ticket")
    if not any(draft.get(k) for k in ("comment", "status_to", "new_ticket", "fields")):
        raise Refused("a draft needs a comment, status_to, new_ticket, or fields")
    for key in ("title", "repo", "source", "moment", "status_from", "status_to", "comment", "plan"):
        if draft.get(key) is not None and not isinstance(draft[key], str):
            raise Refused(f"{key} must be text")
    flags = draft.get("flags") or []
    if not (isinstance(flags, list) and all(is_text(f) for f in flags)):
        raise Refused("flags must be a list of sentences")
    if draft.get("new_ticket"):
        check_new_ticket(draft, config)
    else:
        match = TICKET_KEY.fullmatch(draft["ticket"])
        if not match:
            raise Refused(f"{draft['ticket']!r} isn't a ticket key")
        if draft.get("status_to") or draft.get("fields"):
            project = (config.get("projects") or {}).get(match.group(1))
            if not project:
                raise Refused(f"{match.group(1)} isn't in the settings, so only a comment can be queued on {draft['ticket']}")
            if draft.get("others_ticket"):
                raise Refused(f"{draft['ticket']} is someone else's ticket: queue the comment alone")
            if draft.get("status_to") and draft["status_to"] not in (project.get("flow") or []):
                raise Refused(f"{draft['status_to']} isn't in {match.group(1)}'s flow. Give the user the move to make in Jira by hand")
        if draft.get("fields"):
            check_fields(draft)
    return {"ticket": draft["ticket"].strip(), "title": draft.get("title") or "", "repo": draft.get("repo") or "",
            "source": draft.get("source") or "", "moment": draft.get("moment") or "",
            "status_from": draft.get("status_from") or None, "status_to": draft.get("status_to") or None,
            "comment": (draft.get("comment") or "").strip(), "new_ticket": draft.get("new_ticket") or None,
            "fields": draft.get("fields") or None,
            "base": {k: v for k, v in (draft.get("base") or {}).items() if k in (draft.get("fields") or {})} or None,
            "flags": flags, "others_ticket": bool(draft.get("others_ticket")), "plan": draft.get("plan") or ""}


def check_all(drafts: list, config: dict) -> tuple[list[dict], list[str]]:
    checked, refusals = [], []
    for n, draft in enumerate(drafts, 1):
        try:
            checked.append(check(draft, config))
        except Refused as err:
            label = draft.get("ticket") if isinstance(draft, dict) else None
            refusals.append(f"draft {n} ({label or 'no ticket'}): {err}")
    return checked, refusals


def read_db(path: Path) -> dict:
    """The db reads Claude saved: {"rows": [...], "choices": [...], "meta": [...]}, each a list of
    documents as db_list or db_query gives them ({"id", "data", "version", ...}). A missing key is
    an empty collection."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise QueueError(f"could not read the db reads from {path}: {err}") from None
    if not isinstance(raw, dict):
        raise QueueError(f"{path} must hold a JSON object of collections")
    out = {}
    for name in ("rows", "choices", "meta"):
        docs = {}
        for doc in raw.get(name) or []:
            if isinstance(doc, dict) and "id" in doc and isinstance(doc.get("data"), dict):
                docs[str(doc["id"])] = {"data": doc["data"], "version": doc.get("version")}
        out[name] = docs
    return out


def decision_for(db: dict, row: dict) -> dict | None:
    """The row's decision if it is for the row's current draft; a stale one counts as none."""
    found = db["choices"].get(str(row["id"]))
    if not found or found["data"].get("item_updated") != row.get("drafted"):
        return None
    return found["data"]


def write(op: str, path: str, data: dict | None = None, version: int | None = None) -> dict:
    out = {"op": op, "path": path}
    if data is not None:
        out["data"] = data
    if version is not None:
        out["ifVersion"] = version
    return out


def prepare(db: dict, drafts: list[dict], config: dict) -> tuple[list[dict], dict]:
    """The db_write ops that queue the checked drafts, and a report. A pending row with the
    same ticket, source, and moment is replaced in place and keeps its number; one the user has
    approved (or the page is applying) is left alone; a closed one gets a new row."""
    ops, report = [], {"queued": [], "replaced": [], "unchanged": [], "kept_decided": []}
    stamp = now()
    nxt = db["meta"].get("next")
    number = int(nxt["data"]["value"]) if nxt else 1 + max((int(i) for i in db["rows"]), default=0)
    for draft in drafts:
        key = (draft["ticket"], draft["source"], draft["moment"])
        pending = None
        for doc in db["rows"].values():
            row = doc["data"]
            if (row.get("ticket"), row.get("source"), row.get("moment")) != key or row.get("logged"):
                continue
            decision = decision_for(db, row)
            if decision is None or decision.get("action") in OPEN_ACTIONS:
                pending = (doc, decision)
        body = {k: draft[k] for k in BODY_KEYS}
        index = {k: draft[k] for k in ROW_KEYS}
        if pending:
            doc, decision = pending
            row = doc["data"]
            if decision is not None:
                report["kept_decided"].append(row["id"])
                continue
            if row.get("body_hash") == body_hash(body) and all(row.get(k) == v for k, v in index.items()):
                report["unchanged"].append(row["id"])
                continue
            version = int(row.get("draft_version") or 1)
            new_row = {**row, **index, "drafted": stamp, "draft_version": version + 1, "body_hash": body_hash(body)}
            ops.append(write("set", f"rows/{row['id']}", new_row, doc["version"]))
            ops.append(write("set", f"drafts/{row['id']}", {"id": row["id"], "drafted": stamp, **body}, version))
            report["replaced"].append(row["id"])
            continue
        row = {"id": number, **index, "created": stamp, "drafted": stamp, "draft_version": 1,
               "body_hash": body_hash(body), "logged": False}
        ops.append(write("set", f"rows/{number}", row))
        ops.append(write("set", f"drafts/{number}", {"id": number, "drafted": stamp, **body}))
        report["queued"].append(number)
        number += 1
    if report["queued"]:
        # First, so it lands in the first db_write call: a run cut short after it leaves a gap in
        # the numbers, never a number a later run takes again and can't write.
        ops.insert(0, write("set", "meta/next", {"value": number}, nxt["version"] if nxt else None))
    wanted = page_config(config)
    live = db["meta"].get("config")
    if not live or live["data"].get("hash") != wanted["hash"]:
        ops.append(write("set", "meta/config", wanted, live["version"] if live else None))
    return ops, report


def body_hash(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]


def age_days(stamp: str) -> float:
    when = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    return (dt.datetime.now(dt.timezone.utc) - when).total_seconds() / 86400


def utc_stamp(when: dt.datetime) -> str:
    """A time as the page writes one (toISOString), so stamps compare as strings in a db query."""
    return when.astimezone(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def cutoff() -> str:
    return utc_stamp(dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=KEEP_CLOSED_DAYS))


def status(db: dict) -> dict:
    """Open rows, finished rows not yet logged in their plan, and the ops to run after logging
    (mark them logged, with when they closed) and to prune logged rows closed more than
    KEEP_CLOSED_DAYS ago. db holds the unlogged rows, the logged ones past the cutoff, and
    whichever of their choices were read."""
    report = {"open": [], "to_log": [], "log_ops": [], "prune_ops": []}
    for key, doc in sorted(db["rows"].items(), key=lambda kv: int(kv[0])):
        row = doc["data"]
        found = db["choices"].get(key)
        if row.get("logged"):
            # Recorded already: never open again. Pruned once closed long enough; a choice
            # that wasn't read is left, since deleting it needs its version.
            if row.get("closed") and age_days(row["closed"]) > KEEP_CLOSED_DAYS:
                report["prune_ops"].append(write("delete", f"rows/{key}", None, doc["version"]))
                report["prune_ops"].append(write("delete", f"drafts/{key}", None, int(row.get("draft_version") or 1)))
                if found:
                    report["prune_ops"].append(write("delete", f"choices/{key}", None, found["version"]))
            continue
        # A choice with no action is what a lease left behind, not a decision.
        decision = found["data"] if found and found["data"].get("action") else None
        stale = bool(decision) and decision.get("item_updated") != row.get("drafted")
        action = None if stale or decision is None else decision.get("action")
        line = {"id": row["id"], "ticket": row.get("ticket"), "title": row.get("title"),
                "source": row.get("source"), "moment": row.get("moment"), "plan": row.get("plan")}
        if action not in CLOSED_ACTIONS:
            line["state"] = "decide again" if stale else {"approve": "approved", "applying": "interrupted"}.get(action, "pending")
            report["open"].append(line)
            continue
        line.update(outcome={"done": "posted", "reject": "rejected", "failed": "failed"}[action],
                    at=decision.get("at"), result=decision.get("result", ""), notes=decision.get("notes", []),
                    reason=decision.get("reason", ""), comment=decision.get("comment"),
                    created_key=decision.get("created_key"))
        report["to_log"].append(line)
        closed = decision.get("at") or utc_stamp(dt.datetime.now(dt.timezone.utc))
        report["log_ops"].append(write("update", f"rows/{key}", {"logged": True, "closed": closed}, doc["version"]))
    return report


def batches(ops: list[dict]) -> list[list[dict]]:
    """The ops as db_write calls of at most BATCH. One row's ops (rows/{n}, drafts/{n}, choices/{n},
    always next to each other) never span two calls, so a call refused or never sent can't leave
    half a row: a row without its draft, or a draft whose row was pruned."""
    calls, current = [], []
    for _, group in itertools.groupby(ops, key=lambda op: op["path"] if op["path"].startswith("meta/") else op["path"].split("/", 1)[1]):
        group = list(group)
        if current and len(current) + len(group) > BATCH:
            calls.append(current)
            current = []
        current += group
    if current:
        calls.append(current)
    return calls


def logo_html() -> str:
    """The Signatry wordmark, unaltered: the colour SVG on light, the white PNG on dark."""
    try:
        light = base64.b64encode((ASSETS / "logo_color_2C.svg").read_bytes()).decode()
        dark = base64.b64encode((ASSETS / "logo_white_1C.png").read_bytes()).decode()
    except OSError:
        print(f"warning: logo files missing from {ASSETS}; rendering without the logo", file=sys.stderr)
        return ""
    return (f'<img class="logo logo-light" alt="The Signatry" src="data:image/svg+xml;base64,{light}">'
            f'<img class="logo logo-dark" alt="The Signatry" src="data:image/png;base64,{dark}">')


def page_asset(name: str) -> str:
    """The page's script or styles from the assets folder, inlined into the page as they are."""
    try:
        text = (ASSETS / name).read_text(encoding="utf-8")
    except OSError as err:
        raise QueueError(f"cannot render the queue page: {err}") from None
    closing = "</script" if name.endswith(".js") else "</style"
    if closing in text.lower():
        raise QueueError(f"cannot render the queue page: {name} holds {closing}, which would end its element early")
    return text


def render(render_id: str, server: str) -> str:
    """The page shell. Rows come from the db at view time, so this changes only with the page's code
    or the connector's name, which the page needs before meta/config loads."""
    data = json.dumps({"render_id": render_id, "server": server}).replace("<", "\\u003c")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Jira update queue</title>
<meta name="claude:search" content="A review queue of drafted Jira ticket updates: comments, status moves, field edits, and new tickets, each numbered. Every draft is decided and finished on this page: approve, reject, or edit it, copy an approved comment and mark it posted, or with the page's switch on let the page post it, and the page checks the comment is on the ticket and makes the row's status move, field edits, or new ticket in Jira after you confirm. Approved comments waiting to be posted come first, then pending drafts in full text, then a log. A plain work list in The Signatry's colours and type under its wordmark, like a change review board.">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Lora:wght@400&family=Mulish:wght@400;600;700&display=swap" rel="stylesheet">
<style>
{page_asset("queue_page.css")}</style></head><body>
<main class="band">
<header class="brand">{logo_html()}</header>
<h1>Jira update queue</h1>
<p class="sub">Every draft is decided and finished here. Approve, reject, or edit it. Approved comments are posted in Jira by hand: copy one, post it, then click Mark posted, and the page checks it is on the ticket and makes the row's other changes after you confirm. With "Post approved comments for me" on, the page posts the comment itself when you click Apply now, under your account. Rows with no comment are approved and applied in one step. New drafts appear here as Claude queues them.</p>
<nav class="counts" aria-label="Queue sections">
  <button class="tile" id="go-post"><b id="n-post">0</b>to post</button>
  <button class="tile" id="go-review"><b id="n-pending">0</b>pending</button>
  <button class="tile" id="go-flagged"><b id="n-flagged">0</b>flagged</button>
  <button class="tile" id="go-closed"><b id="n-closed">0</b>closed</button>
</nav>
<div class="bar"><p id="dbnote" aria-live="polite">Loading the queue.</p><label class="switch"><input type="checkbox" id="post-switch" disabled> Post approved comments for me</label><button id="approve-all" hidden>Approve all unflagged</button></div>
<div class="notice" id="done-note" role="status" hidden></div>
<h2 id="h-post">Waiting for you to post in Jira</h2>
<div id="to-post"></div>
<p class="empty" id="post-empty">No approved comments are waiting to be posted.</p>
<h2 id="h-review">Waiting for review</h2>
<div id="review"></div>
<p class="empty" id="review-empty">Nothing is waiting for review. New drafts appear here when Claude queues them.</p>
<h2 id="h-log">Posted, rejected, or failed</h2>
<div class="scroll"><table>
<thead><tr><th>#</th><th>Ticket</th><th>Change</th><th>State</th><th>Date</th><th>Result</th></tr></thead>
<tbody id="log"><tr id="log-empty"><td colspan="6">Nothing posted, rejected, or failed yet.</td></tr></tbody></table></div>
</main>
<script type="application/json" id="page-data">{data}</script>
<script>{page_asset("queue_page.js")}</script>
</body></html>
"""


PAGE_TOOLS = ("atlassianUserInfo", "getJiraIssue", "listJiraIssueComments", "transitionJiraIssue", "editJiraIssue",
              "createJiraIssue", "searchJiraIssuesUsingJql", "executeWrite", "addOrEditJiraIssueComment")


def declaration(server: str) -> dict:
    """The page's whole capability declaration: owner-only db collections and the connector tools it calls."""
    rules = [{"path": name, "read": "owner", "write": "owner"} for name in ("rows", "drafts", "choices", "meta")]
    return {"db": {"rules": rules}, "mcp": {"servers": [{"server": server, "tools": list(PAGE_TOOLS)}]}}


def page_hash(server: str) -> str:
    """Names the page's code and declaration; the end of every render id. Raises QueueError if the page's files are missing."""
    body = render("", server) + json.dumps(declaration(server), sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()[:12]


def page_state(db: dict, server: str) -> str:
    """Whether the live page (its render id in meta/render) was built from this code and declaration."""
    try:
        want = page_hash(server)
    except QueueError:
        return "unknown"
    live = str((db["meta"].get("render") or {"data": {}})["data"].get("id") or "")
    return "current" if live.endswith("-" + want) else "publish and declare"


def read_drafts() -> list:
    try:
        drafts = json.load(sys.stdin)
    except ValueError as err:
        raise QueueError(f"could not read the drafts from stdin: {err}") from None
    return drafts if isinstance(drafts, list) else [drafts]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    prep = sub.add_parser("prepare")
    prep.add_argument("--db", required=True, type=Path,
                      help='JSON {"rows": [...], "choices": [...], "meta": [...]}: the rows not yet logged, '
                           "their choices, and db_list of meta")
    stat = sub.add_parser("status")
    stat.add_argument("--db", required=True, type=Path,
                      help='JSON {"rows": [...], "choices": [...]}: the rows not yet logged, the logged rows '
                           "closed before the cutoff, and their choices")
    sub.add_parser("cutoff")
    page = sub.add_parser("render")
    page.add_argument("--out", required=True, type=Path,
                      help="folder for index.html; outside ~/.claude, which publish_files refuses")
    sub.add_parser("declaration")
    args = parser.parse_args()

    config = load_settings() if args.command not in ("status", "cutoff") else {}
    try:
        run(args, config)
    except QueueError as err:
        sys.exit(str(err))


def run(args: argparse.Namespace, config: dict) -> None:
    if args.command in ("check", "prepare"):
        checked, refusals = check_all(read_drafts(), config)
        if refusals:
            print("The page couldn't finish these drafts; reshape them and run again:", file=sys.stderr)
            print("\n".join(refusals), file=sys.stderr)
            sys.exit(1)
        if args.command == "check":
            print(f"ok: {len(checked)} draft{'s' if len(checked) != 1 else ''}")
            return
        db = read_db(args.db.expanduser())
        ops, report = prepare(db, checked, config)
        report["page"] = page_state(db, config["connector"])
        print(json.dumps({"report": report, "db_write_calls": batches(ops)}, indent=2))
    elif args.command == "status":
        report = status(read_db(args.db.expanduser()))
        report["log_ops"], report["prune_ops"] = batches(report["log_ops"]), batches(report["prune_ops"])
        print(json.dumps(report, indent=2))
    elif args.command == "render":
        out = args.out.expanduser() / "index.html"
        out.parent.mkdir(parents=True, exist_ok=True)
        # Sorts by time (see current() in queue_page.js); the hash lets prepare spot a page built from other code.
        render_id = f"{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%S%f}-{page_hash(config['connector'])}"
        out.write_text(render(render_id, config["connector"]), encoding="utf-8")
        print(out)
        print("render id:", render_id)
    elif args.command == "cutoff":
        print(cutoff())
    elif args.command == "declaration":
        print(json.dumps(declaration(config["connector"]), indent=2))


if __name__ == "__main__":
    main()
