# Changelog — eng-jira-workflow

Changes to the plugin, newest first, one heading per release. The plugin is versioned as one unit: `version` and the release date (`metadata.release_date` in `.claude-plugin/plugin.json`, `release_date` in both skills' SKILL.md frontmatter) move together.

## 0.1.0 — 2026-12-14

Initial release. Two skills, `jira-ticket-flow` and `jira-pr-sync`, packaged from the personal Jira workflow, with a SessionStart hook that loads the Jira rules each session, per-person settings in `~/.claude/state/jira-ticket-flow/settings.json`, and the Jira update queue page. Plan notes go to a Markdown folder or to Claude Docs (one private doc per plan, with a local index kept by `plan_docs.py`), or nowhere. The plan-docs index writes through a per-process temp file, so two sessions updating it at once don't crash.
