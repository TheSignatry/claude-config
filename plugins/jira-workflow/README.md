# jira-workflow

Two Claude Code skills that keep Jira tickets in step with the work on them. Claude drafts the updates and queues them on a private review page. A person approves each one and posts the comments by hand. Approved status moves, field edits, and new tickets are made after that.

- `skills/jira-ticket-flow`: drafts ticket updates at fixed moments (work started, plan agreed, progress, a question for a teammate, a decision, split, blocked, done), keeps the review queue and its page, and runs a drift check across Jira, GitHub, and plan notes.
- `skills/jira-pr-sync`: drafts a comment and a forward status move for each pull request that opened, merged, or closed.
- `rules/jira-rules.md`: the always-on rules these skills assume, given to Claude at each session start by `hooks/session_start.py`.

It sits outside `skills/`, so the org-skill budget and packaging scripts don't read it. `lint_skills.py` and `final_qa.py` run the IT15 scan and the test-fixture name check over it, and `final_qa.py` runs `tests/`.

## First run and configuration

At the first session after install, Claude offers to run setup (`/jira-workflow:jira-ticket-flow setup`) once it has answered your first request. Setup asks for your name, repos folder, and where plan notes go, proposes your Jira site, projects, workflows, GitHub org, and repos' branches, and saves nothing until you confirm. It asks for no passwords or tokens. Say no and the offer stops; run the command any time later.

Each person's settings live in `~/.claude/state/jira-ticket-flow/settings.json`, outside the plugin, so they are never committed or overwritten by an update: your name (for the disclosure line on comments), Jira site, GitHub org, repos folder, where your plan notes go (optional), each project's status flow, and each repo's dev and release branches. Optional: the Atlassian connector's name, if it isn't "Atlassian MCP", and per repo, an umbrella ticket for pull requests that name no ticket and labels for its new tickets. `skills/jira-ticket-flow/settings.example.json` shows the shape. Both skills read it through `skills/jira-ticket-flow/scripts/settings.py`, which stops with a message naming the problem when the file is missing or incomplete.

## Requirements

Claude Code with the Atlassian connector, the GitHub CLI (`gh`) signed in, and Python 3. The review page also needs the claude-artifacts connector. Without `git` and `gh` on the PATH, the session-start hook stays silent: no rules and no setup offer.

## Build and upload

Build the upload zip from a commit, never from the folder: `git archive` takes only tracked files, so caches and editor files stay out, and `.gitattributes` leaves out `tests/`. From the repo root, on the commit to ship:

```bash
version=$(python3 -c "import json; print(json.load(open('plugins/jira-workflow/.claude-plugin/plugin.json'))['version'])")
git archive --format=zip -o "jira-workflow-$version.zip" HEAD:plugins/jira-workflow
zipinfo -1 "jira-workflow-$version.zip"
```

Check the listing before uploading: `.claude-plugin/plugin.json` at the top, then `hooks/`, `rules/`, `skills/`, and this README, with no `tests/`. An Owner uploads the zip in claude.ai Organization settings. Run `claude plugin validate plugins/jira-workflow` first.

On the first upload, check that it accepts the `argument-hint` key both SKILL.md files use (if it doesn't, move that text into the skill body), and that a new Claude Code session gets the Jira rules from the hook.

## Updating

Raise `version` in `.claude-plugin/plugin.json`, commit, build the zip as above, and have an Owner upload it over the old one. Each person's settings, queue, and queue page live outside the plugin (`~/.claude/state/jira-ticket-flow/` and their claude.ai account), so an update keeps them.

Every uploaded version is kept, and members get the one marked Current: to roll back, mark the previous version Current. A file can't be removed from past versions without deleting the plugin and adding it again, so check the zip listing before every upload.

## Uninstalling

Removing the plugin leaves three things behind:

- **The state folder**, `~/.claude/state/jira-ticket-flow/`: `settings.json`, `queue.json`, `artifact.json`, and `setup-declined` if setup was turned down. Delete the folder to remove them.
- **The queue page**, an artifact in the person's claude.ai account (its link is in `artifact.json`). It can still change Jira through their Atlassian connector when opened, so delete it in claude.ai.
- **Comments and changes already made in Jira**, which stay as they are.
