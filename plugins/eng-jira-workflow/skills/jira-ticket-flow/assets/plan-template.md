---
type: plan
project: {{Project Name}}
status: draft
created: {{date}}
summary: One line, at most about 120 characters - what this plan does and where it stands.
jira: []
prs: []
branches: []
jira_changes: ""
release:
---

# Plan: {{Plan Title}}

## Jira

Ticket, its current status, and its parent or epic. Then the log, newest first: date, queue number, what was drafted or posted, and the comment link. List drafts still waiting for approval here too.

## Goal

One paragraph: what are we trying to accomplish and why.

## Constraints

- Existing conventions / docs this must respect
- Performance, compatibility, deadlines

## Approach

Step-by-step plan. Each step concrete enough to act on.

1. …
2. …

## Open questions

- Things we're unsure about and need to decide. Questions only a teammate can answer go to the ticket as a question comment (`/eng-jira-workflow:jira-ticket-flow question`). Once one is resolved, move it to "Decisions".

## Decisions

- YYYY-MM-DD: what we decided, and why in a line. Add the Jira comment link if it was posted (only team-facing decisions are).

## Files likely to change

- `path/to/file.ts` — why

## Verification

How we'll know the work is done and correct (tests, manual checks, screenshots).
