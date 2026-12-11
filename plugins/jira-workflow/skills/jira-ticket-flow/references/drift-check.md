# `status`: the drift check

For the project (or one ticket), gather:

- the open plans' `jira`, `branches`, and `prs`. Open plans have `status` draft, open, active, or blocked: `grep -lE '^status: (draft|open|active|blocked)$' {notes folder}/*/Plans/*.md`, with the folder from `python3 scripts/settings.py notes-dir`. With `none`, skip this and the plan checks below;
- each ticket's status and assignee (one `searchJiraIssuesUsingJql` with `key in (...)`);
- the user's open tickets in the configured projects: `assignee = currentUser() AND statusCategory != Done AND project in (...)`;
- `gh pr list --author @me --state all --limit 30` in each repo, and the local ticket branches (`git branch --list`).

Report mismatches as a short list, and fix nothing outside the queue:

- the current branch's ticket isn't in its plan's `jira`;
- a PR has merged but the ticket hasn't moved (offer `/jira-workflow:jira-pr-sync`);
- a plan is active but its ticket is Done or Canceled, or the reverse;
- a ticket assigned to the user is In Progress but has no plan, branch, or PR;
- a ticket branch has commits but no PR, and nothing new in 14 days. Branches with no commits of their own are skipped.

To match a branch or plan that has no key to a ticket, run the open-ticket JQL above and match on summary. Never guess.
