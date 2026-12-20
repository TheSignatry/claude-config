#!/usr/bin/env python3
"""Lint and validate Signatry Claude Skill packages under skills/.

For every immediate subdirectory of skills/ (each a skill package), checks:

  1. SKILL.md exists and its frontmatter validates against
     ../schemas/skill-schema.json (required: name, description, version,
     release_date). Edit that file, not this script, to change required
     fields.
  2. Description quality heuristics per Anthropic's guidance that a
     description must clearly signal WHEN Claude should use the skill.
     Vague descriptions are flagged as warnings for human review, not
     hard failures.
  3. Markdown link integrity: relative [text](path) links must resolve,
     and any references/<file> path named in SKILL.md must exist. A
     mentioned assets/ or scripts/ path that doesn't exist in the skill is
     an informational warning (it may belong to a different skill/tool) —
     to mark a specific one as expected/acceptable, add an entry
     {"path": ..., "reason": ...} to lint_allowlist.json under that skill's
     name. A non-empty reason is required per entry (explain *why* the
     path is expected, not just that it is) — entries missing one, and
     entries that no longer appear anywhere in the skill's text (stale),
     are both flagged.
  4. A Restricted-data scan (per IT15) of every UTF-8 file in the skill,
     whatever its suffix (images, fonts, and other binaries are skipped,
     as is a file git ignores that package_skill.py also leaves out, such
     as a local .env or anything in state/):
     SSNs, payment card numbers, bank/account/routing numbers, and
     credentials/keys/private-key blocks. Any hit hard-fails the build.
     Matched values are never printed in full, only masked.

Plugins under plugins/ (next to skills/) get the Restricted-data scan and
the test-fixture name check only: they are not skill packages, so the
frontmatter, link, and changelog checks don't apply.

Usage:
  python3 skills/lint_skills.py [--path skills] [--strict] [--json]

Exit codes:
  0 - no errors or restricted-data findings (warnings may still print)
  1 - one or more errors, or any restricted-data finding
      (also returned for warnings when --strict is passed)
"""
import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

SEVERITY_ERROR = "ERROR"
SEVERITY_WARNING = "WARNING"
SEVERITY_CRITICAL = "CRITICAL"  # restricted-data findings (IT15)

TEXT_EXTS = {".md", ".py", ".json", ".txt", ".yaml", ".yml", ".js", ".ts", ".sh", ".svg"}
# A skill's state/ directory is one person's runtime data, never shippable: the
# acos-aboutme profile is a full org chart with real staff, VIP and partner
# names and email addresses, and acos-email-sort's ledger and summaries carry
# external sender addresses and live mailbox message IDs. Before this rule,
# acos-aboutme-0.4.zip and acos-email-sort-0.5.zip shipped 108 unique addresses
# between them, and a zip is exactly what gets uploaded for org-wide deployment.
#
# Keep the empty directory itself, so a fresh install has the folder but no
# data — which is also what makes enrollment fire, since every acos skill
# detects "not enrolled yet" by the absence of its state file.
#
# Deliberately generic rather than acos-specific: contact-research also creates
# a runtime state/ (scripts/init_run.py --run-dir state/) holding donor records.
# The only file allowed to live in a skill's state/ directory in the repo.
STATE_KEEP_FILES = {".gitkeep"}
# Files never shipped (never_shipped(), which package_skill.py also uses): a local .env or
# .env.* file, and state/ data. The Restricted-data scan skips one only when git also
# ignores it, so it is never committed either.
LOCAL_ENV_NAMES = {".env"}
LOCAL_ENV_PREFIXES = (".env.",)

SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*:")
MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)[^)]*\)")
REFERENCES_MENTION_RE = re.compile(r"\breferences/[A-Za-z0-9_\-./]+\.\w+")
ASSETS_SCRIPTS_MENTION_RE = re.compile(r"\b(?:assets|scripts)/[A-Za-z0-9_\-./]+\.\w+")

TRIGGER_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in [
        r"\buse (this|whenever|when|if)\b",
        r"\btrigger\b",
        r"\bwhenever\b",
        r"\bshould be used\b",
        r"\bcall(ed)? (whenever|when)\b",
    ]
]

# --- Restricted-data detection (IT15) --------------------------------------
# Findings here hard-fail the build. Matched values are masked before
# printing so the lint output itself never becomes a leak.

SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
AWS_KEY_RE = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
CREDENTIAL_RE = re.compile(
    r"(?i)\b(api[_-]?key|secret|password|passwd|access[_-]?token|auth[_-]?token)\b"
    r"\s*[:=]\s*['\"]?([A-Za-z0-9_\-/+.=]{8,})"
)
BANK_ACCOUNT_RE = re.compile(
    r"(?i)\b(account|routing|iban|acct)\s*(number|no\.?|#)?\s*[:#]?\s*(\d{6,})"
)
CARD_SEQUENCE_RE = re.compile(r"\b(?:\d[ \-]?){13,19}\b")


def luhn_ok(digits):
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def mask(value):
    if len(value) <= 4:
        return "*" * len(value)
    return value[:2] + "*" * (len(value) - 4) + value[-2:]


def scan_restricted_data(path, text):
    findings = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if SSN_RE.search(line):
            findings.append((path, lineno, "Possible SSN"))
        if AWS_KEY_RE.search(line):
            findings.append((path, lineno, "Possible AWS access key"))
        if PRIVATE_KEY_RE.search(line):
            findings.append((path, lineno, "Private key block"))
        m = CREDENTIAL_RE.search(line)
        if m:
            findings.append((path, lineno, f"Possible credential ({m.group(1)}={mask(m.group(2))})"))
        m = BANK_ACCOUNT_RE.search(line)
        if m:
            findings.append((path, lineno, f"Possible bank/account number ({mask(m.group(3))})"))
        for m in CARD_SEQUENCE_RE.finditer(line):
            digits = re.sub(r"[ \-]", "", m.group())
            if 13 <= len(digits) <= 19 and luhn_ok(digits):
                findings.append((path, lineno, f"Possible payment card number ({mask(digits)})"))
    return findings


# --- Minimal frontmatter parsing (no PyYAML dependency required) -----------


def parse_frontmatter(text):
    """Parse simple flat `key: value` YAML frontmatter. Uses PyYAML if
    available for correctness; otherwise falls back to a line parser
    sufficient for the scalar-only frontmatter used in this repo."""
    if not text.startswith("---"):
        return None, "SKILL.md does not start with a '---' frontmatter block"
    end = text.find("\n---", 3)
    if end == -1:
        return None, "SKILL.md frontmatter block is not closed with '---'"
    block = text[3:end].strip("\n")

    try:
        import yaml  # type: ignore

        data = yaml.safe_load(block)
        if not isinstance(data, dict):
            return None, "Frontmatter did not parse to a mapping"
        return data, None
    except ImportError:
        pass

    data = {}
    for raw_line in block.splitlines():
        line = raw_line.rstrip()
        if not line.strip() or line.strip().startswith("#"):
            continue
        if ":" not in line:
            return None, f"Could not parse frontmatter line: {raw_line!r}"
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if value.lower() == "true":
            value = True
        elif value.lower() == "false":
            value = False
        data[key] = value
    return data, None


# --- Minimal JSON Schema validation (subset: type/required/properties/ -----
# minLength/maxLength/pattern) so this script has no third-party dependency.


def validate_schema(instance, schema, path=""):
    errors = []
    schema_type = schema.get("type")
    if schema_type == "object":
        if not isinstance(instance, dict):
            return [f"{path or 'root'}: expected object"]
        for req in schema.get("required", []):
            if req not in instance:
                errors.append(f"{path}: missing required field '{req}'")
        for key, value in instance.items():
            prop_schema = schema.get("properties", {}).get(key)
            if prop_schema is not None:
                errors.extend(validate_schema(value, prop_schema, f"{path}.{key}" if path else key))
        return errors

    types = schema_type if isinstance(schema_type, list) else [schema_type] if schema_type else []
    py_types = {
        "string": str,
        "boolean": bool,
        "array": list,
        "object": dict,
        "integer": int,
        "number": (int, float),
    }
    if types and not any(isinstance(instance, py_types[t]) for t in types if t in py_types):
        errors.append(f"{path}: expected type {types}, got {type(instance).__name__}")
        return errors

    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append(f"{path}: length {len(instance)} is below minLength {schema['minLength']}")
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            errors.append(f"{path}: length {len(instance)} exceeds maxLength {schema['maxLength']}")
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            errors.append(f"{path}: value {instance!r} does not match pattern {schema['pattern']!r}")
    return errors


# --- Per-skill checks --------------------------------------------------


def check_description_quality(description):
    warnings = []
    if not any(p.search(description) for p in TRIGGER_PATTERNS):
        warnings.append(
            "Description does not contain clear 'use when/whenever' trigger language — "
            "flag for human review to confirm Claude will invoke this skill at the right time."
        )
    return warnings


def check_markdown_links(md_path, text, skill_dir, allowed_refs=frozenset()):
    issues = []
    for match in MD_LINK_RE.finditer(text):
        target = match.group(1)
        if SCHEME_RE.match(target) or target.startswith("#"):
            continue
        target_clean = target.split("#", 1)[0]
        resolved = (md_path.parent / target_clean).resolve()
        if not resolved.exists():
            issues.append((SEVERITY_ERROR, f"{md_path.relative_to(skill_dir.parent)}: broken link -> {target}"))
    for match in REFERENCES_MENTION_RE.finditer(text):
        ref = match.group()
        resolved = (skill_dir / ref).resolve()
        if not resolved.exists():
            issues.append(
                (SEVERITY_ERROR, f"{md_path.relative_to(skill_dir.parent)}: references missing file -> {ref}")
            )
    for match in ASSETS_SCRIPTS_MENTION_RE.finditer(text):
        ref = match.group()
        if ref in allowed_refs:
            continue
        resolved = (skill_dir / ref).resolve()
        if not resolved.exists():
            issues.append(
                (
                    SEVERITY_WARNING,
                    f"{md_path.relative_to(skill_dir.parent)}: mentions '{ref}' not found in this skill "
                    "(informational — path may belong to a different skill/tool; "
                    "add it to lint_allowlist.json to mark it as expected)",
                )
            )
    return issues


def check_no_nested_metadata(frontmatter, skill_md):
    """Frontmatter version/release_date/custom fields must be flat top-level
    keys, never nested under a 'metadata:' block. A nested block relies on
    this module's hand-rolled fallback parser accidentally flattening it
    (see parse_frontmatter) -- it would silently break if PyYAML were ever
    installed. "metadata" ends up a dict key either way (nested dict under
    real YAML, or an empty-string value under the fallback parser), so a
    simple key-presence check catches it regardless of which parser ran."""
    if isinstance(frontmatter, dict) and "metadata" in frontmatter:
        return [
            (
                SEVERITY_ERROR,
                f"{skill_md}: frontmatter has a nested 'metadata:' block — version/release_date "
                "and any custom fields must be flat top-level keys (see signatry-brand-core).",
            )
        ]
    return []


INLINE_CHANGELOG_HEADING_RE = re.compile(
    r"(?im)^#{1,6}\s+(?:change\s?log|revision\s+history|version\s+history|release\s+notes)\b"
)


def check_no_inline_changelog(md_path, text, skill_dir):
    issues = []
    for match in INLINE_CHANGELOG_HEADING_RE.finditer(text):
        lineno = text.count("\n", 0, match.start()) + 1
        issues.append(
            (
                SEVERITY_ERROR,
                f"{md_path.relative_to(skill_dir.parent)}:{lineno}: inline changelog/revision-history "
                "heading in SKILL.md body — move this content to _exclude/CHANGELOG.md.",
            )
        )
    return issues


def check_changelog_exists(skill_dir):
    changelog = skill_dir / "_exclude" / "CHANGELOG.md"
    if not changelog.exists():
        return [(SEVERITY_ERROR, f"{skill_dir}: missing required _exclude/CHANGELOG.md")]
    if changelog.stat().st_size == 0:
        return [(SEVERITY_ERROR, f"{changelog}: exists but is empty")]
    return []


def check_no_shipped_state(skill_dir):
    """No runtime state file may be tracked in git.

    state/ is one person's runtime data — acos-aboutme's profile.json is a full
    org chart of real staff, VIP and partner names and addresses; acos-email-sort's
    ledger and summaries carry external sender addresses and live mailbox message
    IDs; contact-research's run dirs hold donor records.

    The test is *tracked in git*, not *present on disk*, and that distinction is
    the whole point. This repo doubles as the runtime environment: the installed
    skills read `skills/acos-aboutme/state/profile.json` directly (see that
    skill's _exclude/GETTING_STARTED.md), so a healthy machine always has live
    state sitting in the working tree. Failing on presence would make lint
    permanently red on a correctly-configured machine and, because
    package_skill.py refuses to build a zip for a skill with an ERROR, would
    block packaging outright. Failing on *tracked* catches the thing that
    actually leaks — state committed to a repo other people clone — while
    leaving gitignored working data alone.

    Packaging is protected separately and unconditionally by
    never_shipped(), which package_skill.py uses to exclude state/ from the
    zip whether or not git is involved. This check is the second layer.

    Degrades to a warning if git is unavailable, rather than guessing."""
    state_dir = skill_dir / "state"
    if not state_dir.is_dir():
        return []
    on_disk = [
        p for p in sorted(state_dir.rglob("*"))
        if p.is_file() and p.name not in STATE_KEEP_FILES
    ]
    if not on_disk:
        return []
    try:
        proc = subprocess.run(
            ["git", "ls-files", "--error-unmatch", "--", *[str(p) for p in on_disk]],
            cwd=skill_dir, capture_output=True, text=True, timeout=10,
        )
        tracked = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    except (OSError, subprocess.SubprocessError):
        return [(
            SEVERITY_WARNING,
            f"{skill_dir}: {len(on_disk)} runtime state file(s) under state/ and git "
            f"is unavailable, so their tracked status could not be checked.",
        )]
    if not tracked:
        return []
    listed = ", ".join(tracked[:4])
    if len(tracked) > 4:
        listed += f", +{len(tracked) - 4} more"
    return [(
        SEVERITY_ERROR,
        f"{skill_dir}: {len(tracked)} runtime state file(s) tracked in git "
        f"({listed}). Runtime state is per-user data and must not be committed — "
        f"back it up with skills/acos-aboutme/scripts/state_backup.py, "
        f"`git rm --cached` it, and "
        f"confirm .gitignore covers it.",
    )]


def check_fixture_names(skill_dir, profile=None):
    """No committed test fixture may carry a real person's name.

    Test fixtures built from connector data start out with real staff names
    and ticket text; skills/pseudonymize_fixtures.py rewrites them before they
    are committed. This is the backstop for a fixture that skipped that step:
    every person (a `name` beside an `email`) in the maintainer's own
    acos-aboutme profile is looked for, as a full name, in tests/ and in
    _exclude/*_data.json prototype files that git tracks or would add.

    Warning only, and silent when no profile exists: the profile is gitignored
    per-user state, so this check only has teeth on a machine that has one,
    and it must never turn lint red elsewhere (see check_no_shipped_state).
    tests/ never ships either way -- package_skill.py excludes it. Names are
    counted, not printed. A plugin, which doesn't sit beside acos-aboutme,
    passes the profile's path."""
    profile = profile or skill_dir.parent / "acos-aboutme" / "state" / "profile.json"
    if not profile.is_file():
        return []
    try:
        data = json.loads(profile.read_text())
    except (OSError, json.JSONDecodeError):
        return []
    names = set()

    def people(node):
        if isinstance(node, dict):
            if "email" in node:
                for key in ("name", "full_name"):
                    if isinstance(node.get(key), str) and len(node[key].split()) >= 2:
                        names.add(node[key].strip().lower())
            for v in node.values():
                people(v)
        elif isinstance(node, list):
            for v in node:
                people(v)

    people(data)
    if not names:
        return []
    try:
        proc = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "tests", "_exclude"],
            cwd=skill_dir, capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    files = [skill_dir / f for f in proc.stdout.splitlines()
             if f.startswith("tests/") or re.match(r"_exclude/[^/]*_data\.json$", f)]
    hits = []
    for path in files:
        try:
            text = path.read_text(errors="ignore").lower()
        except OSError:
            continue
        found = sum(1 for n in names if re.search(rf"\b{re.escape(n)}\b", text))
        if found:
            hits.append(f"{path.relative_to(skill_dir)} ({found})")
    if not hits:
        return []
    listed = ", ".join(hits[:4]) + (f", +{len(hits) - 4} more" if len(hits) > 4 else "")
    return [(
        SEVERITY_WARNING,
        f"{skill_dir}: {len(hits)} test fixture file(s) contain real names from the "
        f"acos-aboutme profile ({listed}). Pseudonymize them with "
        f"skills/pseudonymize_fixtures.py before committing.",
    )]


ACOS_OVERLAY_START = "# --- acos shared-defaults overlay "
ACOS_OVERLAY_END = "# --- end acos shared-defaults overlay "


def extract_acos_overlay(text):
    """The vendored shared-defaults block, or None if this file has none."""
    start = text.find(ACOS_OVERLAY_START)
    if start == -1:
        return None
    end = text.find(ACOS_OVERLAY_END, start)
    if end == -1:
        return None
    return text[start:text.find("\n", end) + 1]


def check_acos_overlay_copies(skills_root):
    """Every vendored copy of the acos shared-defaults block must be identical.

    acos-jira-analysis, acos-calendar-analysis and acos-email-sort each carry a
    byte-identical `load_acos_profile()` helper. They are duplicated rather than
    shared because these skills install as independent siblings and import
    nothing from each other — there is no shared-library mechanism to put it in.
    Duplication that is allowed to drift is worse than no duplication at all:
    one skill would silently resolve a different merged profile than the others,
    which is the exact class of bug the defaults split exists to remove.

    Runs once per lint invocation rather than per skill, since it compares
    across skills; keyed off acos-aboutme so it reports against one skill."""
    copies = {}
    for script in sorted(skills_root.glob("acos-*/scripts/*.py")):
        block = extract_acos_overlay(script.read_text(encoding="utf-8"))
        if block is not None:
            copies[str(script.relative_to(skills_root))] = block
    if len(copies) < 2:
        return []
    digests = {}
    for path, block in copies.items():
        digests.setdefault(hashlib.sha256(block.encode()).hexdigest()[:12], []).append(path)
    if len(digests) == 1:
        return []
    groups = "; ".join(f"[{d}] {', '.join(paths)}" for d, paths in sorted(digests.items()))
    return [(
        SEVERITY_ERROR,
        f"acos shared-defaults overlay has drifted between vendored copies — {groups}. "
        f"All copies must be byte-identical; re-sync them.",
    )]


HEX_RE = re.compile(r"#?\b([0-9a-fA-F]{6})\b")


def check_acos_brand_colors(skills_root):
    """acos-main's CATEGORY_COLORS must stay inside the Signatry palette.

    That map is a literal rather than a runtime read of signatry-brand-core,
    because acos-main has to render a chart without requiring that skill to be
    installed beside it. The cost of a literal is silent drift if a brand color
    ever changes, so this verifies at lint time -- which gates packaging -- that
    every hex it uses still exists in signatry-brand-core, either as a base
    color or as one of the precomputed tints in reference/tints.md.

    Fix a failure by updating the map from tints.md, never by removing this."""
    main_script = skills_root / "acos-main" / "scripts" / "main_plan.py"
    brand_dir = skills_root / "signatry-brand-core"
    if not main_script.exists() or not brand_dir.is_dir():
        return []
    known = set()
    for rel in ("SKILL.md", "reference/tints.md"):
        f = brand_dir / rel
        if f.exists():
            known.update(m.group(1).lower() for m in HEX_RE.finditer(f.read_text(encoding="utf-8")))
    if not known:
        return []
    text = main_script.read_text(encoding="utf-8")
    start = text.find("CATEGORY_COLORS = {")
    if start == -1:
        return []
    block = text[start:text.find("}", start) + 1]
    used = {m.group(1).lower() for m in HEX_RE.finditer(block)}
    unknown = sorted(used - known)
    if not unknown:
        return []
    return [(
        SEVERITY_ERROR,
        f"acos-main CATEGORY_COLORS uses {len(unknown)} hex value(s) not found in "
        f"signatry-brand-core: {', '.join('#' + h for h in unknown)}. Update the map from "
        f"signatry-brand-core/reference/tints.md.",
    )]


def parse_allowlist_entries(raw_entries, skill_name):
    """Returns (allowed_refs set, issues list) for one skill's allowlist entries.

    Each entry must be {"path": "...", "reason": "..."} with a non-empty
    reason — a bare path string, or one with a blank reason, is flagged
    rather than silently honored, so every suppression stays documented."""
    allowed_refs = set()
    issues = []
    for entry in raw_entries:
        if isinstance(entry, str):
            allowed_refs.add(entry)
            issues.append(
                (
                    SEVERITY_WARNING,
                    f"lint_allowlist.json: entry '{entry}' for '{skill_name}' is a bare string — "
                    "convert to {\"path\": ..., \"reason\": ...} with a non-empty reason",
                )
            )
            continue
        path = entry.get("path") if isinstance(entry, dict) else None
        if not path:
            issues.append(
                (SEVERITY_WARNING, f"lint_allowlist.json: an entry for '{skill_name}' is missing a 'path'")
            )
            continue
        allowed_refs.add(path)
        reason = entry.get("reason")
        if not reason or not str(reason).strip():
            issues.append(
                (
                    SEVERITY_WARNING,
                    f"lint_allowlist.json: entry '{path}' for '{skill_name}' has no reason — "
                    "a reason explaining why this path is expected is required",
                )
            )
    return allowed_refs, issues


def lint_skill(skill_dir, schema, allowlist=None):
    issues = []  # list of (severity, message)
    allowed_refs, allowlist_issues = parse_allowlist_entries(
        (allowlist or {}).get(skill_dir.name, []), skill_dir.name
    )
    issues.extend(allowlist_issues)
    issues.extend(check_changelog_exists(skill_dir))
    issues.extend(check_no_shipped_state(skill_dir))
    issues.extend(check_fixture_names(skill_dir))
    if skill_dir.name == "acos-aboutme":
        issues.extend(check_acos_overlay_copies(skill_dir.parent))
    if skill_dir.name == "acos-main":
        issues.extend(check_acos_brand_colors(skill_dir.parent))

    skill_md = skill_dir / "SKILL.md"
    if not skill_md.exists():
        alt = skill_dir / "skill.md"
        if alt.exists():
            issues.append((SEVERITY_ERROR, f"{alt} should be named 'SKILL.md' (uppercase) per convention"))
            skill_md = alt
        else:
            issues.append((SEVERITY_ERROR, f"{skill_dir}: no SKILL.md found"))
            return issues

    text = skill_md.read_text(encoding="utf-8", errors="replace")
    frontmatter, parse_error = parse_frontmatter(text)
    if parse_error:
        issues.append((SEVERITY_ERROR, f"{skill_md}: {parse_error}"))
        frontmatter = None

    if frontmatter is not None:
        for err in validate_schema(frontmatter, schema):
            issues.append((SEVERITY_ERROR, f"{skill_md}: {err}"))
        issues.extend(check_no_nested_metadata(frontmatter, skill_md))

        name = frontmatter.get("name")
        if isinstance(name, str) and name != skill_dir.name:
            issues.append(
                (SEVERITY_WARNING, f"{skill_md}: frontmatter name '{name}' does not match directory '{skill_dir.name}'")
            )

        description = frontmatter.get("description")
        if isinstance(description, str):
            for warning in check_description_quality(description):
                issues.append((SEVERITY_WARNING, f"{skill_md}: {warning}"))

    all_texts = [text]
    issues.extend(check_markdown_links(skill_md, text, skill_dir, allowed_refs))
    issues.extend(check_no_inline_changelog(skill_md, text, skill_dir))
    for ref_md in skill_dir.glob("references/*.md"):
        ref_text = ref_md.read_text(encoding="utf-8", errors="replace")
        issues.extend(check_markdown_links(ref_md, ref_text, skill_dir, allowed_refs))
        all_texts.append(ref_text)

    if allowed_refs:
        mentioned = {
            m.group() for t in all_texts for m in ASSETS_SCRIPTS_MENTION_RE.finditer(t)
        }
        for stale_ref in sorted(allowed_refs - mentioned):
            issues.append(
                (
                    SEVERITY_WARNING,
                    f"lint_allowlist.json: entry '{stale_ref}' for '{skill_dir.name}' is not mentioned "
                    "anywhere in this skill anymore — remove it",
                )
            )

    issues.extend(scan_files(skill_dir))
    return issues


def scan_files(folder, prefix=""):
    """The Restricted-data scan (IT15) of every UTF-8 file under folder, as CRITICAL issues
    naming each file from folder's parent, after prefix. Files that aren't UTF-8 (images,
    fonts, zips) are skipped, and so are local files that are never committed or shipped."""
    ignored = git_ignored_files(folder)
    issues = []
    for file_path in sorted(folder.rglob("*")):
        if not file_path.is_file():
            continue
        relative = file_path.relative_to(folder)
        if relative in ignored and never_shipped(relative):
            continue
        try:
            content = file_path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for path, lineno, rule in scan_restricted_data(file_path.relative_to(folder.parent), content):
            issues.append((SEVERITY_CRITICAL, f"{prefix}{path}:{lineno}: {rule}"))
    return issues


def never_shipped(relative):
    """True for a path package_skill.py leaves out of every zip: a local env file or state/ data."""
    in_state = "state" in relative.parts[:-1] and relative.name not in STATE_KEEP_FILES
    return relative.name in LOCAL_ENV_NAMES or relative.name.startswith(LOCAL_ENV_PREFIXES) or in_state


def git_ignored_files(folder):
    """Paths, relative to folder, of the files under it that git ignores. Empty when git is
    missing or folder isn't in a work tree, so everything is scanned rather than guessed at."""
    try:
        proc = subprocess.run(
            ["git", "ls-files", "-z", "--others", "--ignored", "--exclude-standard"],
            cwd=folder, capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return set()
    if proc.returncode != 0:
        return set()
    return {Path(name) for name in proc.stdout.split("\0") if name}


def discover_plugins(skills_root):
    """The plugin folders in plugins/, the sibling of the skills/ folder being linted."""
    plugins = skills_root.parent / "plugins"
    if not plugins.is_dir():
        return []
    return sorted(d for d in plugins.iterdir() if d.is_dir() and not d.name.startswith("."))


PLUGIN_NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
PLUGIN_RESERVED_PREFIXES = ("claude-", "anthropic-", "anthropics-", "cc-plugin-")
PLUGIN_RESERVED_NAMES = {"claude", "anthropic", "claude-code"}
# Top-level plugin.json keys Claude Code documents. Anything else is dropped at load and
# makes `claude plugin validate` warn, so a custom field belongs under "metadata".
PLUGIN_MANIFEST_KEYS = {
    "$schema", "name", "version", "description", "author", "license", "displayName", "homepage",
    "repository", "keywords", "metadata", "defaultEnabled", "dependencies", "userConfig",
    "experimental", "commands", "agents", "skills", "hooks", "mcpServers", "lspServers",
    "outputStyles", "workflows", "themes", "monitors", "channels",
}
# SKILL.md keys known to pass an org plugin upload. The skill-upload docs allow only the
# first six; version and release_date pass because every acos plugin synced from the org
# carries them. Add a key here once an upload has accepted it.
PLUGIN_SKILL_UPLOAD_PROVEN_KEYS = {
    "name", "description", "license", "compatibility", "metadata", "allowed-tools",
    "version", "release_date",
}
PLUGIN_ROOT_VAR_RE = re.compile(r"\$\{CLAUDE_PLUGIN_ROOT\}/([^\s\"'\\]+)")
# A path a plugin skill names, optionally through a sibling skill: references/x.md or
# ../other-skill/references/x.md. Both resolve from the skill's own folder.
PLUGIN_SKILL_PATH_RE = re.compile(r"(?<![\w./-])((?:\.\./[A-Za-z0-9_\-]+/)?(references|assets|scripts)/[A-Za-z0-9_\-./]+\.\w+)")


def read_plugin_manifest(plugin_dir):
    """(manifest dict or None, issues) for plugin_dir/.claude-plugin/plugin.json."""
    path = plugin_dir / ".claude-plugin" / "plugin.json"
    if not path.is_file():
        return None, [(SEVERITY_ERROR, f"plugins/{plugin_dir.name}: no .claude-plugin/plugin.json")]
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        return None, [(SEVERITY_ERROR, f"plugins/{plugin_dir.name}/.claude-plugin/plugin.json: not valid JSON ({error})")]
    if not isinstance(manifest, dict):
        return None, [(SEVERITY_ERROR, f"plugins/{plugin_dir.name}/.claude-plugin/plugin.json: not a JSON object")]
    return manifest, []


def check_plugin_manifest(plugin_dir, manifest):
    """The manifest's name, version, release date, and keys, as the org upload needs them."""
    where = f"plugins/{plugin_dir.name}/.claude-plugin/plugin.json"
    issues = []
    name = manifest.get("name")
    if not isinstance(name, str) or not PLUGIN_NAME_RE.match(name):
        issues.append((SEVERITY_ERROR, f"{where}: 'name' must be a kebab-case string"))
    else:
        if name != plugin_dir.name:
            issues.append((SEVERITY_ERROR, f"{where}: name '{name}' does not match folder '{plugin_dir.name}'"))
        if name in PLUGIN_RESERVED_NAMES or name.startswith(PLUGIN_RESERVED_PREFIXES):
            issues.append((SEVERITY_ERROR, f"{where}: name '{name}' is reserved by Anthropic"))
    if not isinstance(manifest.get("version"), str) or not manifest["version"]:
        issues.append((SEVERITY_ERROR, f"{where}: missing 'version'"))
    release_date = (manifest.get("metadata") or {}).get("release_date") if isinstance(manifest.get("metadata"), dict) else None
    if not isinstance(release_date, str) or not re.match(r"^\d{4}-\d{2}-\d{2}$", release_date):
        issues.append((SEVERITY_ERROR, f"{where}: missing metadata.release_date (YYYY-MM-DD)"))
    for key in sorted(set(manifest) - PLUGIN_MANIFEST_KEYS):
        issues.append((SEVERITY_WARNING, f"{where}: unknown top-level key '{key}' is dropped at load; "
                                         "put custom fields under 'metadata'"))
    extra = sorted(p.name for p in (plugin_dir / ".claude-plugin").iterdir()
                   if p.name not in ("plugin.json", "marketplace.json"))
    if extra:
        issues.append((SEVERITY_WARNING, f"plugins/{plugin_dir.name}/.claude-plugin/ holds {extra}; "
                                         "only the manifest belongs there"))
    return issues


def check_plugin_layout(plugin_dir):
    """A top-level bin/ makes claude.ai reject the plugin, and every
    ${CLAUDE_PLUGIN_ROOT} path in hooks/hooks.json must exist."""
    issues = []
    if (plugin_dir / "bin").exists():
        issues.append((SEVERITY_ERROR, f"plugins/{plugin_dir.name}/bin/: claude.ai rejects a plugin with a "
                                       "top-level bin/ folder; use scripts/"))
    hooks = plugin_dir / "hooks" / "hooks.json"
    if hooks.is_file():
        text = hooks.read_text(encoding="utf-8", errors="replace")
        try:
            json.loads(text)
        except json.JSONDecodeError as error:
            issues.append((SEVERITY_ERROR, f"plugins/{plugin_dir.name}/hooks/hooks.json: not valid JSON ({error})"))
        for match in PLUGIN_ROOT_VAR_RE.finditer(text):
            if not (plugin_dir / match.group(1)).exists():
                issues.append((SEVERITY_ERROR, f"plugins/{plugin_dir.name}/hooks/hooks.json: "
                                               f"{match.group(1)} does not exist"))
    return issues


def check_plugin_skill_paths(md_path, text, skill_dir):
    """check_markdown_links for a skill inside a plugin, where a skill may name a sibling
    skill's file as ../sibling/references/x.md. A missing references/ file is an ERROR;
    a missing assets/ or scripts/ path is a WARNING, as in check_markdown_links."""
    label = md_path.relative_to(skill_dir.parent.parent.parent)
    issues = []
    for match in MD_LINK_RE.finditer(text):
        target = match.group(1)
        if SCHEME_RE.match(target) or target.startswith("#"):
            continue
        if not (md_path.parent / target.split("#", 1)[0]).resolve().exists():
            issues.append((SEVERITY_ERROR, f"plugins/{label}: broken link -> {target}"))
    for match in PLUGIN_SKILL_PATH_RE.finditer(text):
        ref, kind = match.group(1), match.group(2)
        if (skill_dir / ref).resolve().exists():
            continue
        severity = SEVERITY_ERROR if kind == "references" else SEVERITY_WARNING
        issues.append((severity, f"plugins/{label}: names '{ref}', which does not exist"))
    return issues


def lint_plugin_skill(skill_dir, schema, manifest):
    """lint_skill's SKILL.md checks for one skill inside a plugin, minus the per-skill
    changelog (a plugin keeps one at its root), plus the plugin's version agreement and a
    warning for frontmatter keys no org upload has accepted yet."""
    skill_md = skill_dir / "SKILL.md"
    label = f"plugins/{skill_dir.parent.parent.name}/skills/{skill_dir.name}/SKILL.md"
    if not skill_md.is_file():
        return [(SEVERITY_ERROR, f"{label}: missing")]
    issues = []
    text = skill_md.read_text(encoding="utf-8", errors="replace")
    frontmatter, parse_error = parse_frontmatter(text)
    if parse_error:
        return [(SEVERITY_ERROR, f"{label}: {parse_error}")]
    for err in validate_schema(frontmatter, schema):
        issues.append((SEVERITY_ERROR, f"{label}: {err}"))
    issues.extend(check_no_nested_metadata(frontmatter, label))
    if frontmatter.get("name") not in (None, skill_dir.name):
        issues.append((SEVERITY_WARNING, f"{label}: frontmatter name '{frontmatter.get('name')}' "
                                         f"does not match directory '{skill_dir.name}'"))
    if isinstance(frontmatter.get("description"), str):
        issues.extend((SEVERITY_WARNING, f"{label}: {w}") for w in check_description_quality(frontmatter["description"]))
    if manifest is not None:
        if frontmatter.get("version") != manifest.get("version"):
            issues.append((SEVERITY_ERROR, f"{label}: version {frontmatter.get('version')!r} does not match "
                                           f"plugin.json's {manifest.get('version')!r}"))
        plugin_date = (manifest.get("metadata") or {}).get("release_date") if isinstance(manifest.get("metadata"), dict) else None
        if plugin_date and frontmatter.get("release_date") != plugin_date:
            issues.append((SEVERITY_ERROR, f"{label}: release_date {frontmatter.get('release_date')!r} does not "
                                           f"match plugin.json's metadata.release_date {plugin_date!r}"))
    for key in sorted(set(frontmatter) - PLUGIN_SKILL_UPLOAD_PROVEN_KEYS):
        issues.append((SEVERITY_WARNING, f"{label}: frontmatter key '{key}' hasn't been through an org plugin "
                                         "upload yet; confirm the upload accepts it, then add it to "
                                         "PLUGIN_SKILL_UPLOAD_PROVEN_KEYS in lint_skills.py"))
    issues.extend(check_plugin_skill_paths(skill_md, text, skill_dir))
    issues.extend(check_no_inline_changelog(skill_md, text, skill_dir))
    for ref_md in sorted(skill_dir.glob("references/*.md")):
        issues.extend(check_plugin_skill_paths(ref_md, ref_md.read_text(encoding="utf-8", errors="replace"), skill_dir))
    issues.extend(check_no_shipped_state(skill_dir))
    return issues


def load_skill_schema():
    return json.loads((Path(__file__).parent.parent / "schemas" / "skill-schema.json").read_text(encoding="utf-8"))


def lint_plugin(plugin_dir, skills_root, schema=None):
    """Everything a plugin must pass before it is packaged: the Restricted-data scan (IT15)
    of every UTF-8 file, the fixture-name check on its tests/ (with the profile from
    skills_root), its manifest and layout, its root _exclude/CHANGELOG.md, and each
    skill's SKILL.md."""
    schema = schema or load_skill_schema()
    issues = scan_files(plugin_dir, prefix="plugins/")
    issues.extend(check_fixture_names(plugin_dir, skills_root / "acos-aboutme" / "state" / "profile.json"))
    issues.extend(check_changelog_exists(plugin_dir))
    manifest, manifest_issues = read_plugin_manifest(plugin_dir)
    issues.extend(manifest_issues)
    if manifest is not None:
        issues.extend(check_plugin_manifest(plugin_dir, manifest))
    issues.extend(check_plugin_layout(plugin_dir))
    skills_dir = plugin_dir / "skills"
    for skill_dir in sorted(d for d in skills_dir.iterdir() if d.is_dir()) if skills_dir.is_dir() else []:
        issues.extend(lint_plugin_skill(skill_dir, schema, manifest))
    return issues


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--path", default=str(Path(__file__).parent), help="Path to the skills/ directory")
    parser.add_argument("--strict", action="store_true", help="Treat warnings as failures")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON instead of text")
    args = parser.parse_args()

    root = Path(args.path).resolve()
    schema_path = Path(__file__).parent.parent / "schemas" / "skill-schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))

    allowlist_path = Path(__file__).parent / "lint_allowlist.json"
    allowlist = {}
    if allowlist_path.exists():
        raw_allowlist = json.loads(allowlist_path.read_text(encoding="utf-8"))
        allowlist = {k: v for k, v in raw_allowlist.items() if not k.startswith("_")}

    skill_dirs = sorted(d for d in root.iterdir() if d.is_dir() and not d.name.startswith("."))

    report = {}
    has_error = False
    has_warning = False
    linted = [(d.name, lint_skill(d, schema, allowlist)) for d in skill_dirs]
    linted += [(f"plugins/{d.name}", lint_plugin(d, root)) for d in discover_plugins(root)]
    for name, issues in linted:
        report[name] = issues
        for severity, _ in issues:
            if severity in (SEVERITY_ERROR, SEVERITY_CRITICAL):
                has_error = True
            elif severity == SEVERITY_WARNING:
                has_warning = True

    if args.json:
        print(json.dumps({name: [{"severity": s, "message": m} for s, m in issues] for name, issues in report.items()}, indent=2))
    else:
        any_critical = False
        for name, issues in report.items():
            if not issues:
                print(f"[PASS] {name}")
                continue
            print(f"[{'FAIL' if any(s != SEVERITY_WARNING for s, _ in issues) else 'WARN'}] {name}")
            for severity, message in issues:
                print(f"    {severity:9s} {message}")
                if severity == SEVERITY_CRITICAL:
                    any_critical = True
        if any_critical:
            print(
                "\nRestricted data was detected (IT15). Do not distribute this skill. "
                "Remove the data, then report it to the Technology Team per IT14 Policy 10: "
                "https://signatry1.atlassian.net/servicedesk/customer/portal/1"
            )

    if has_error:
        return 1
    if has_warning and args.strict:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
