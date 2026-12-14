#!/usr/bin/env python3
"""Keep the queue of drafted Jira updates and render it as the review page.

The queue lives in ~/.claude/state/jira-ticket-flow/queue.json. Nothing here
talks to Jira. The user posts approved comments by hand. The other changes (new
ticket, field edits, transition) are made by the page itself on the user's Apply
click when auto_spec() allows the row, and otherwise by Claude. Links are always
Claude's: the page isn't granted a tool that makes them.

  jira_queue.py add < items.json        add or replace drafts (JSON list on stdin)
  jira_queue.py list [--state pending]  numbered preview for the chat
  jira_queue.py show ID                 print one item's comment as plain text (pipe to pbcopy)
  jira_queue.py set ID [ID ...] --state approved|posted|rejected|failed|pending
                [--result TEXT] [--comment-file PATH] [--comment-only]
  jira_queue.py render --out DIR        write the page to DIR/index.html and print its render id
  jira_queue.py apply --in FILE         apply decisions the user made on the page

States: pending (waiting for review), approved (comment text approved, waiting for
the user to post it in Jira), then posted, rejected, or failed.

The page writes each decision to its artifact db as decisions/{id}:
  {"id": 12, "action": "approve" | "reject" | "posted" | "applying" | "done",
   "comment": "edited text" (optional), "item_updated": the item's draft stamp (see
   draft_stamp) when the page rendered it, "result" and "notes" (done only)}
"applying" and "done" come from the page's own Jira calls, which it makes only for
rows auto_spec() allows: no flags; a real ticket in a configured project, or a new
ticket without links in the strict shape below; field edits only to description, summary, labels,
or assignee, each but labels with its base; a status move along the project's flow.
With the viewer's own Atlassian connector it verifies a posted comment, creates the
new ticket, applies the field edits, and makes the forward move. It never posts a
comment or makes a link. It saves "applying" (with the replaced values, and a new
ticket's key once it has one) before and during its writes, and "done" after. It acts only while db
meta/render holds this page's render id, so a tab left open on an older render
cannot write to Jira. Claude saves the id after every publish, and the page claims the
slot when it opens and finds an older id there.
`apply` reads those documents (db_list output, one JSON object per line) and applies
the ones that still fit the queue. It never approves edited wording or acts on Jira:
it reports those for Claude to check and carry out.

Before it writes, the page re-reads the ticket. The forward-only and someone-else's-ticket
rules are checked by status and assignee as of the click, and a description Jira returns
as HTML (images, mentions, panels) stops the row for Claude. For a new ticket it first
searches for one the viewer already created with the same summary, so a retry never makes
a duplicate. On Mark
posted it finds the viewer's own comment on the ticket: made no earlier than 2 minutes
before the row was queued, sharing at least 80% of the words in the two texts together,
and not already recorded for another row. A pending row with a
comment is acted on only after Approve on the page has moved it to "Waiting for you to
post" and the viewer clicks Mark posted there.

Remaking the queue page, if its artifact is gone: publish the rendered page as a new
artifact titled "Jira update queue", save its slug and url to artifact.json in the state
folder, then declare_capabilities with the whole declaration (read_declaration first, and
never send the mcp part alone, or the db rules go), with the settings' connector as server:
  {"db": {"rules": [{"path": "decisions", "read": "owner", "write": "owner"},
                    {"path": "meta", "read": "owner", "write": "owner"}]},
   "mcp": {"servers": [{"server": "Atlassian MCP", "tools": ["atlassianUserInfo",
     "getJiraIssue", "listJiraIssueComments", "transitionJiraIssue", "editJiraIssue",
     "createJiraIssue", "searchJiraIssuesUsingJql"]}]}}
Leave out executeWrite: it would let the page make any write, comments included. A page
declared before links moved to Claude still has it: publish the new page first, then
declare again without it. Without the declaration the page hides its buttons, and
approvals happen in chat only. Then save the render id.

An item:
  {"ticket": "PROJ-123", "title": "Freshness check", "repo": "example-api",
   "source": "ticket-flow" | "pr-sync", "moment": "start", "status_from": "To Do",
   "status_to": "In Progress", "comment": "text", "new_ticket": {...},
   "fields": {"labels": ["api"]}, "base": {"description": "live text when drafted"},
   "flags": ["..."], "plan": "the plan note the row belongs to"}
"base" holds each edited field's live value when Claude drafted the row (labels need
none: the page only adds labels). The page applies an edit only while the live value
still equals its base, skips one that already equals the approved value, and leaves
the row to Claude otherwise. A new ticket is drafted in this shape:
  {"project": "PROJ", "type": "Task", "summary": "...", "description": "...",
   "labels": ["web"], "assignee": {"accountId": "..."}, "parent": "PROJ-1",
   "links": [{"type": "Blocks", "inward": "NEW", "outward": "PROJ-140", "wording": "blocks"}]}
where "NEW" is the ticket being created, "type" is the link type's name, and the
inward ticket is the one the wording starts from ("NEW blocks PROJ-140"). The page
creates a new ticket itself only when "links" is empty; one with links goes to Claude
whole, so the ticket and its links are made together.
A pending item with the same ticket, source, and moment is replaced in place and
keeps its number, so re-running a preview never duplicates rows. An approved item
with that key is left as it is, so a comment waiting to be posted is never drafted twice.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import html
import json
import re
import secrets
import sys
from pathlib import Path

from settings import SETTINGS, load_or_exit as load_settings

STATE_DIR = SETTINGS.parent
QUEUE = STATE_DIR / "queue.json"
ASSETS = Path(__file__).resolve().parent.parent / "assets"  # page script and styles; logos from signatry-brand-core
STATES = ("pending", "approved", "posted", "rejected", "failed")
OPEN_STATES = ("pending", "approved")
KEEP_CLOSED_DAYS = 30
SHOW_CLOSED_DAYS = 14
ITEM_FIELDS = ("ticket", "title", "repo", "source", "moment", "status_from", "status_to",
               "comment", "new_ticket", "fields", "base", "flags", "plan")
PAGE_FIELDS = ("description", "summary", "labels", "assignee")  # field edits the page applies itself
NEW_TICKET_KEYS = {"project", "type", "summary", "description", "labels", "assignee", "parent", "links"}
TICKET_KEY = re.compile(r"^([A-Z][A-Z0-9]*)-\d+$")
COMMENT_ID = re.compile(r"focusedCommentId=(\d+)")
# Printed to stderr by set, show, and render, which every session runs, so a session working
# from older skill text still sees it.
PICKUP_REMINDER = ("Reminder: pick up the queue page's decisions first (jira-ticket-flow queue step 0). "
                   "The user may already have approved, posted, or finished these rows on the page; "
                   "a row the page shows as posted needs no post. Publish only a page rendered after "
                   "the last publish, and save its render id to meta/render.")
ALREADY = {"approve": "approved", "reject": "rejected", "posted": "posted", "done": "posted"}  # skip these quietly
ALLOWED_FROM = {"approve": ("pending", "approved"), "reject": ("pending", "approved"), "posted": ("approved",),
                "applying": ("pending", "approved"), "done": ("pending", "approved")}  # page action: item states it fits
# A "done" or "applying" on a row still in the queue is taken from any state, before these
# are checked (the page may have changed Jira); their entries above mark them as known actions.


class QueueError(Exception):
    """A request the queue can't carry out, such as an unknown id or an unreadable input;
    main prints its message and exits."""


def now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def age_days(stamp: str) -> float:
    return (dt.datetime.now().astimezone() - dt.datetime.fromisoformat(stamp)).total_seconds() / 86400


def load() -> dict:
    if not QUEUE.exists():
        return {"next_id": 1, "items": []}
    queue = json.loads(QUEUE.read_text(encoding="utf-8"))
    for item in queue["items"]:
        item.setdefault("drafted", item["updated"])  # rows the personal copy queued before the draft stamp
    return queue


def save(queue: dict) -> None:
    queue["items"] = [i for i in queue["items"]
                      if i["state"] in OPEN_STATES or age_days(i["updated"]) <= KEEP_CLOSED_DAYS]
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = QUEUE.with_suffix(".tmp")
    tmp.write_text(json.dumps(queue, indent=2) + "\n", encoding="utf-8")
    tmp.replace(QUEUE)


def add(queue: dict, drafts: list[dict]) -> tuple[list[int], list[int]]:
    """Return the ids added or replaced, and the ids skipped because they are already approved.
    Raises QueueError on a draft with nothing to do, before anything is saved."""
    ids, kept = [], []
    for draft in drafts:
        if not draft.get("ticket") or not any(draft.get(k) for k in ("comment", "status_to", "new_ticket", "fields")):
            raise QueueError(f"draft needs a ticket and a comment, status_to, new_ticket, or fields: {draft}")
        fields = {k: draft.get(k) for k in ITEM_FIELDS}
        fields["flags"] = fields["flags"] or []
        key = (fields["ticket"], fields["source"], fields["moment"])
        match = next((i for i in queue["items"] if i["state"] in OPEN_STATES
                      and (i["ticket"], i["source"], i["moment"]) == key), None)
        if match and match["state"] == "approved":
            kept.append(match["id"])
            continue
        if match:
            if any(match.get(k) != v for k, v in fields.items()):  # the same draft again changes nothing
                stamp = now()
                match.update(fields, updated=stamp, drafted=stamp)
            ids.append(match["id"])
            continue
        stamp = now()
        item = {"id": queue["next_id"], **fields, "state": "pending",
                "created": stamp, "updated": stamp, "drafted": stamp, "result": ""}
        queue["next_id"] += 1
        queue["items"].append(item)
        ids.append(item["id"])
    return ids, kept


def set_state(queue: dict, ids: list[int], state: str, result: str, comment: str | None,
              comment_only: bool = False) -> None:
    """Raises QueueError on an unknown id, or --comment-file with several ids, before anything changes."""
    found = {i["id"]: i for i in queue["items"]}
    missing = [n for n in ids if n not in found]
    if missing:
        raise QueueError(f"no queue items numbered {missing}")
    if comment is not None and len(ids) != 1:
        raise QueueError("--comment-file applies to one item at a time")
    for n in ids:
        stamp = now()
        found[n].update(state=state, result=result or found[n]["result"], updated=stamp)
        if comment is not None:
            found[n].update(comment=comment, drafted=stamp)
        if comment_only:
            found[n].update(status_from=None, status_to=None, fields=None, drafted=stamp)


def read_decisions(path: Path) -> list:
    """Read db_list output: one JSON object per line, each with the document's data under "data"."""
    try:
        text = path.read_text(encoding="utf-8").strip()
        records = json.loads(text) if text.startswith("[") else [json.loads(line) for line in text.splitlines() if line.strip()]
    except (OSError, ValueError) as err:  # ValueError covers bad JSON and bytes that aren't UTF-8
        raise QueueError(f"could not read decisions from {path}: {err}") from None
    return [r.get("data") if isinstance(r, dict) and "data" in r else r for r in records]


def draft_stamp(item: dict) -> str:
    """When the row's draft last changed. Page decisions carry it as item_updated, so a
    state change (approved, posted) never turns a decision stale; a new draft does.
    Items queued before "drafted" existed (the personal copy's queue.json) fall back to "updated"."""
    return item.get("drafted") or item["updated"]


def stale_reason(item: dict | None, decision: dict) -> str:
    if item is None:
        return "no such item in the queue"
    if decision.get("item_updated") != draft_stamp(item):
        return "the draft changed after this decision"
    if decision["action"] == "posted" and decision.get("approved") is True and item["state"] == "pending" \
            and item.get("comment"):
        return ""  # approved on the page and posted without Claude in between
    if item["state"] not in ALLOWED_FROM[decision["action"]]:
        return f"item is {item['state']}"
    return ""


def new_wording(item: dict, comment: str | None) -> bool:
    """Whether a page approval carries wording other than the row's comment."""
    return comment is not None and comment.strip() != (item.get("comment") or "").strip()


def done_notes(item: dict, decision: dict) -> list[str]:
    """What to check on a row the page applied in Jira after Claude closed or redrafted it.
    Read before the row is recorded as posted."""
    found = []
    if item["state"] == "failed":
        found.append(f"Claude had marked this row failed ({item['result']}), then the page applied it in Jira")
    elif item["state"] == "rejected":
        found.append("this row was rejected, but the page applied it in Jira; undo it there if that wasn't meant")
    if decision.get("item_updated") != draft_stamp(item):
        found.append("the draft changed after the page applied it in Jira; check the row")
    return found


def interrupted_entry(n: int, item: dict, key: object) -> dict:
    """An interrupted row as step 0 reports it. A ticket key the page sent stays created_key only
    when it is in the row's new-ticket project. Any other ticket key (perhaps from before a
    redraft) comes back as unverified_key, and anything that isn't a ticket key is dropped
    unrepeated; both carry a note, so Claude checks Jira before creating anything."""
    entry = {"id": n}
    if key is None or key == "":
        return entry
    match = TICKET_KEY.match(key) if isinstance(key, str) else None
    if not match:
        entry["note"] = "the page sent something that isn't a ticket key; check Jira for a ticket it made"
        return entry
    new_ticket = item.get("new_ticket")
    if isinstance(new_ticket, dict) and match.group(1) == new_ticket.get("project"):
        entry["created_key"] = key
    else:
        entry["unverified_key"] = key
        entry["note"] = f"{key} is not in this row's new-ticket project; check it in Jira before using it"
    return entry


def apply_decisions(queue: dict, decisions: list) -> dict:
    """Apply page decisions that still fit the queue. Edited wording, rows with no
    comment, and "posted" claims are only reported: Claude checks and carries them out.
    "done" means the page verified and applied the row in Jira itself: it is recorded
    as posted, even when Claude rejected, failed, or redrafted the row meanwhile, with a
    note saying which. "applying" means the page started and did not finish: reported only,
    with the key of any ticket it had created, whatever happened to the row meanwhile."""
    report = {"applied": [], "edited": [], "ready": [], "claimed_posted": [], "done": [],
              "interrupted": [], "stale": []}
    items = {i["id"]: i for i in queue["items"]}
    for decision in decisions:
        if not isinstance(decision, dict):
            report["stale"].append({"id": None, "reason": "malformed decision"})
            continue
        n, action, comment = decision.get("id"), decision.get("action"), decision.get("comment")
        result, notes = decision.get("result", ""), decision.get("notes", [])
        if type(n) is not int or action not in ALLOWED_FROM or \
                not (comment is None or isinstance(comment, str)) or not isinstance(result, str) or \
                not (isinstance(notes, list) and all(isinstance(x, str) for x in notes)):
            report["stale"].append({"id": n if type(n) is int else None, "reason": "malformed decision"})
            continue
        item = items.get(n)
        if item is not None and item["state"] == ALREADY.get(action) and not (action == "approve" and new_wording(item, comment)):
            continue  # already true, recorded by Claude or an earlier pickup
        if action == "done" and item is not None:
            # The page changed Jira: record what Jira now holds, whatever happened to the row meanwhile.
            report["done"].append({"id": n, "result": result, "notes": notes + done_notes(item, decision)})
            item.update(state="posted", result=result, updated=now())
            continue
        if action == "applying" and item is not None:
            # The page may have changed Jira: report it, and any ticket it made, whatever happened to the row.
            report["interrupted"].append(interrupted_entry(n, item, decision.get("created_key")))
            continue
        reason = stale_reason(item, decision)
        if reason:
            report["stale"].append({"id": n, "reason": reason})
        elif action == "reject":
            item.update(state="rejected", updated=now())
            report["applied"].append({"id": n, "state": "rejected"})
        elif action == "posted":
            if item["state"] == "pending":  # approved on the page first; record the approval
                item.update(state="approved", updated=now())
            report["claimed_posted"].append(n)
        elif new_wording(item, comment):
            report["edited"].append({"id": n, "comment": comment.strip()})
        elif not item.get("comment"):
            report["ready"].append(n)
        else:
            item.update(state="approved", updated=now())
            report["applied"].append({"id": n, "state": "approved"})
    return report


def change_text(item: dict) -> str:
    parts = []
    if item.get("new_ticket"):
        parts.append("new ticket")
    if item.get("status_to"):
        parts.append(f"{item.get('status_from') or '?'} -> {item['status_to']}")
    if item.get("fields"):
        parts.append("fields: " + ", ".join(item["fields"]))
    if item.get("comment"):
        parts.append("comment")
    return ", ".join(parts)


def list_items(queue: dict, state: str | None) -> str:
    rows = [i for i in queue["items"] if state is None or i["state"] == state]
    if not rows:
        return "Queue is empty." if state is None else f"No {state} items."
    lines = ["| # | Ticket | Change | From | Flags | State |", "|---|---|---|---|---|---|"]
    for i in rows:
        title = f" {i['title']}" if i.get("title") else ""
        lines.append(f"| {i['id']} | {i['ticket']}{title} | {change_text(i)} | "
                     f"{i.get('source') or ''}:{i.get('moment') or ''} | {'; '.join(i['flags'])} | {i['state']} |")
    return "\n".join(lines)


def jira_base(config: dict) -> str:
    return f"https://{config['jira_site']}/browse/"


def account_id(value: object) -> str | None:
    """An assignee as drafted ({"accountId": ...} or {"id": ...}), or None if it isn't one."""
    if isinstance(value, dict):
        found = value.get("accountId") or value.get("id")
        return found if isinstance(found, str) and found else None
    return None


def page_fields(item: dict) -> dict | None:
    """The row's field edits in the form the page applies, or None if any needs Claude:
    a field outside PAGE_FIELDS, a malformed value, or a missing base (labels need none,
    since the page only adds labels)."""
    fields, base = item.get("fields") or {}, item.get("base") or {}
    if not isinstance(fields, dict) or not isinstance(base, dict):
        return None
    for name, value in fields.items():
        if name not in PAGE_FIELDS:
            return None
        if name == "labels":
            if not (isinstance(value, list) and value and all(isinstance(x, str) and x for x in value)):
                return None
            continue
        if name not in base:
            return None
        if name == "assignee":
            if not account_id(value) or not (base[name] is None or account_id(base[name])):
                return None
        elif not (isinstance(value, str) and value.strip() and isinstance(base[name], str)):
            return None
    return {"set": fields, "base": {k: v for k, v in base.items() if k in fields}}


def page_new_ticket(item: dict, config: dict) -> dict | None:
    """The row's new ticket in the strict shape the page creates, or None to leave it to Claude."""
    ticket = item.get("new_ticket")
    if not isinstance(ticket, dict) or not set(ticket) <= NEW_TICKET_KEYS:
        return None
    if ticket.get("project") not in config["projects"]:
        return None
    if not all(isinstance(ticket.get(k), str) and ticket[k].strip() for k in ("type", "summary", "description")):
        return None
    labels = ticket.get("labels", [])
    if not (isinstance(labels, list) and all(isinstance(x, str) and x for x in labels)):
        return None
    if "assignee" in ticket and not account_id(ticket["assignee"]):
        return None
    if "parent" in ticket and not TICKET_KEY.match(str(ticket["parent"])):
        return None
    if ticket.get("links"):
        return None  # links need a generic write the page isn't granted; Claude makes the row
    return ticket


def auto_spec(item: dict, config: dict) -> dict | None:
    """What the page may do in Jira itself for this row, or None to leave it to Claude:
    verify a posted comment, create a new ticket without links, apply field edits,
    and make a status move along the project's flow. Never post a comment."""
    if item["flags"]:
        return None
    new_ticket = None
    if item.get("new_ticket"):
        new_ticket = page_new_ticket(item, config)
        if not new_ticket or item.get("comment") or item.get("status_to") or item.get("fields"):
            return None
        project = config["projects"][new_ticket["project"]]
    else:
        match = TICKET_KEY.match(item.get("ticket") or "")
        project = config["projects"].get(match.group(1)) if match else None
        if not project:
            return None
    fields = None
    if item.get("fields"):
        fields = page_fields(item)
        if not fields:
            return None
    flow = project["flow"]
    if item.get("status_to") and item["status_to"] not in flow:
        return None
    # A pending row with a comment is acted on only after Approve on the page moves it to
    # "to post" and the user marks the comment posted; the page script enforces that.
    return {"key": item["ticket"], "flow": flow, "status_from": item.get("status_from"),
            "status_to": item.get("status_to"), "comment": item.get("comment") or "",
            "fields": fields, "new_ticket": new_ticket, "created": item["created"]}


def esc(value: object) -> str:
    return html.escape(str(value or ""), quote=True)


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


def ticket_link(key: str, base: str) -> str:
    if base and key and "-" in key and not key.upper().startswith("NEW"):
        return f'<a href="{esc(base + key)}">{esc(key)}</a>'
    return esc(key)


def result_html(result: str) -> str:
    if result.startswith("https://"):
        return f'<a href="{esc(result)}">posted comment</a>'
    return esc(result)


def item_html(item: dict, base: str, auto: bool) -> str:
    flags = "".join(f'<li>{esc(f)}</li>' for f in item["flags"])
    status = ""
    if item.get("status_to"):
        status = (f'<p class="move"><span>{esc(item.get("status_from") or "?")}</span>'
                  f'<span class="arrow" aria-hidden="true">&rarr;</span>'
                  f'<b>{esc(item["status_to"])}</b></p>')
    new_ticket = f'<dl class="fields">{definition_rows(item["new_ticket"])}</dl>' if item.get("new_ticket") else ""
    fields = ""
    if item.get("fields"):
        fields = f'<p class="meta">Field edits</p><dl class="fields">{definition_rows(item["fields"])}</dl>'
    comment = f'<pre class="comment">{esc(item["comment"])}</pre>' if item.get("comment") else ""
    plan = f'<p class="meta">Plan: {esc(item["plan"])}</p>' if item.get("plan") else ""
    return f"""<article class="item{' flagged' if flags else ''}" data-id="{item['id']}" data-updated="{esc(draft_stamp(item))}" data-state="{esc(item['state'])}" data-comment="{'1' if item.get('comment') else ''}" data-ticket="{esc(item['ticket'])}" data-change="{esc(change_text(item))}">
  <div class="num">{item['id']}</div>
  <div class="body">
    <h3>{ticket_link(item['ticket'], base)} <span>{esc(item.get('title'))}</span></h3>
    <p class="meta">{esc(item.get('repo'))} · {esc(item.get('source'))} · {esc(item.get('moment'))} · drafted <span class="nw">{esc(draft_stamp(item)[:16].replace('T', ' '))}</span></p>
    {status}{new_ticket}{fields}{comment}
    {f'<ul class="flags">{flags}</ul>' if flags else ''}{plan}
    {actions_html(item, auto)}
  </div>
</article>"""


def definition_rows(mapping: dict) -> str:
    return "".join(f"<dt>{esc(k)}</dt><dd>{esc(v if isinstance(v, str) else json.dumps(v))}</dd>"
                   for k, v in mapping.items())


def mark_posted_buttons(act: str, auto: bool) -> str:
    """Mark posted, plus on an auto row the version that also applies the row in Jira."""
    buttons = f'<button data-act="{act}" class="nojira">Mark posted</button>'
    if auto:
        buttons += '<button data-act="prepare" class="jira" hidden>Mark posted</button>'
    return buttons


def actions_html(item: dict, auto: bool) -> str:
    """Decision controls; the page script shows them once the artifact db answers.
    On an auto row, the .jira buttons replace the .nojira ones once the connector answers."""
    has_comment = bool(item.get("comment"))
    review_comment = item["state"] == "pending" and has_comment
    if review_comment:
        # Approve moves the card to "to post" on the page itself; Mark posted then finishes it.
        buttons = ('<button data-act="approve" class="go">Approve</button><button data-act="reject">Reject</button>'
                   '<button data-act="edit">Edit wording</button>')
    elif item["state"] == "pending":
        approve = '<button data-act="approve" class="go nojira">Approve</button>'
        if auto:
            approve += '<button data-act="prepare" class="go jira" hidden>Approve and apply in Jira</button>'
        buttons = approve + '<button data-act="reject">Reject</button>'
    elif has_comment:
        buttons = ('<button data-act="copy" class="go">Copy comment</button>'
                   f'{mark_posted_buttons("posted", auto)}<button data-act="reject">Reject</button>')
    else:
        buttons = '<button data-act="reject">Reject</button>'
        if auto:  # approved in the chat or earlier on this page; nothing to post first
            buttons = '<button data-act="prepare" class="go jira" hidden>Apply in Jira</button>' + buttons
    editor = post = ""
    if review_comment:
        editor = ('<div class="editor" hidden><label>Wording to approve'
                  f'<textarea rows="6">{esc(item["comment"])}</textarea></label>'
                  '<p class="hint">No Restricted data (IT15): no account numbers, government IDs, '
                  'health details, or credentials. Claude rechecks edited wording before it is shown for posting.</p>'
                  '<div class="row"><button data-act="approve-edit" class="go">Approve with these words</button>'
                  '<button data-act="cancel">Cancel</button></div></div>')
        post = ('<div class="row post" hidden><button data-act="copy" class="go">Copy comment</button>'
                f'{mark_posted_buttons("posted-here", auto)}</div>')
    confirm = ""
    if auto:
        confirm = ('<div class="confirm" hidden><p>Apply now will:</p><ul></ul>'
                   '<div class="row"><button data-act="apply-now" class="go">Apply now</button>'
                   '<button data-act="cancel-apply">Cancel</button></div></div>')
    return (f'<div class="actions" hidden><div class="row">{buttons}</div>{editor}</div>{post}{confirm}'
            '<div class="decided" hidden><span></span><button data-act="retry" hidden>Try again</button>'
            '<button data-act="undo">Undo</button><pre class="comment edited" hidden></pre></div>'
            '<p class="err" role="alert" hidden></p>'
            '<div class="row leave" hidden><button data-act="leave">Leave it for Claude</button></div>')


def page_data(queue: dict, config: dict, auto: dict, render_id: str) -> str:
    """JSON for the page script, safe inside a <script> element."""
    claimed = sorted({m.group(1) for i in queue["items"] for m in COMMENT_ID.finditer(i.get("result") or "")})
    data = {"render_id": render_id, "site": config["jira_site"], "base": jira_base(config),
            "server": config["connector"], "auto": auto, "claimed_comments": claimed}
    return json.dumps(data).replace("<", "\\u003c")


def render(queue: dict, config: dict, render_id: str) -> str:
    base = jira_base(config)
    auto = {i["id"]: spec for i in queue["items"] if i["state"] in OPEN_STATES and (spec := auto_spec(i, config))}
    pending = [i for i in queue["items"] if i["state"] == "pending"]
    approved = [i for i in queue["items"] if i["state"] == "approved"]
    closed = sorted((i for i in queue["items"] if i["state"] not in OPEN_STATES
                     and age_days(i["updated"]) <= SHOW_CLOSED_DAYS),
                    key=lambda i: i["updated"], reverse=True)
    flagged = sum(1 for i in pending if i["flags"])
    tickets = len({i["ticket"] for i in pending})
    to_post = "\n".join(item_html(i, base, i["id"] in auto) for i in approved)
    cards = "\n".join(item_html(i, base, i["id"] in auto) for i in pending)
    closed_rows = "\n".join(
        f"<tr><td class=\"n\">{i['id']}</td><td>{ticket_link(i['ticket'], base)}</td><td>{esc(change_text(i))}</td>"
        f"<td>{esc(i['state'])}</td><td>{esc(i['updated'][:10])}</td><td>{result_html(i['result'])}</td></tr>"
        for i in closed) or f'<tr id="log-empty"><td colspan="6">Nothing posted, rejected, or failed in the last {SHOW_CLOSED_DAYS} days.</td></tr>'
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Jira update queue</title>
<meta name="claude:search" content="A review queue of drafted Jira ticket updates: comments, status moves, field edits, and new tickets, each numbered. Approve, reject, or edit each draft on the page, copy approved comments, and mark them posted; on rows marked for it, status moves, field edits, and new tickets are made in Jira from the page, and Claude applies the other decisions later. Approved comments waiting to be posted come first, then pending drafts in full text, then a log of the last two weeks. A plain work list in The Signatry's colours and type under its wordmark, like a change review board.">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Lora:wght@400&family=Mulish:wght@400;600;700&display=swap" rel="stylesheet">
<style>
{page_asset("queue_page.css")}</style></head><body>
<main class="band">
<header class="brand">{logo_html()}</header>
<h1>Jira update queue</h1>
<p class="sub">Approve, reject, or edit each draft here, or by number in the Claude Code chat. A row finished here, applied in Jira or rejected, moves to the log at once; Claude catches up with it the next time it works the queue. Other decisions wait for Claude, or for you to ask it to apply them. Approved comments are posted in Jira by hand. When you mark one posted, the page checks it is on the ticket and, on rows that allow it, makes the row's other changes in Jira itself after you confirm. Rows with no comment can be approved and applied in one step. Claude makes the changes on rows the page can't. Updated <span class="nw">{esc(now()[:16].replace('T', ' '))}</span>.</p>
<div class="counts">
  <div class="hot"><b id="n-post">{len(approved)}</b>to post</div>
  <div><b id="n-pending">{len(pending)}</b>pending</div>
  <div><b>{tickets}</b>tickets</div>
  <div><b>{flagged}</b>flagged</div>
  <div><b id="n-closed" data-base="{len(closed)}">{len(closed)}</b>closed, {SHOW_CLOSED_DAYS} days</div>
</div>
<div class="bar"><p id="dbnote" aria-live="polite">Loading the approval controls.</p><button id="approve-all" hidden>Approve all unflagged</button></div>
<h2>Waiting for you to post in Jira</h2>
<div id="to-post">{to_post}</div>
<p class="empty" id="post-empty"{' hidden' if approved else ''}>No approved comments are waiting to be posted.</p>
<h2>Waiting for review</h2>
<div id="review">{cards}</div>
<p class="empty" id="review-empty"{' hidden' if pending else ''}>Nothing is waiting for review. New drafts appear here when Claude queues them.</p>
<h2>Posted, rejected, or failed</h2>
<div class="scroll"><table>
<thead><tr><th>#</th><th>Ticket</th><th>Change</th><th>State</th><th>Date</th><th>Result</th></tr></thead>
<tbody id="log">{closed_rows}</tbody></table></div>
</main>
<script type="application/json" id="page-data">{page_data(queue, config, auto, render_id)}</script>
<script>{page_asset("queue_page.js")}</script>
</body></html>
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("add")
    show = sub.add_parser("list")
    show.add_argument("--state", choices=STATES)
    mark = sub.add_parser("set")
    mark.add_argument("ids", nargs="+", type=int)
    mark.add_argument("--state", choices=STATES, required=True)
    mark.add_argument("--result", default="")
    mark.add_argument("--comment-file", type=Path,
                      help="replace the item's comment with this file's text (the user's edited wording)")
    mark.add_argument("--comment-only", action="store_true",
                      help="drop the item's status move and field edits (the user approved the comment alone)")
    one = sub.add_parser("show")
    one.add_argument("id", type=int)
    page = sub.add_parser("render")
    page.add_argument("--out", required=True, type=Path,
                      help="folder for index.html; outside ~/.claude, which publish_files refuses")
    decide = sub.add_parser("apply")
    decide.add_argument("--in", dest="infile", required=True, type=Path,
                        help="db_list output for the artifact's decisions collection, saved to a file")
    args = parser.parse_args()

    queue = load()
    try:
        run(args, queue)
    except QueueError as err:
        sys.exit(str(err))


def run(args: argparse.Namespace, queue: dict) -> None:
    if args.command == "add":
        try:
            drafts = json.load(sys.stdin)
        except ValueError as err:
            raise QueueError(f"could not read the drafts from stdin: {err}") from None
        ids, kept = add(queue, drafts if isinstance(drafts, list) else [drafts])
        save(queue)
        print("queued:", " ".join(map(str, ids)))
        if kept:
            print("already approved, left unchanged:", " ".join(map(str, kept)))
    elif args.command == "list":
        print(list_items(queue, args.state))
    elif args.command == "set":
        comment = args.comment_file.read_text(encoding="utf-8").strip() if args.comment_file else None
        set_state(queue, args.ids, args.state, args.result, comment, args.comment_only)
        save(queue)
        print(f"set {' '.join(map(str, args.ids))} to {args.state}")
        print(PICKUP_REMINDER, file=sys.stderr)
    elif args.command == "show":
        item = next((i for i in queue["items"] if i["id"] == args.id), None)
        if item is None:
            raise QueueError(f"no queue item numbered {args.id}")
        print(item.get("comment") or "")
        print(PICKUP_REMINDER, file=sys.stderr)
    elif args.command == "render":
        out = args.out.expanduser() / "index.html"
        out.parent.mkdir(parents=True, exist_ok=True)
        config = load_settings()
        render_id = f"{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%S%f}-{secrets.token_hex(4)}"  # sorts by time; see current() in assets/queue_page.js
        out.write_text(render(queue, config, render_id), encoding="utf-8")
        print(out)
        print("render id:", render_id)
        print(PICKUP_REMINDER, file=sys.stderr)
    elif args.command == "apply":
        report = apply_decisions(queue, read_decisions(args.infile.expanduser()))
        if report["applied"] or report["done"] or report["claimed_posted"]:
            save(queue)
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
