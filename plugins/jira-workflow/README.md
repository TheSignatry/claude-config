# jira-workflow (work in progress)

Two Claude Code skills that keep Jira tickets in step with the work on them. Claude drafts the updates and queues them on a private review page. A person approves each one and posts the comments by hand. Approved status moves, field edits, and new tickets are made after that.

- `skills/jira-ticket-flow`: drafts ticket updates at fixed moments (work started, plan agreed, progress, a question for a teammate, a decision, split, blocked, done), keeps the review queue and its page, and runs a drift check across Jira, GitHub, and plan notes.
- `skills/jira-pr-sync`: drafts a comment and a forward status move for each pull request that opened, merged, or closed.
- `rules/jira-rules.md`: the always-on rules these skills assume, given to Claude at each session start by `hooks/session_start.py`.

This folder is the starting point for packaging the skills as one plugin; it is not installable yet. It sits outside `skills/`, so the org-skill budget and packaging scripts don't read it. `lint_skills.py` and `final_qa.py` run the IT15 scan and the test-fixture name check over it, and `final_qa.py` runs `tests/`.

## First run and configuration

At the first session after install, Claude offers to run setup (`/jira-workflow:jira-ticket-flow setup`) once it has answered your first request. Setup asks for your name, repos folder, and where plan notes go, proposes your Jira site, projects, workflows, GitHub org, and repos' branches, and saves nothing until you confirm. It asks for no passwords or tokens. Say no and the offer stops; run the command any time later.

Each person's settings live in `~/.claude/state/jira-ticket-flow/settings.json`, outside the plugin, so they are never committed or overwritten by an update: your name (for the disclosure line on comments), Jira site, GitHub org, repos folder, where your plan notes go (optional), each project's status flow, and each repo's dev and release branches. `skills/jira-ticket-flow/settings.example.json` shows the shape. Both skills read it through `skills/jira-ticket-flow/scripts/settings.py`, which stops with a message naming the problem when the file is missing or incomplete.

## Requirements

Claude Code with the Atlassian connector, the GitHub CLI (`gh`) signed in, and Python 3. The review page also needs the claude-artifacts connector.
