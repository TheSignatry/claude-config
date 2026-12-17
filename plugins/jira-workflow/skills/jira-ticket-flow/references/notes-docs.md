# Plan notes in Claude Docs

Used when `python3 scripts/settings.py notes` prints `claude-docs`. Each plan is one doc in the person's Claude Docs, private to them until they share it. What a plan keeps is in `notes.md`, "What the skills keep in it"; this file says where it lives and how Claude writes it. The doc is the truth. `scripts/plan_docs.py` keeps an index of the person's plan docs, a cache that lets the skills find them, since Claude Docs can't list or search docs (`--help` lists its commands).

## Before any plan step

- Plan docs need the Claude Docs connector (`batch`, `read`, `update`, `guide`) and the claude-artifacts connector (`list_artifacts`, `list_types`, `create_from_type`). If either isn't loaded (the connector is off, or the session signed in with a setup token, which loads no claude.ai connectors), say so once and skip every plan step for the session: draft the Jira change only.
- Read the connector's `guide` (`topic.index`) before the first doc call of a session, and `topic.editing` before changing a table's rows. How each edit is written comes from there, not from this file.

## Finding a ticket's plan

1. Run `python3 scripts/plan_docs.py find --ticket {ticket URL}`, adding `--branch "{repo} {branch}"` for the current branch and `--plan {link}` for the queue row's `plan`. It applies `notes.md`'s three rules.
2. `no-index`: rebuild the index (below), then find again.
3. A link: read that doc's Details table, and correct the index from it (`set`, `add-to`) where they differ. If the read fails because the doc is gone, run `plan_docs.py set {link} --status gone`, tell the person, and go on as with no plan.
4. `none` or `several`: as `notes.md` says, ask which plan it is; never guess.

## Rebuilding the index

Run this when `find` or `open` prints `no-index`, or when `plan_docs.py` says to rebuild. `list_artifacts` with `query` `Plan: `, every page (`query` can't be combined with `type`). Keep the entries whose `rel` is `mine`, whose `type_title` is `Docs`, and whose title starts `Plan: `, and read each one's Details table: the doc's read gives its tab's body, whose outline shows the table's id as the first table. Write them to a scratchpad file as a JSON list of `{"slug", "url", "title", "project", "status", "jira", "branches", "prs"}` and run `plan_docs.py rebuild --from {file}`.

## Creating one

Only at the `plan` moment, when `find` gives no plan. First check `list_artifacts` with `query` `Plan: {KEY} ` for an entry of the person's own (`rel` `mine`). If one exists, it is the plan: rebuild the index rather than make a second doc.

1. `create_from_type` with the Docs type and the title `Plan: {KEY} {Title}`, or `Plan: {Title}` before the ticket exists. The person chose Claude Docs for plan notes in setup, so this is their request for the doc.
2. Bind and fill it in one `batch`, with `container.create` naming the title and the new artifact's link, as the guide says. No one is watching it fill, so the whole plan goes in this call. In order:
   - the title and the guide's byline;
   - a Details table, one row per field: Status (`draft` for now), Project, Jira (ticket links), PRs, Branches (`{repo} {branch}`), and Jira changes;
   - the sections of `assets/plan-template.md`, without its frontmatter and with every placeholder filled. The Jira log is a table (date, queue number, what was drafted or posted, link), newest first.
3. A second `batch` on the doc makes Status a dropdown chip: it creates the Status enum (draft, open, active, blocked, done, superseded, abandoned), then replaces the Status cell with its chip. The birth call can't do this, because its enum would come after the table that uses it.
4. Run `plan_docs.py add --slug {slug} --url {link} --title {title} --project {project}`, plus `--ticket {ticket URL}` when the ticket exists.
5. Give the person the link once. Claude Code can't open it on their screen.

## Changing one

- Read its Details table first. Anything the person changed there wins: correct the index from it.
- A change to status, tickets, PRs, branches, or Jira changes goes in the Details table, then in the index (`set`, `add-to`). A new status replaces the Status cell with a chip of the same enum (its id is on the chip in the read). A new title is a doc rename and `set --title`.
- A Jira log entry is a new row at the top of the log table. Decisions and open questions go in their sections.
- If an edit is refused because the doc changed since the read, the person's edit wins: read again and try once more, then tell them.
- Never delete a doc, and never remove what someone else wrote in one. No Restricted data (IT15).
