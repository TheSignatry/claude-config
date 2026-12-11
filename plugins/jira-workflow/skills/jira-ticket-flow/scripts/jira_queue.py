#!/usr/bin/env python3
"""Keep the queue of drafted Jira updates and render it as the review page.

The queue lives in ~/.claude/state/jira-ticket-flow/queue.json. Nothing here
talks to Jira. The user posts approved comments by hand. The other changes (new
ticket and links, field edits, transition) are made by the page itself on the
user's Apply click when auto_spec() allows the row, and otherwise by Claude.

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
ticket in the strict shape below; field edits only to description, summary, labels,
or assignee, each but labels with its base; a status move along the project's flow.
With the viewer's own Atlassian connector it verifies a posted comment, creates the
new ticket and its links, applies the field edits, and makes the forward move. It
never posts a comment. It saves "applying" (with the replaced values, and a new
ticket's key once it has one) before and during its writes, and "done" after. It acts only while db
meta/render holds this page's render id, so a tab left open on an older render
cannot write to Jira: Claude saves the id after every publish.
`apply` reads those documents (db_list output, one JSON object per line) and applies
the ones that still fit the queue. It never approves edited wording or acts on Jira:
it reports those for Claude to check and carry out.

Before it writes, the page re-reads the ticket. The forward-only and someone-else's-ticket
rules are checked by status and assignee as of the click, and a description Jira returns
as HTML (images, mentions, panels) stops the row for Claude. For a new ticket it first
searches for one the viewer already created with the same summary, so a retry never makes
a duplicate, then creates each missing link and checks it reads back as drafted. On Mark
posted it finds the viewer's own comment on the ticket: made after the draft, sharing at
least 80% of its words, and not already recorded for another row. A pending row with a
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
     "createJiraIssue", "searchJiraIssuesUsingJql", "executeWrite"]}]}}
The page calls executeWrite only with createJiraIssueLink. Without the declaration the
page hides its buttons, and approvals happen in chat only. Then save the render id.

An item:
  {"ticket": "PROJ-123", "title": "Freshness check", "repo": "example-api",
   "source": "ticket-flow" | "pr-sync", "moment": "start", "status_from": "To Do",
   "status_to": "In Progress", "comment": "text", "new_ticket": {...},
   "fields": {"labels": ["api"]}, "base": {"description": "live text when drafted"},
   "flags": ["..."], "plan": "the plan note the row belongs to"}
"base" holds each edited field's live value when Claude drafted the row (labels need
none: the page only adds labels). The page applies an edit only while the live value
still equals its base, skips one that already equals the approved value, and leaves
the row to Claude otherwise. A new ticket the page can create looks like:
  {"project": "PROJ", "type": "Task", "summary": "...", "description": "...",
   "labels": ["web"], "assignee": {"accountId": "..."}, "parent": "PROJ-1",
   "links": [{"type": "Blocks", "inward": "NEW", "outward": "PROJ-140", "wording": "blocks"}]}
where "NEW" is the ticket being created, "type" is the link type's name, and the
inward ticket is the one the wording starts from ("NEW blocks PROJ-140").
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

from settings import load_or_exit as load_settings

STATE_DIR = Path.home() / ".claude" / "state" / "jira-ticket-flow"
QUEUE = STATE_DIR / "queue.json"
ASSETS = Path(__file__).resolve().parent.parent / "assets"  # logos mirrored from signatry-brand-core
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


def now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def age_days(stamp: str) -> float:
    return (dt.datetime.now().astimezone() - dt.datetime.fromisoformat(stamp)).total_seconds() / 86400


def load() -> dict:
    if not QUEUE.exists():
        return {"next_id": 1, "items": []}
    queue = json.loads(QUEUE.read_text(encoding="utf-8"))
    for item in queue["items"]:
        item.setdefault("drafted", item["updated"])  # rows queued before the draft stamp existed
    return queue


def save(queue: dict) -> None:
    queue["items"] = [i for i in queue["items"]
                      if i["state"] in OPEN_STATES or age_days(i["updated"]) <= KEEP_CLOSED_DAYS]
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = QUEUE.with_suffix(".tmp")
    tmp.write_text(json.dumps(queue, indent=2) + "\n", encoding="utf-8")
    tmp.replace(QUEUE)


def add(queue: dict, drafts: list[dict]) -> tuple[list[int], list[int]]:
    """Return the ids added or replaced, and the ids skipped because they are already approved."""
    ids, kept = [], []
    for draft in drafts:
        if not draft.get("ticket") or not any(draft.get(k) for k in ("comment", "status_to", "new_ticket", "fields")):
            sys.exit(f"draft needs a ticket and a comment, status_to, new_ticket, or fields: {draft}")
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
    found = {i["id"]: i for i in queue["items"]}
    missing = [n for n in ids if n not in found]
    if missing:
        sys.exit(f"no queue items numbered {missing}")
    if comment is not None and len(ids) != 1:
        sys.exit("--comment-file applies to one item at a time")
    for n in ids:
        stamp = now()
        found[n].update(state=state, result=result or found[n]["result"], updated=stamp)
        if comment is not None:
            found[n].update(comment=comment, drafted=stamp)
        if comment_only:
            found[n].update(status_from=None, status_to=None, fields=None, drafted=stamp)


def read_decisions(path: Path) -> list:
    """Read db_list output: one JSON object per line, each with the document's data under "data"."""
    text = path.read_text(encoding="utf-8").strip()
    records = json.loads(text) if text.startswith("[") else [json.loads(line) for line in text.splitlines() if line.strip()]
    return [r.get("data") if isinstance(r, dict) and "data" in r else r for r in records]


def draft_stamp(item: dict) -> str:
    """When the row's draft last changed. Page decisions carry it as item_updated, so a
    state change (approved, posted) never turns a decision stale; a new draft does.
    Items queued before "drafted" existed fall back to "updated"."""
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


def apply_decisions(queue: dict, decisions: list) -> dict:
    """Apply page decisions that still fit the queue. Edited wording, rows with no
    comment, and "posted" claims are only reported: Claude checks and carries them out.
    "done" means the page verified and applied the row in Jira itself: it is recorded
    as posted. "applying" means the page started and did not finish: reported only."""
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
        if item is not None and item["state"] == ALREADY.get(action) and \
                not (action == "approve" and comment is not None and comment.strip() != (item.get("comment") or "").strip()):
            continue  # already true, recorded by Claude or an earlier pickup
        if action == "done" and item is not None and item["state"] in OPEN_STATES \
                and decision.get("item_updated") != draft_stamp(item):
            # The page changed Jira, then the draft was replaced: record what Jira now holds.
            item.update(state="posted", result=result, updated=now())
            report["done"].append({"id": n, "result": result, "notes": notes + [
                "the draft changed after the page applied it in Jira; check the row"]})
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
        elif action == "applying":
            report["interrupted"].append(n)
        elif action == "done":
            item.update(state="posted", result=result, updated=now())
            report["done"].append({"id": n, "result": result, "notes": notes})
        elif comment is not None and comment.strip() != (item.get("comment") or "").strip():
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
    links = ticket.get("links", [])
    if not isinstance(links, list):
        return None
    for link in links:
        if not (isinstance(link, dict) and {"type", "inward", "outward"} <= set(link) <= {"type", "inward", "outward", "wording"}
                and isinstance(link["type"], str) and link["type"].strip()
                and isinstance(link.get("wording", ""), str)):
            return None
        ends = [link["inward"], link["outward"]]
        if ends.count("NEW") != 1 or not all(e == "NEW" or (TICKET_KEY.match(str(e)) and not str(e).startswith("NEW-"))
                                              for e in ends):
            return None  # one end is the new ticket; the other is a ticket that exists
    return ticket


def auto_spec(item: dict, config: dict) -> dict | None:
    """What the page may do in Jira itself for this row, or None to leave it to Claude:
    verify a posted comment, create a new ticket with its links, apply field edits,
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
        for i in closed) or '<tr id="log-empty"><td colspan="6">Nothing posted, rejected, or failed in the last 14 days.</td></tr>'
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Jira update queue</title>
<meta name="claude:search" content="A review queue of drafted Jira ticket updates: comments, status moves, field edits, and new tickets, each numbered. Approve, reject, or edit each draft on the page, copy approved comments, and mark them posted; on rows marked for it, status moves, field edits, and new tickets are made in Jira from the page, and Claude applies the other decisions later. Approved comments waiting to be posted come first, then pending drafts in full text, then a log of the last two weeks. A plain work list in The Signatry's colours and type under its wordmark, like a change review board.">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Lora:wght@400&family=Mulish:wght@400;600;700&display=swap" rel="stylesheet">
<style>
/* VOICE: a clinical work list in The Signatry's colours; every draft shown verbatim, nothing summarized away.
   IDEA: a change review board, each request numbered for sign-off, under The Signatry wordmark.
   PICTURE: the queue itself, large hanging Lora numbers down the left edge.
   COLOUR and TYPE: brand-core palette: white or Midnight ground, Ice fills, Legacy (Glacier at night) for actions
   and numbers, Dusk only on the to-post count, Jubilee for flags; Lora Regular headlines, Mulish text.
   LAYOUT: logo and modest title, counts strip, cards in one column, closed log as a table. */
:root{{color-scheme:light dark;--bg:light-dark(#ffffff,#17242a);--ink:light-dark(#17242a,#def2f1);--mute:light-dark(#455055,#a2a7aa);--plane:light-dark(#def2f1,#455055);--line:light-dark(#d1d3d4,#747c7f);--field:#747c7f;--go:light-dark(#2b7a78,#3aafa9);--on-go:light-dark(#ffffff,#17242a);--accent:light-dark(#2b7a78,#3aafa9);--hot:#d77900;--warn:light-dark(#8a1e41,#fe929d)}}
:root[data-theme=light]{{color-scheme:light}}:root[data-theme=dark]{{color-scheme:dark}}
*{{box-sizing:border-box;min-width:0}}
[hidden]{{display:none!important}}
body{{margin:0;background:var(--bg);color:var(--ink);font:16px/1.6 Mulish,system-ui,sans-serif;overflow-x:clip}}
.band{{padding:clamp(24px,4vw,56px) max(5vw,16px);max-width:1240px;margin:0 auto}}
.brand{{margin:0 0 28px}}
.logo{{display:block;height:44px;width:auto}}
.logo-dark{{display:none}}
:root[data-theme=dark] .logo-light{{display:none}}:root[data-theme=dark] .logo-dark{{display:block}}
@media(prefers-color-scheme:dark){{:root:not([data-theme=light]) .logo-light{{display:none}}:root:not([data-theme=light]) .logo-dark{{display:block}}}}
h1,h2,h3{{font-family:Lora,Georgia,serif;font-weight:400}}
h1{{font-size:clamp(32px,5vw,44px);line-height:1.1;margin:0 0 8px;text-wrap:balance}}
h2{{font-size:24px;line-height:1.2;margin:44px 0 12px}}
.sub{{color:var(--mute);margin:0 0 24px;max-width:80ch}}
.nw{{white-space:nowrap}}
.counts{{display:flex;flex-wrap:wrap;gap:0;background:var(--plane)}}
.counts div{{padding:14px 20px;flex:1 1 140px}}
.counts b{{display:block;font-size:32px;font-weight:700;line-height:1.1}}
.counts .hot{{background:var(--hot);color:#17242a}}
.item{{display:grid;grid-template-columns:72px minmax(0,1fr);gap:16px;padding:22px 0;border-top:1px solid var(--line)}}
.num{{font:400 40px/1 Lora,Georgia,serif;text-align:right;font-variant-numeric:lining-nums;color:var(--accent)}}
.item h3{{font-size:21px;line-height:1.3;margin:0}}
.meta{{color:var(--mute);font-size:14px;margin:4px 0 10px}}
.move{{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:8px 0}}
.move span,.move b{{background:var(--plane);padding:4px 10px;white-space:nowrap}}
.move b{{font-weight:700}}
.move .arrow{{background:none;padding:0}}
.comment{{white-space:pre-wrap;overflow-wrap:anywhere;font:15px/1.55 ui-monospace,SFMono-Regular,Menlo,monospace;background:var(--plane);padding:14px 16px;margin:8px 0;max-width:80ch}}
.fields{{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:4px 16px;margin:8px 0}}
.fields dt{{color:var(--mute)}}.fields dd{{margin:0;white-space:pre-wrap;overflow-wrap:anywhere}}
.flags{{margin:8px 0;padding-left:20px;color:var(--warn)}}
.flagged .num{{color:var(--warn)}}
.empty{{padding:24px;background:var(--plane)}}
a{{color:var(--accent);text-decoration-thickness:1px;text-underline-offset:3px}}
a:focus-visible{{outline:3px solid var(--accent);outline-offset:2px}}
.scroll{{overflow-x:auto}}
table{{border-collapse:collapse;width:100%;font-size:15px}}
th,td{{text-align:left;padding:8px 12px 8px 0;border-bottom:1px solid var(--line);vertical-align:top}}
th{{font-weight:600;color:var(--mute)}}td.n{{text-align:right;font-variant-numeric:tabular-nums}}
.row{{display:flex;flex-wrap:wrap;gap:8px;margin:10px 0 0}}
button{{font:600 15px/1 Mulish,system-ui,sans-serif;min-height:44px;padding:0 18px;border:1px solid var(--ink);border-radius:4px;background:var(--bg);color:var(--ink);cursor:pointer}}
button.go{{background:var(--go);border-color:var(--go);color:var(--on-go)}}
button:disabled{{opacity:.5;cursor:wait}}
button:focus-visible,textarea:focus-visible{{outline:3px solid var(--accent);outline-offset:2px}}
.editor label{{display:block;font-weight:600;margin-top:12px}}
.editor textarea{{display:block;width:100%;max-width:80ch;margin-top:6px;font:16px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;padding:12px;background:var(--bg);color:var(--ink);border:1px solid var(--field);border-radius:4px}}
.hint{{color:var(--mute);font-size:14px;max-width:80ch;margin:6px 0 0}}
.decided{{display:flex;flex-wrap:wrap;align-items:center;gap:12px;margin-top:10px;padding:8px 8px 8px 14px;background:var(--plane);max-width:80ch}}
.decided span{{flex:1 1 240px}}
.decided.stale{{color:var(--warn);background:var(--bg);border:1px solid var(--warn)}}
.decided pre.edited{{flex:1 1 100%;margin:0 8px 0 0;background:var(--bg)}}
.item.done .num{{color:var(--mute)}}
.err{{color:var(--warn);margin:8px 0 0;max-width:80ch}}
.confirm{{margin-top:12px;padding:12px 16px;border:2px solid var(--accent);border-radius:4px;max-width:80ch}}
.confirm p{{margin:0;font-weight:700}}.confirm ul{{margin:6px 0 0;padding-left:20px}}
.bar{{display:flex;flex-wrap:wrap;align-items:center;gap:12px;margin:16px 0 0}}
.bar p{{margin:0;color:var(--mute);flex:1 1 280px}}
@media(max-width:600px){{.item{{grid-template-columns:44px minmax(0,1fr);gap:10px}}.num{{font-size:28px}}.logo{{height:36px}}}}
</style></head><body>
<main class="band">
<header class="brand">{logo_html()}</header>
<h1>Jira update queue</h1>
<p class="sub">Approve, reject, or edit each draft here, or by number in the Claude Code chat. A row finished here, applied in Jira or rejected, moves to the log at once; Claude catches up with it the next time it works the queue. Other decisions wait for Claude, or for you to ask it to apply them. Approved comments are posted in Jira by hand. When you mark one posted, the page checks it is on the ticket and, on rows that allow it, makes the row's other changes in Jira itself after you confirm. Rows with no comment can be approved and applied in one step. Claude makes the changes on rows the page can't. Updated <span class="nw">{esc(now()[:16].replace('T', ' '))}</span>.</p>
<div class="counts">
  <div class="hot"><b id="n-post">{len(approved)}</b>to post</div>
  <div><b id="n-pending">{len(pending)}</b>pending</div>
  <div><b>{tickets}</b>tickets</div>
  <div><b>{flagged}</b>flagged</div>
  <div><b id="n-closed" data-base="{len(closed)}">{len(closed)}</b>closed, 14 days</div>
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
<script>{PAGE_SCRIPT}</script>
</body></html>
"""


# Saves one decision per card to the artifact db (decisions/{id}) and shows the saved
# ones. On auto rows it can also verify a posted comment, create a new ticket and its links,
# apply field edits, and make the status move in Jira through the viewer's Atlassian
# connector. It never posts a comment. Shared and Jira data is set with
# textContent only.
PAGE_SCRIPT = r"""{
const DATA = JSON.parse(document.getElementById('page-data').textContent);
const AUTO = DATA.auto || {};
const cards = [...document.querySelectorAll('article.item[data-id]')];
const note = document.getElementById('dbnote');
const allBtn = document.getElementById('approve-all');
const decided = new Map();
const plans = new Map();
const finished = new Map();  // id -> {row, comment_id}: cards this tab moved to the log
const undone = new Set();    // ids whose record this tab deleted with Undo
const HALTED = ['Blocked', 'Canceled', 'ARCHIVED'];
const WORDS = {approve: 'Approved', reject: 'Rejected', posted: 'Marked posted'};
let db = null;
let jira = null;
let me = null;

const noDb = setTimeout(() => {
  if (!db) note.textContent = 'Approval controls are not available in this view. Approve by number in the Claude Code chat.';
}, 10000);

function part(card, sel) { return card.querySelector(sel); }

// A pending comment approved here (wording unchanged) waits in "to post" until it is posted.
function toPost(card, d) {
  if (card.dataset.state !== 'pending' || card.dataset.comment !== '1' || !d || d.item_updated !== card.dataset.updated) return false;
  return d.action === 'approve' ? typeof d.comment !== 'string' : ['applying', 'done', 'posted'].includes(d.action);
}

function place(card, d) {
  const home = document.getElementById(!toPost(card, d) && card.dataset.state === 'pending' ? 'review' : 'to-post');
  if (card.parentElement === home) return;
  const after = [...home.children].find(c => Number(c.dataset.id) > Number(card.dataset.id));
  home.insertBefore(card, after || null);
}

function decisionText(d, card) {
  if (d.action === 'done') {
    const notes = Array.isArray(d.notes) ? d.notes.filter(n => typeof n === 'string').join('; ') : '';
    return `Applied in Jira${notes ? ': ' + notes : ''}.`;
  }
  if (d.action === 'applying') return 'Applying in Jira did not finish, or is running now. Try again: the page re-reads the ticket before changing anything.';
  if (d.action === 'approve' && typeof d.comment === 'string') return 'Approved here, with the edited wording below. Claude checks the new wording, then it moves to the posting list.';
  if (d.action === 'approve' && toPost(card, d)) return 'Approved. Copy the comment, post it in Jira, then click Mark posted.';
  if (d.action === 'posted' && card.dataset.state === 'pending') return 'Marked posted. Claude checks the comment is on the ticket, then makes any other change on this row.';
  return `${WORDS[d.action] || 'Decided'} here. Claude applies it the next time it works the queue.`;
}

// A row the page finished itself: applied in Jira, or the current draft rejected.
function finishedBy(card, d) {
  return !!d && d.item_updated === card.dataset.updated && (d.action === 'done' || d.action === 'reject');
}

function logRow(card, d) {
  const tr = document.createElement('tr');
  const cell = text => {
    const td = document.createElement('td');
    if (text !== undefined) td.textContent = text;
    tr.appendChild(td);
    return td;
  };
  cell(card.dataset.id).className = 'n';
  const key = card.dataset.ticket || '';
  const ticket = cell();
  if (DATA.base && key.includes('-') && !/^NEW/i.test(key)) {
    const a = document.createElement('a');
    a.href = DATA.base + key;
    a.textContent = key;
    ticket.appendChild(a);
  } else ticket.textContent = key;
  cell(card.dataset.change || '');
  cell(d.action === 'done' ? 'posted' : 'rejected');
  cell(String(d.at || '').slice(0, 10));
  const result = cell();
  if (d.action === 'done' && typeof d.result === 'string' && d.result.startsWith('https://')) {
    const a = document.createElement('a');
    a.href = d.result;
    a.textContent = 'posted comment';
    result.appendChild(a);
  } else if (d.action === 'reject') {
    const b = document.createElement('button');
    b.dataset.act = 'undo';
    b.textContent = 'Undo';
    b.addEventListener('click', async () => {
      if (db && !(await undo(card))) b.textContent = 'Could not undo';
    });
    result.appendChild(b);
  }
  return tr;
}

// Moves a finished card to the top of the log. It stays there when its record later
// disappears, because Claude caught it up; only this tab's own Undo brings it back.
function finish(card, d) {
  const row = logRow(card, d);
  const log = document.getElementById('log');
  log.insertBefore(row, log.firstChild);
  card.hidden = true;
  finished.set(card.dataset.id, {row, comment_id: d.comment_id ? String(d.comment_id) : null});
}

function unfinish(card) {
  finished.get(card.dataset.id).row.remove();
  finished.delete(card.dataset.id);
  card.hidden = false;
}

function paint(card) {
  const id = card.dataset.id;
  const d = decided.get(id);
  if (finished.has(id)) {
    if (d || !undone.has(id)) return;
    undone.delete(id);
    unfinish(card);
  } else if (finishedBy(card, d)) {
    return finish(card, d);
  }
  const box = part(card, '.decided');
  place(card, d);
  const post = part(card, '.post');
  if (post) post.hidden = !(db && d && d.action === 'approve' && toPost(card, d));
  part(card, '.actions').hidden = !db || !!d;
  if (d) part(card, '.leave').hidden = true;
  card.classList.toggle('done', !!d);
  box.hidden = !d;
  if (!d) return;
  const stale = d.item_updated !== card.dataset.updated;
  box.classList.toggle('stale', stale);
  part(box, 'span').textContent = stale ? 'This draft changed after you decided. Undo, then decide again.' : decisionText(d, card);
  part(box, '[data-act=retry]').hidden = stale || d.action !== 'applying' || !jira;
  part(box, '[data-act=undo]').hidden = d.action === 'done' && !stale;
  const edited = part(box, 'pre.edited');
  edited.hidden = typeof d.comment !== 'string';
  edited.textContent = typeof d.comment === 'string' ? d.comment : '';
}

// What "Approve all unflagged" counts and approves: undecided, unflagged drafts still on show.
function approvable(c) {
  return c.dataset.state === 'pending' && !c.classList.contains('flagged') && !decided.has(c.dataset.id) && !c.hidden;
}

function shown(id) { return [...document.getElementById(id).children].filter(c => !c.hidden).length; }

function paintAll() {
  cards.forEach(paint);
  const posting = shown('to-post');
  const reviewing = shown('review');
  const closed = document.getElementById('n-closed');
  closed.textContent = Number(closed.dataset.base) + finished.size;
  const empty = document.getElementById('log-empty');
  if (empty) empty.hidden = finished.size > 0;
  document.getElementById('n-post').textContent = posting;
  document.getElementById('n-pending').textContent = reviewing;
  document.getElementById('post-empty').hidden = posting > 0;
  document.getElementById('review-empty').hidden = reviewing > 0;
  const open = cards.filter(approvable);
  allBtn.hidden = !db || open.length === 0;
  allBtn.textContent = `Approve all unflagged (${open.length})`;
  // Decisions only Claude can finish: not rows finished here, and not comments waiting for you to post.
  const n = cards.filter(c => {
    const d = decided.get(c.dataset.id);
    return d && !finished.has(c.dataset.id) && !(d.action === 'approve' && toPost(c, d));
  }).length;
  if (!db) return;
  const jiraLine = jira ? ' Rows marked for it are applied in Jira from this page: status moves, field edits, and new tickets.' : '';
  note.textContent = (n
    ? `${n} decision${n === 1 ? '' : 's'} here wait${n === 1 ? 's' : ''} for Claude. Ask Claude to apply queue decisions, or it will the next time it works the queue.`
    : 'Rows you finish here move to the log at once. Other decisions are saved for Claude.') + jiraLine;
}

function showError(card, text) {
  const e = part(card, '.err');
  e.textContent = text;
  e.hidden = !text;
}

function showLeave(card, show) { part(card, '.leave').hidden = !show; }

function busy(card, on) { card.querySelectorAll('button').forEach(b => b.disabled = on); }

async function save(card, action, extra) {
  const data = {id: Number(card.dataset.id), action, item_updated: card.dataset.updated, at: new Date().toISOString(), ...(extra || {})};
  busy(card, true);
  showError(card, '');
  try {
    await db.doc('decisions/' + card.dataset.id).set(data);
    return true;
  } catch (err) {
    showError(card, 'Could not save this decision. Try again, or decide in the chat.');
    return false;
  } finally {
    busy(card, false);
  }
}

async function undo(card) {
  busy(card, true);
  if (finished.has(card.dataset.id)) undone.add(card.dataset.id);
  try {
    await db.doc('decisions/' + card.dataset.id).delete();
    return true;
  } catch (err) {
    undone.delete(card.dataset.id);
    showError(card, 'Could not undo. Claude may have applied it already; check the chat.');
    return false;
  } finally {
    busy(card, false);
  }
}

async function copy(card) {
  const pre = part(card, 'pre.comment');
  try {
    await navigator.clipboard.writeText(pre.textContent);
    showError(card, '');
    part(card, '[data-act=copy]').textContent = 'Copied';
  } catch (err) {
    const range = document.createRange();
    range.selectNodeContents(pre);
    const sel = getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    showError(card, 'Copy was blocked here. The comment is selected: press Cmd+C.');
  }
}

// Jira, through the viewer's own Atlassian connector. Reads first, then only the approved
// writes: a new ticket and its links, field edits, and a status move. Never a comment.

async function call(tool, input) {
  const result = await jira.callTool(DATA.server, tool, input, {cache: false});
  return result.payload;
}

async function whoAmI() {
  if (me) return me;
  const p = await call('atlassianUserInfo', {});
  me = (p && p.data && p.data.accountId) || (p && p.accountId) || null;
  if (!me) throw {code: 'tool_error', message: 'Jira did not say which account you are signed in as.'};
  return me;
}

function firstIssue(p) { return (p && p.issues && p.issues.nodes && p.issues.nodes[0]) || (p && p.data) || p; }

function idOf(v) { return (v && typeof v === 'object' && (v.accountId || v.id)) || null; }

async function readFields(key, fields) {
  const node = firstIssue(await call('getJiraIssue', {cloudId: DATA.site, issueIdOrKey: key, fields, fieldsByKeys: true}));
  return node && node.fields;
}

async function readIssue(key, spec) {
  const fields = ['status', 'assignee'];
  if (spec && spec.fields) for (const k of Object.keys(spec.fields.set)) if (!fields.includes(k)) fields.push(k);
  const f = await readFields(key, fields);
  if (!f || !f.status || typeof f.status.name !== 'string') throw {code: 'tool_error', message: `Jira did not return the status of ${key}.`};
  return {status: f.status.name, category: (f.status.statusCategory && f.status.statusCategory.key) || '', assignee: idOf(f.assignee), fields: f};
}

async function readLinks(key) {
  const f = await readFields(key, ['issuelinks']);
  if (!f) throw {code: 'tool_error', message: `Jira did not return the links of ${key}.`};
  return Array.isArray(f.issuelinks) ? f.issuelinks : [];
}

function jiraTime(s) {
  const t = Date.parse(String(s).replace(/([+-]\d\d)(\d\d)$/, '$1:$2'));
  if (Number.isNaN(t)) throw {code: 'tool_error', message: 'Could not read a comment time from Jira.'};
  return t;
}

function words(text) { return new Set(String(text).toLowerCase().match(/[a-z0-9]{3,}/g) || []); }

function plainText(body) {
  let text = String(body || '');
  if (/<[a-z][^>]*>/i.test(text)) text = new DOMParser().parseFromString(text, 'text/html').body.textContent || '';
  return text.replace(/\\(.)/g, '$1');
}

// Every word in order, lowercased, apostrophes kept; markdown markers, punctuation, and
// spacing dropped, since Jira's markdown round trip changes those and not the words.
function sequence(text) {
  return (String(text || '').replace(/\\(.)/g, '$1').toLowerCase().replace(/[‘’]/g, "'")
    .match(/[a-z0-9]+(?:'[a-z0-9]+)*/g) || []).join(' ');
}

// Jira returns a body as HTML when it holds media, mentions, panels, and the like.
function isRich(text) { return /<\/?(p|div|span|a|img|table|ul|ol|li|h[1-6]|br|pre|code|strong|em)\b[^>]*>/i.test(String(text || '')); }

function wordCount(text) { return (String(text || '').match(/\S+/g) || []).length; }

function overlap(a, b) {
  let shared = 0;
  for (const w of a) if (b.has(w)) shared++;
  return shared / ((a.size + b.size - shared) || 1);
}

// Comments by the viewer, made after the draft, sharing at least 80% of their words
// with it, and not already recorded for another row.
async function findComment(card, spec, myId) {
  const want = words(spec.comment);
  const since = Date.parse(spec.created) - 120000;
  const taken = new Set(DATA.claimed_comments || []);
  for (const [id, d] of decided) if (id !== card.dataset.id && d && d.comment_id) taken.add(String(d.comment_id));
  for (const f of finished.values()) if (f.comment_id) taken.add(f.comment_id);  // claimed by Claude, not yet republished
  const hits = [];
  for (let start = 0; ;) {
    const p = await call('listJiraIssueComments', {cloudId: DATA.site, issueIdOrKey: spec.key, orderBy: '-created', maxResults: 100, startAt: start, view: 'evidence'});
    const page = (p && p.data) || p || {};
    const list = Array.isArray(page.comments) ? page.comments : [];
    let older = false;
    for (const c of list) {
      if (jiraTime(c.created) < since) { older = true; continue; }
      if (!c.author || c.author.accountId !== myId || taken.has(String(c.id))) continue;
      if (overlap(want, words(plainText(c.body))) >= 0.8) hits.push(String(c.id));
    }
    if (older || page.isLast !== false || list.length === 0) break;
    start += list.length;
  }
  return hits;
}

// Rules 2 and 3 of the skill, as of now: forward along the flow only, never out of
// Blocked, Canceled, ARCHIVED, or a Done-category status, and not on someone else's ticket.
function statusPlan(spec, issue, myId) {
  if (!spec.status_to) return {move: false, note: ''};
  const to = spec.status_to;
  if (issue.status === to) return {move: false, note: `${spec.key} is already ${to}`};
  if (HALTED.includes(issue.status) || issue.category === 'done') return {move: false, note: `${spec.key} is ${issue.status}, which doesn't move`};
  const from = spec.flow.indexOf(issue.status);
  if (from < 0 || spec.flow.indexOf(to) <= from) return {move: false, note: `${issue.status} to ${to} isn't a forward move`};
  if (issue.assignee && issue.assignee !== myId) return {move: false, note: `${spec.key} is assigned to someone else`};
  const drift = spec.status_from && spec.status_from !== issue.status ? ` (drafted as ${spec.status_from})` : '';
  return {move: true, note: `${issue.status} to ${to}${drift}`};
}

// Field edits, checked against the live ticket. A field already holding the approved value
// is skipped; one still holding the value it had when drafted (base) is changed; anything
// else means someone edited it in Jira since, so the row is left for Claude. Labels are only
// ever added. Rule 3: not on someone else's ticket.
function fieldPlan(spec, issue, myId) {
  const out = {edits: [], assignee: null, lines: [], applied: [], before: {}, stop: ''};
  if (!spec.fields) return out;
  const key = spec.key, f = issue.fields || {};
  // A ticket already assigned to the person this row assigns it to is the row's own doing.
  const theirs = issue.assignee && issue.assignee !== myId;
  const reassigned = theirs && issue.assignee === idOf(spec.fields.set.assignee);
  const others = `${key} is assigned to someone else, so its fields are left for Claude.`;
  if (theirs && !reassigned) { out.stop = others; return out; }
  for (const [name, want] of Object.entries(spec.fields.set)) {
    const base = spec.fields.base[name];
    if (name === 'labels') {
      const live = Array.isArray(f.labels) ? f.labels.filter(x => typeof x === 'string') : [];
      const missing = want.filter(x => !live.includes(x));
      if (!missing.length) { out.applied.push(`labels already include ${want.join(', ')}`); continue; }
      if (theirs) { out.stop = others; return out; }
      out.edits.push({id: 'labels', value: live.concat(missing)});
      out.before.labels = live;
      out.lines.push(`Add the label${missing.length > 1 ? 's' : ''} ${missing.join(', ')} to ${key}, keeping its current labels.`);
      continue;
    }
    if (name === 'assignee') {
      const target = idOf(want), was = base == null ? null : idOf(base);
      if (issue.assignee === target) { out.applied.push('assignee already set'); continue; }
      if (issue.assignee !== was) { out.stop = `${key}'s assignee changed in Jira since the draft. Leave it for Claude.`; return out; }
      out.assignee = target;
      out.before.assignee = issue.assignee;
      out.lines.push(`Assign ${key} to the person in the draft.`);
      continue;
    }
    const raw = f[name];
    const live = typeof raw === 'string' ? raw : raw == null ? '' : null;
    if (live === null) { out.stop = `Jira returned ${key}'s ${name} in a form this page can't compare. Leave it for Claude.`; return out; }
    if (isRich(live)) { out.stop = `${key}'s ${name} has rich content (images, mentions, or panels) that this edit would drop. Leave it for Claude.`; return out; }
    if (sequence(live) === sequence(want)) { out.applied.push(`${name} already matches`); continue; }
    if (sequence(live) !== sequence(base)) { out.stop = `${key}'s ${name} changed in Jira since the draft. Leave it for Claude to redraft against the new text.`; return out; }
    if (theirs) { out.stop = others; return out; }
    out.edits.push({id: name, value: want});
    out.before[name] = live;
    out.lines.push(name === 'description'
      ? `Replace ${key}'s description with the approved text (${wordCount(want)} words; the current one has ${wordCount(live)}).`
      : `Change ${key}'s ${name} to "${want}".`);
  }
  return out;
}

function linkText(link, key) {
  const name = end => end === 'NEW' ? (key || 'the new ticket') : end;
  return link.wording ? `${name(link.inward)} ${link.wording} ${name(link.outward)}` : `${link.type} link from ${name(link.inward)} to ${name(link.outward)}`;
}

// On the new ticket, a link created with the new ticket as the inward end shows the other
// ticket as outwardIssue, and the other way round.
function hasLink(links, link) {
  const other = link.inward === 'NEW' ? link.outward : link.inward;
  const side = link.inward === 'NEW' ? 'outwardIssue' : 'inwardIssue';
  return links.some(l => l && l.type && l.type.name === link.type && l[side] && l[side].key === other);
}

// Tickets the viewer created in the project since the day before the draft, with exactly
// this summary, so a retry uses the ticket an earlier try made instead of making another.
async function findCreated(spec) {
  const t = spec.new_ticket;
  const since = new Date(Date.parse(spec.created) - 86400000).toISOString().slice(0, 10);
  const phrase = t.summary.replace(/[^\p{L}\p{N}\s]/gu, ' ').replace(/\s+/g, ' ').trim();
  const jql = `project = "${t.project}" AND reporter = currentUser() AND created >= "${since}" AND summary ~ "\\"${phrase}\\""`;
  const p = await call('searchJiraIssuesUsingJql', {cloudId: DATA.site, jql, fields: ['summary'], maxResults: 20});
  const nodes = (p && p.issues && p.issues.nodes) || [];
  return nodes.filter(n => n && n.fields && String(n.fields.summary || '').trim() === t.summary.trim()).map(n => n.key);
}

async function createTicket(t) {
  const input = {cloudId: DATA.site, projectKey: t.project, issueType: t.type, summary: t.summary, description: t.description};
  if (t.labels && t.labels.length) input.labels = t.labels;
  if (t.assignee) input.assignee = {id: idOf(t.assignee)};
  if (t.parent) input.parent = t.parent;
  const p = await call('createJiraIssue', input);
  const node = firstIssue(p);
  const key = (p && (p.key || (p.issue && p.issue.key))) || (node && node.key);
  if (!/^[A-Z][A-Z0-9]*-\d+$/.test(String(key || ''))) throw {code: 'tool_error', message: 'Jira did not return the new ticket key. Check Jira before trying again: the page looks for the ticket first.'};
  return key;
}

// Render ids start with their UTC render time, so a later render sorts higher. Ids made
// before that (16 hex characters) count as older than any timed one.
function renderTime(id) { return /^\d{8}T\d{12}-[0-9a-f]+$/.test(String(id || '')) ? String(id) : ''; }

// The page acts in Jira only while meta/render names it or an older render. It claims the
// slot when it is newer, so a session that publishes without saving the id doesn't disable
// it, and a tab left on an older render still refuses. Never judged or claimed from a cache.
async function current() {
  const snap = await db.doc('meta/render').get();
  if (snap.metadata && snap.metadata.fromCache) return false;
  const live = snap.exists ? (snap.data() || {}).id : '';
  if (live === DATA.render_id) return true;
  if (renderTime(live) >= renderTime(DATA.render_id)) return false;
  await db.doc('meta/render').set({id: DATA.render_id});
  return true;
}

function jiraError(err, write) {
  const code = err && err.code;
  if (code === 'needs_reauth') return `Reconnect ${DATA.server} in claude.ai Settings, Connectors, then try again.`;
  if (['server_not_connected', 'selection_required', 'server_not_found'].includes(code)) return 'The Atlassian connector is not connected for this page. Check claude.ai Settings, Connectors, or leave this row for Claude.';
  if (['not_in_manifest', 'approval_required', 'blocked_by_policy', 'consent_required'].includes(code)) return 'This page is not allowed to use Jira for you right now. Allow it when claude.ai asks, or leave this row for Claude.';
  if (code === 'held_export') return (err.message && String(err.message)) || 'Jira is not available on this page. Leave this row for Claude.';
  if (code === 'tool_error' || code === 'changed') return 'Jira: ' + String((err && err.message) || 'the request was refused').slice(0, 300);
  return write
    ? 'Jira did not answer clearly, so the change may or may not have gone through. Try again: the page re-reads the ticket first.'
    : 'Jira did not answer. Try again in a moment.';
}

const OUT_OF_DATE = 'This page is older than the latest version, so it can\'t apply this in Jira. Reload it, or click Leave it for Claude to save your click. If a reload doesn\'t help, ask Claude to republish the queue page.';

function stop(card, text) {
  showError(card, text);
  showLeave(card, true);
}

function duplicateNote(t, found) {
  return `More than one ${t.project} ticket you made has this summary (${found.join(', ')}). Leave it for Claude.`;
}

async function prepareTicket(card, spec) {
  const t = spec.new_ticket;
  const prior = (decided.get(card.dataset.id) || {}).created_key;
  const found = prior ? [prior] : await findCreated(spec);
  if (found.length > 1) return {stop: duplicateNote(t, found)};
  const extras = [t.labels && t.labels.length ? `labels ${t.labels.join(', ')}` : '', t.assignee ? 'assigned as drafted' : '', t.parent ? `parent ${t.parent}` : ''].filter(Boolean);
  const lines = [found.length
    ? `Use ${found[0]}, which you already created with this summary, instead of creating another.`
    : `Create a ${t.project} ${t.type}, "${t.summary}", with the description shown (${wordCount(t.description)} words)${extras.length ? ', ' + extras.join(', ') : ''}, under your account.`];
  for (const l of t.links || []) lines.push(`Link: ${linkText(l, found[0])}.`);
  return {lines, plan: {existing: found[0] || ''}};
}

async function prepare(card) {
  const spec = AUTO[card.dataset.id];
  busy(card, true);
  showError(card, '');
  showLeave(card, false);
  try {
    if (!(await current())) return stop(card, OUT_OF_DATE);
    const myId = await whoAmI();
    let lines = [];
    let plan;
    if (spec.new_ticket) {
      const tp = await prepareTicket(card, spec);
      if (tp.stop) return stop(card, tp.stop);
      lines = tp.lines;
      plan = tp.plan;
    } else {
      const issue = await readIssue(spec.key, spec);
      let commentId = '';
      if (spec.comment) {
        const hits = await findComment(card, spec, myId);
        if (hits.length === 0) return stop(card, `Your comment was not found on ${spec.key}. Post it in Jira, then click Mark posted again.`);
        if (hits.length > 1) return stop(card, `More than one of your comments on ${spec.key} matches this draft.`);
        commentId = hits[0];
        lines.push(`Record your comment on ${spec.key} as posted.`);
      }
      const fp = fieldPlan(spec, issue, myId);
      if (fp.stop) return stop(card, fp.stop);
      lines.push(...fp.lines);
      if (fp.applied.length) lines.push(`Already in Jira: ${fp.applied.join('; ')}.`);
      const sp = statusPlan(spec, issue, myId);
      if (sp.move) lines.push(`Move ${spec.key} in Jira from ${sp.note}, under your account.`);
      else if (spec.status_to) lines.push(`Leave the status alone: ${sp.note}.`);
      if (!spec.comment && fp.lines.length === 0 && !sp.move) {
        const already = fp.applied.length > 0 || (spec.status_to && issue.status === spec.status_to);
        if (!already) return stop(card, `Nothing to apply: ${sp.note}. Reject the row, or leave it for Claude.`);
        lines.push('Record this row as applied: Jira already shows the change.');
      }
      plan = {commentId, from: issue.status};
    }
    plans.set(card.dataset.id, plan);
    const list = part(card, '.confirm ul');
    list.replaceChildren(...lines.map(text => { const li = document.createElement('li'); li.textContent = text; return li; }));
    part(card, '.confirm').hidden = false;
  } catch (err) {
    stop(card, jiraError(err, false));
  } finally {
    busy(card, false);
  }
}

async function applyTicket(card, spec, plan) {
  const t = spec.new_ticket;
  // Saved first: only the owner can write here, so nobody else's click reaches Jira.
  if (!(await save(card, 'applying', plan.existing ? {created_key: plan.existing} : {}))) return;
  busy(card, true);
  let key = plan.existing;
  const notes = [];
  if (key) {
    notes.push(`used ${key}, created earlier`);
  } else {
    const found = await findCreated(spec);
    if (found.length > 1) return stop(card, duplicateNote(t, found));
    key = found[0] || await createTicket(t);
    notes.push(found[0] ? `used ${key}, created earlier` : `created ${key}`);
    if (!(await save(card, 'applying', {created_key: key}))) return stop(card, `${key} exists in Jira, but this page could not note that. Leave the rest for Claude.`);
    busy(card, true);
  }
  for (const l of t.links || []) {
    if (hasLink(await readLinks(key), l)) { notes.push(`already linked: ${linkText(l, key)}`); continue; }
    const inward = l.inward === 'NEW' ? key : l.inward;
    const outward = l.outward === 'NEW' ? key : l.outward;
    await call('executeWrite', {name: 'createJiraIssueLink', cloudId: DATA.site, inputs: {linkType: l.type, inwardIssue: inward, outwardIssue: outward}});
    if (!hasLink(await readLinks(key), l)) throw {code: 'tool_error', message: `The link "${linkText(l, key)}" did not show on ${key} as drafted. Check ${key}'s links in Jira and leave the rest for Claude.`};
    notes.push(`linked: ${linkText(l, key)}`);
  }
  plans.delete(card.dataset.id);
  await save(card, 'done', {result: DATA.base + key, created_key: key, notes});
}

async function applyNow(card) {
  const spec = AUTO[card.dataset.id];
  const plan = plans.get(card.dataset.id);
  if (!plan) return;
  part(card, '.confirm').hidden = true;
  showError(card, '');
  try {
    if (!(await current())) return stop(card, OUT_OF_DATE);
    if (spec.new_ticket) return await applyTicket(card, spec, plan);
    const myId = await whoAmI();
    const issue = await readIssue(spec.key, spec);
    const fp = fieldPlan(spec, issue, myId);
    if (fp.stop) return stop(card, fp.stop);
    const sp = statusPlan(spec, issue, myId);
    if (sp.move && issue.status !== plan.from) throw {code: 'changed', message: `${spec.key} is now ${issue.status}, not ${plan.from}. Try again to check it afresh.`};
    // Saved first: only the owner can write here, so nobody else's click reaches Jira.
    // The values being replaced are kept with it, as an undo copy.
    const claim = plan.commentId ? {comment_id: plan.commentId} : {};
    if (!(await save(card, 'applying', {before: fp.before, ...claim}))) return;
    busy(card, true);
    const notes = plan.commentId ? ['comment found on the ticket'] : [];
    if (sp.move) {
      await call('transitionJiraIssue', {cloudId: DATA.site, issueIdOrKey: spec.key, targetStatus: {name: spec.status_to}});
      notes.push(`moved ${spec.key} from ${sp.note}`);
    } else if (spec.status_to) {
      notes.push(`status left alone: ${sp.note}`);
    }
    if (fp.edits.length || fp.assignee) {
      const input = {cloudId: DATA.site, issueIdOrKey: spec.key};
      if (fp.edits.length) input.fields = fp.edits;
      if (fp.assignee) input.assignee = {id: fp.assignee};
      await call('editJiraIssue', input);
      notes.push(`updated ${spec.key}: ${fp.edits.map(e => e.id).concat(fp.assignee ? ['assignee'] : []).join(', ')}`);
    }
    notes.push(...fp.applied);
    plans.delete(card.dataset.id);
    await save(card, 'done', {result: DATA.base + spec.key + (plan.commentId ? '?focusedCommentId=' + plan.commentId : ''),
                              notes, before: fp.before, ...claim});
  } catch (err) {
    stop(card, jiraError(err, true));
  } finally {
    busy(card, false);
  }
}

function onClick(card, act) {
  const editor = part(card, '.editor');
  if (act === 'approve' || act === 'reject' || act === 'posted') return save(card, act);
  if (act === 'posted-here') return save(card, 'posted', {approved: true});
  if (act === 'undo') return undo(card);
  if (act === 'copy') return copy(card);
  if (act === 'edit') { editor.hidden = false; part(editor, 'textarea').focus(); return; }
  if (act === 'cancel') { editor.hidden = true; return; }
  if (act === 'approve-edit') {
    const text = part(editor, 'textarea').value.trim();
    const original = part(card, 'pre.comment').textContent.trim();
    if (!text) return showError(card, 'The wording is empty. Reject the draft instead, or cancel.');
    return save(card, 'approve', text === original ? {} : {comment: text});
  }
  if (!jira || !AUTO[card.dataset.id]) return;
  if (act === 'prepare' || act === 'retry') return prepare(card);
  if (act === 'apply-now') return applyNow(card);
  if (act === 'cancel-apply') { part(card, '.confirm').hidden = true; plans.delete(card.dataset.id); return; }
  if (act === 'leave') {
    if (card.dataset.state !== 'pending') return save(card, 'posted');
    return card.dataset.comment === '1' ? save(card, 'posted', {approved: true}) : save(card, 'approve');
  }
}

cards.forEach(card => card.addEventListener('click', ev => {
  const b = ev.target.closest('button[data-act]');
  if (b && db) onClick(card, b.dataset.act);
}));

allBtn.addEventListener('click', async () => {
  allBtn.disabled = true;
  for (const c of cards.filter(approvable)) await save(c, 'approve');
  allBtn.disabled = false;
});

function enableJira(found) {
  jira = found;
  for (const card of cards) {
    if (!AUTO[card.dataset.id]) continue;
    card.querySelectorAll('.jira').forEach(b => b.hidden = false);
    card.querySelectorAll('.nojira').forEach(b => b.hidden = true);
  }
  paintAll();
}

const use = name => (window.claude ? claude.use(name) : Promise.resolve(null));

use('db').then(found => {
  if (!found) return;
  db = found;
  db.collection('decisions').onSnapshot(snap => {
    clearTimeout(noDb);
    decided.clear();
    for (const doc of snap.docs) {
      const v = doc.data();
      const id = String(doc.id ?? (v && v.id));
      if (v && typeof v === 'object') decided.set(id, v);
    }
    paintAll();
  }, () => {
    clearTimeout(noDb);
    db = null;
    note.textContent = 'Saved decisions could not be loaded. Approve by number in the Claude Code chat.';
    paintAll();
  });
  current().catch(() => {});  // claim meta/render if this is the newest render
  if (Object.keys(AUTO).length === 0) return;
  use('mcp').then(async found => {
    if (!found) return;
    const listed = await found.listTools(DATA.server);
    if (listed.servers.some(s => s.server === DATA.server)) enableJira(found);
  }).catch(() => {});
}).catch(() => {});
}"""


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
    if args.command == "add":
        drafts = json.load(sys.stdin)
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
            sys.exit(f"no queue item numbered {args.id}")
        print(item.get("comment") or "")
        print(PICKUP_REMINDER, file=sys.stderr)
    elif args.command == "render":
        out = args.out.expanduser() / "index.html"
        out.parent.mkdir(parents=True, exist_ok=True)
        config = load_settings()
        render_id = f"{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%S%f}-{secrets.token_hex(4)}"  # sorts by time; see PAGE_SCRIPT current()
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
