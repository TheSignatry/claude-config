# Plan notes

Each piece of work has a plan note: a Markdown file that holds the working notes, the decisions, and a log of what went to Jira. Both Jira skills read and update it. If the user's own instructions already say how plan notes work (where they live, their template, when they're made), follow those, and use this file only for what they leave out.

## Where they are

Run `python3 scripts/settings.py notes-dir` in the `jira-ticket-flow` skill folder. It prints the notes folder as an absolute path, or `none`. With `none`, skip every plan-note step in both skills: draft the Jira change only.

Plans live at `{notes folder}/{project}/Plans/YYYY-MM-DD - {KEY} {Title}.md`, in Title Case. The project is the repo's directory name. Use an existing project folder whose name matches it ignoring case and dashes vs underscores, rather than making a second one. A ticket that spans repos has one plan, in the folder of the repo with the most work.

## Finding a ticket's plan

The ticket is the row's `ticket`. For a `NEW-n` row, it is the ticket the new one comes from: the other end of its link, or else its `parent`. Search every `{notes folder}/*/Plans/*.md`, in this order, and stop at the first that gives exactly one plan:

1. the queue row's `plan`;
2. a plan whose `branches` holds the current branch and whose `jira` holds that ticket's URL. PR sync covers every ticket, whatever branch is checked out, so the branch alone never decides;
3. a plan whose `jira` holds that ticket's URL and nothing else. Match the whole URL, so `PROJ-12` never matches `PROJ-123`. Plans that list several tickets (a release or an epic) never match this way.

If none matches, or more than one does, ask the user which plan it is. Never guess.

## Creating one

Only at the `plan` moment, when no plan matches. At other moments with no plan, say so once and go on without one.

Copy `{notes folder}/_templates/Plan Template.md` if it exists, else `assets/plan-template.md` in the skill folder. Fill in every `{{...}}` placeholder before saving. Create and change plan notes with the Write and Edit tools, never shell redirection, so editor hooks still see them. No Restricted data (IT15) goes in a plan.

## What the skills keep in it

Frontmatter:

- `status`: draft, open (has an unanswered decision), active, blocked, done, superseded, or abandoned.
- `jira` and `prs`: lists of full ticket and PR URLs. A created `new_ticket` row adds its ticket. A `pr-sync` row adds its PR.
- `branches`: one `{repo} {branch}` per line.
- `jira_changes`: one line: the last post, and what comes next.

Sections:

- **Jira**: the log, newest first: the date, the queue number, what was drafted or posted, and the comment link.
- **Open questions**: questions waiting on someone.
- **Decisions**: `YYYY-MM-DD: what was decided, and why in a line`, plus the Jira link if one was posted.

A queue row's `plan` is the note's path relative to the notes folder, such as `example-api/Plans/2026-12-03 - PROJ-150 Retry Uploads.md`.
