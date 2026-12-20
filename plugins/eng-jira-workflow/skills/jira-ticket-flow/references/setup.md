# Setup

Setup writes the person's settings: `~/.claude/state/jira-ticket-flow/settings.json`, through `scripts/settings.py` in the skill folder. It asks for what only the person knows, proposes the rest from Jira, GitHub, and their repos folder, and saves nothing until they confirm. It never asks for a password, token, or other credential: Jira goes through the Atlassian connector and GitHub through `gh`. Don't save Restricted data (IT15).

Start with one or two sentences on what this is for: drafting Jira updates the person approves before anything reaches Jira. Then run `python3 scripts/settings.py show`. If settings exist, this is a rerun: show what's saved in plain words, and change only what the person corrects.

If the person doesn't want to set up now, run `python3 scripts/settings.py decline` and stop. The offer at session start stops until they run setup.

## 1. Ask

- **Name**, as it should appear at the end of AI-drafted comments: "Drafted with AI assistance (Claude Code) and reviewed by {name}."
- **Repos folder**: where their git clones live. Propose the parent folder of the current repo, if there is one.
- **Where plan notes go** (`references/notes.md`), one of three:
  - a folder of Markdown files (`notes_dir`). Suggest `~/Documents/Plan Notes`. It must be an absolute path and not inside a git repo, since repos stay clean;
  - Claude Docs, one private doc per plan (`"plan_docs": true`). Offer it only when the Claude Docs and claude-artifacts connectors are both loaded in this session;
  - none: leave both keys out.

## 2. Find, then propose

Work these out, then show them together in step 3. Don't ask one by one.

- **Jira site**: `getAccessibleAtlassianResources`. If there are several sites, the person picks one. Save its host name (`example.atlassian.net`) as `jira_site`.
- **Projects**: list the projects the person can see (find the operation with `discover`, run it through `executeRead`). The person picks the ones they work in. Say that PRs and tickets in a project left out are skipped.
- **Workflow per picked project**: list the project's statuses with their status category (find it with `discover`). Propose a `flow`: to-do statuses first, then in-progress, then done, leaving out statuses like Blocked, Canceled, or Archived. Propose `in_progress`, `review`, and `done` from it: the first in-progress status, the last in-progress status, and the first done status. Read it back as one line, such as "To Do → In Progress → Review → Done (review: Review)". The person corrects the order and the three roles. Say that statuses outside the flow never move, and that the queue page shows each move as "From → To" before anything changes.
- **GitHub org**: `gh api user --jq .login` and `gh api user/orgs --jq '.[].login'`. If there are several orgs, the person picks one as `github_owner`.
- **Repos**: every git repo directly under the repos folder whose `origin` is in that org (`git -C {repo} remote get-url origin`). List each repo once: skip a worktree or second clone whose `origin` is already listed, keeping the folder whose `.git` is a folder. For each, propose:
  - `dev_branch`: from `git -C {repo} branch -r`, a branch named `dev`, `develop`, or `staging`, else one with "dev" in its name;
  - `release_branch`: the repo's default branch (`gh repo view {owner}/{repo} --json defaultBranchRef --jq .defaultBranchRef.name`).

  A repo with no dev branch to propose is shown with a blank for the person to fill or drop.

## 3. Confirm

Show one summary: the name, repos folder, where plan notes go, Jira site, GitHub org, each project's flow line, and one table of repos (repo, dev branch, release branch). Below it, ask two optional questions in one line each:

- Does any repo have an umbrella ticket for pull requests that name no ticket (`default_ticket`, such as a data pipeline repo)?
- Are there labels new tickets for a repo should get (`labels`)?

The person corrects what's wrong in one reply. Apply the corrections and show only what changed.

## 4. Save

Write the confirmed settings as JSON to a scratchpad file and run `python3 scripts/settings.py save --in {file}`. Its shape (see `settings.example.json` in the skill folder):

```json
{"name": "...", "jira_site": "example.atlassian.net", "github_owner": "example-org", "repos_root": "~/repos",
 "notes_dir": "~/Documents/Plan Notes",
 "projects": {"PROJ": {"flow": ["To Do", "In Progress", "Review", "Done"],
                       "in_progress": "In Progress", "review": "Review", "done": "Done"}},
 "repos": {"example-api": {"dev_branch": "dev", "release_branch": "main"}}}
```

Leave out `default_days` (14) and `connector` ("Atlassian MCP") unless the person's differ. `connector` is the Atlassian connector's name as their claude.ai settings show it, and the queue page looks it up by that exact name. Propose it from the prefix of the Atlassian tools you can call, reading underscores as spaces (`mcp__claude_ai_Atlassian_MCP__getJiraIssue` gives "Atlassian MCP"), and ask the person to confirm it in claude.ai Settings > Connectors, since the prefix drops punctuation. If `save` refuses, it names the problem: fix it with the person and save again. If a rerun changed `connector` and `artifact.json` exists, publish the queue page again now (`references/queue.md`, "The page itself", steps 1 to 4, or step 5 if the artifact is gone): until then, the page looks for the old name. Then say it's done, and that `/eng-jira-workflow:jira-pr-sync --dry-run` is a safe first try.

## Adding repos later

When `/eng-jira-workflow:jira-pr-sync` reports `unconfigured_repos`, offer to add them: run step 2's repo proposal for just those repos, confirm them in one table, merge them into the saved settings, and save.
