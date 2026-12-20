#!/usr/bin/env python3
"""SessionStart hook: give Claude the Jira rules, and offer setup when the settings can't be used.

Claude Code runs it at every session start (startup, resume, clear, compact, fork) with the
event as JSON on stdin. It prints the context for Claude as JSON. The rules come every time,
since /clear and compaction drop them. The setup offer comes only on a fresh start, only
while the settings are missing or broken, and not after the person turned it down
(settings.py decline). Without git and gh the skills can't run (claude.ai, Cowork), so the
hook says nothing at all.
"""

import json
import shutil
import sys
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN / "skills" / "jira-ticket-flow" / "scripts"))
import settings  # noqa: E402

RULES = PLUGIN / "rules" / "jira-rules.md"
SETUP_OFFER = """
## eng-jira-workflow setup

The Jira skills can't run yet: {problem}. After you answer the user's first request (never in
place of it), offer once to set them up with `/eng-jira-workflow:jira-ticket-flow setup`. It takes a
few minutes, asks for no passwords or tokens, and saves nothing until they confirm. If they say
no, run `python3 {scripts}/settings.py decline` so the offer stops.
"""


def context(source: str) -> str:
    if not (shutil.which("git") and shutil.which("gh")):
        return ""
    text = RULES.read_text(encoding="utf-8")
    if source == "startup" and not settings.DECLINED.exists():
        try:
            settings.load()
        except settings.SettingsError as error:
            text += SETUP_OFFER.format(problem=error, scripts=PLUGIN / "skills" / "jira-ticket-flow" / "scripts")
    return text


def main() -> None:
    try:
        event = json.load(sys.stdin)
    except json.JSONDecodeError:
        event = {}
    text = context(event.get("source", "") if isinstance(event, dict) else "")
    if text:
        json.dump({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}, sys.stdout)


if __name__ == "__main__":
    main()
