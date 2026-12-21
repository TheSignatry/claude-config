# eng-jira-workflow

Two Claude Code skills that keep Jira tickets in step with the work on them. Claude drafts the updates into a private review page, the Jira update queue, and stops there. On that page the person approves, rejects, or edits each one and posts the comments by hand, or turns on the page's "Post approved comments for me" switch and lets the page post each approved comment when they click Apply now; the page then checks each post and makes the approved status moves, field edits, and new tickets through their own Atlassian connector. The switch is per person and starts off, and a comment with an @mention always stays by hand, since posted by the page it would notify nobody.

- `skills/jira-ticket-flow`: drafts ticket updates at fixed moments (work started, plan agreed, progress, a question for a teammate, a decision, split, blocked, done), queues them on the review page, records what the page finished in plan notes, and runs a drift check across Jira, GitHub, and plan notes.
- `skills/jira-pr-sync`: drafts a comment and a forward status move for each pull request that opened, merged, or closed.
- `rules/jira-rules.md`: the always-on rules these skills assume, given to Claude at each session start by `hooks/session_start.py`.

## First run and configuration

At the first session after install, Claude offers to run setup (`/eng-jira-workflow:jira-ticket-flow setup`) once it has answered your first request. Setup asks for your name, repos folder, and where plan notes go, proposes your Jira site, projects, workflows, GitHub org, and repos' branches, and saves nothing until you confirm. It asks for no passwords or tokens. Say no and the offer stops; run the command any time later.

Each person's settings live in `~/.claude/state/jira-ticket-flow/settings.json`, outside the plugin, so they are never committed or overwritten by an update: your name (for the disclosure line on comments), Jira site, GitHub org, repos folder, where your plan notes go (optional: a Markdown folder, or Claude Docs with one private doc per plan), each project's status flow, and each repo's dev and release branches. Optional: the Atlassian connector's name, if it isn't "Atlassian MCP", and per repo, an umbrella ticket for pull requests that name no ticket and labels for its new tickets. `skills/jira-ticket-flow/settings.example.json` shows the shape. Both skills read it through `skills/jira-ticket-flow/scripts/settings.py`, which stops with a message naming the problem when the file is missing, incomplete, or has a bad value.

## Requirements

Claude Code with the Atlassian and claude-artifacts connectors, the GitHub CLI (`gh`) signed in, and Python 3. The queue lives in the review page's database, so without claude-artifacts nothing can be queued: Claude gives each update as a change to make in Jira by hand. Without `git` and `gh` on the PATH, the session-start hook stays silent: no rules and no setup offer. The queue page's declaration includes the connector's `addOrEditJiraIssueComment`, which the page calls only to post an approved comment with the person's switch on, never to edit one, and its `executeWrite`, which can make any non-destructive Atlassian write; the page uses it only for `createJiraIssueLink`, to make a new ticket's links, and `tests/test_jira_queue.py` checks that. Plan notes in Claude Docs also need the Claude Docs connector; Claude keeps an index of those docs in `plan-docs.json` in the state folder, rebuilt from the docs when it goes missing. Two sessions changing plans at the same moment can drop one index update, and the next rebuild restores it.

## Build and upload

Build the upload zip from a commit, from the repo root:

```bash
python3 skills/package_plugin.py eng-jira-workflow --dry-run   # any time: build, check, discard
python3 skills/package_plugin.py eng-jira-workflow             # after committing
```

It refuses a plugin that fails lint or has uncommitted changes, zips only tracked files (no `tests/` or `_exclude/`), and writes `plugins/eng-jira-workflow/eng-jira-workflow-{version}.zip` (git ignores it). It prints the listing and a SHA-256: check the listing before uploading, with `.claude-plugin/plugin.json` at the top, then `hooks/`, `rules/`, `skills/`, and this README. It runs `claude plugin validate` when the `claude` CLI is installed; if it says it didn't, run that yourself first. An Owner uploads the zip in claude.ai Organization settings.

On the first upload, check that it accepts the `argument-hint`, `version`, and `release_date` keys both SKILL.md files use (if it rejects `argument-hint`, move that text into the skill body), and that a new Claude Code session gets the Jira rules from the hook.

## Updating

Raise `version` in `.claude-plugin/plugin.json` and in both SKILL.md files, set the release date in all three (`metadata.release_date` in plugin.json, `release_date` in each SKILL.md), and add an entry at the top of `_exclude/CHANGELOG.md` (newest first, one `## {version} — {date}` heading per release; it stays out of the zip). `tests/test_versions.py` checks that they agree. Rule 9 of `jira-ticket-flow` and rule 7 of `jira-pr-sync` are one rule in two forms: change both together. Then commit, build the zip as above, and have an Owner upload it over the old one. Each person's settings, queue, and queue page live outside the plugin (`~/.claude/state/jira-ticket-flow/` and the queue page's own database in their claude.ai account), so an update keeps them. A new version that changes the page's code or declaration reaches each person the next time Claude queues for them: `prepare` sees the page was built from other code, and Claude declares and publishes it again. A rollback reaches them the same way. After an update or a rollback, tell people to restart any open Claude Code sessions: a session started on the other version can keep running it, and the two versions then republish the queue page in turn each time they queue, so open page tabs keep asking to be reloaded.

Every uploaded version is kept, and members get the one marked Current: to roll back, mark the previous version Current. A file can't be removed from past versions without deleting the plugin and adding it again, so check the zip listing before every upload.

## Uninstalling

Removing the plugin leaves these behind:

- **The state folder**, `~/.claude/state/jira-ticket-flow/`: `settings.json`, `artifact.json`, `plan-docs.json` if plan notes are in Claude Docs, and `setup-declined` if setup was turned down. Delete the folder to remove them.
- **Plan docs**, if plan notes are in Claude Docs: they stay in the person's claude.ai account, as their own docs.
- **The queue page**, an artifact in the person's claude.ai account (its link is in `artifact.json`), with the queue in its database. It can still change Jira through their Atlassian connector when opened, so delete it in claude.ai.
- **Comments and changes already made in Jira**, which stay as they are.
