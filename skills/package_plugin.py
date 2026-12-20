#!/usr/bin/env python3
"""Package one Claude Code plugin under plugins/ into a zip for the claude.ai
organization upload.

A plugin zip differs from a skill zip: .claude-plugin/plugin.json sits at the zip
root, beside skills/, hooks/, and anything else the plugin ships. This script:

  1. Refuses a plugin that fails lint_skills.py's plugin checks (ERROR or CRITICAL).
  2. Refuses a plugin folder with uncommitted changes, so the zip always matches a
     commit. Every uploaded version stays in the org's history, and a file can't be
     taken out of a past version without deleting the plugin, so the zip must be
     exactly what was reviewed.
  3. Runs `claude plugin validate` on the folder when the claude CLI is installed.
  4. Zips only files git tracks, through package_skill.py's exclusion rule (no
     tests/, _exclude/, caches, zips, .env, or state/ data), plus the repo-only
     .gitattributes and .gitignore. Entries use forward slashes and a fixed
     timestamp, so the same commit always gives the same checksum.
  5. Checks the finished zip (manifest at the root with the folder's name, no
     top-level bin/, tests/, or _exclude/, under the 200 MB upload limit) and prints
     its listing and SHA-256.

The zip is written to plugins/{name}/{name}-{version}.zip, replacing any older
{name}-*.zip there. .gitignore keeps it out of git.

Usage:
  python3 skills/package_plugin.py eng-jira-workflow
  python3 skills/package_plugin.py eng-jira-workflow --dry-run

--dry-run builds the zip in a temporary folder, runs every check, prints the
listing, and deletes it. It doesn't refuse uncommitted changes; it warns instead.

Exit codes:
  0 - plugin packaged (or --dry-run passed)
  1 - plugin not found, failed lint, validate, or a zip check, or has uncommitted
      changes
"""
import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from lint_skills import SEVERITY_CRITICAL, SEVERITY_ERROR, lint_plugin
from package_skill import is_excluded

UPLOAD_LIMIT_BYTES = 200 * 1024 * 1024
REPO_ONLY_NAMES = {".gitattributes", ".gitignore"}
NEVER_AT_ROOT = {"bin", "tests", "_exclude"}
FIXED_TIMESTAMP = (1980, 1, 1, 0, 0, 0)


def git(args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=30)


def tracked_files(plugin_dir):
    """Paths, relative to plugin_dir, of the files git tracks under it."""
    proc = git(["ls-files", "-z", "--", "."], plugin_dir)
    if proc.returncode != 0:
        raise RuntimeError(f"git ls-files failed: {proc.stderr.strip()}")
    return sorted(PurePosixPath(name) for name in proc.stdout.split("\0") if name)


def uncommitted_changes(plugin_dir):
    """git status lines for plugin_dir: every change to a tracked file, and each untracked
    file that would ship if it were committed. Untracked files the zip leaves out anyway
    (an earlier zip, caches) don't count."""
    top = Path(git(["rev-parse", "--show-toplevel"], plugin_dir).stdout.strip())
    proc = git(["status", "--porcelain", "--untracked-files=all", "--", "."], plugin_dir)
    changes = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        if line.startswith("?? "):
            rel = (top / line[3:].strip('"')).resolve().relative_to(plugin_dir.resolve())
            if rel.name in REPO_ONLY_NAMES or is_excluded(rel):
                continue
        changes.append(line)
    return changes


def files_to_ship(plugin_dir):
    return [rel for rel in tracked_files(plugin_dir)
            if rel.name not in REPO_ONLY_NAMES and not is_excluded(Path(rel)) and (plugin_dir / rel).is_file()]


def build_plugin_zip(plugin_dir, out_path):
    """Writes the zip and returns the list of entry names."""
    names = []
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in files_to_ship(plugin_dir):
            source = plugin_dir / rel
            info = zipfile.ZipInfo(rel.as_posix(), date_time=FIXED_TIMESTAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o100755 if source.stat().st_mode & 0o111 else 0o100644) << 16
            zf.writestr(info, source.read_bytes())
            names.append(rel.as_posix())
    return names


def check_plugin_zip(zip_path, plugin_name):
    """Problems with a built zip, as strings; empty when it is ready to upload."""
    problems = []
    if zip_path.stat().st_size >= UPLOAD_LIMIT_BYTES:
        problems.append(f"zip is {zip_path.stat().st_size} bytes; the upload limit is 200 MB")
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        if ".claude-plugin/plugin.json" not in names:
            problems.append(".claude-plugin/plugin.json is not at the zip root")
        else:
            manifest = json.loads(zf.read(".claude-plugin/plugin.json"))
            if manifest.get("name") != plugin_name:
                problems.append(f"plugin.json name {manifest.get('name')!r} does not match {plugin_name!r}")
    for name in names:
        if "\\" in name:
            problems.append(f"{name}: backslash in a path")
        top = name.split("/", 1)[0]
        if top in NEVER_AT_ROOT:
            problems.append(f"{name}: {top}/ must not ship")
    if not any(PurePosixPath(n).match("skills/*/SKILL.md") for n in names):
        problems.append("no skills/*/SKILL.md in the zip")
    return problems


def run_validate(plugin_dir):
    """(ran, ok, output) for `claude plugin validate`; ran is False without the CLI."""
    claude = shutil.which("claude")
    if not claude:
        return False, True, ""
    proc = subprocess.run([claude, "plugin", "validate", str(plugin_dir)], capture_output=True, text=True, timeout=120)
    return True, proc.returncode == 0, (proc.stdout + proc.stderr).strip()


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("plugin", help="Plugin folder name under plugins/, e.g. eng-jira-workflow")
    parser.add_argument("--path", default=str(Path(__file__).parent), help="Path to the skills/ directory")
    parser.add_argument("--dry-run", action="store_true", help="Build in a temporary folder, check, and discard")
    args = parser.parse_args()

    skills_root = Path(args.path).resolve()
    plugin_dir = skills_root.parent / "plugins" / args.plugin
    if not (plugin_dir / ".claude-plugin").is_dir():
        print(f"{args.plugin}: not a plugin folder under {plugin_dir.parent}", file=sys.stderr)
        return 1

    blocking = [m for s, m in lint_plugin(plugin_dir, skills_root) if s in (SEVERITY_ERROR, SEVERITY_CRITICAL)]
    if blocking:
        print(f"[SKIP] plugins/{args.plugin}: failed lint, run skills/lint_skills.py for details")
        return 1

    changes = uncommitted_changes(plugin_dir)
    if changes:
        listing = "\n".join(f"    {line}" for line in changes)
        if not args.dry_run:
            print(f"[SKIP] plugins/{args.plugin}: uncommitted changes; commit them first so the zip "
                  f"matches a commit:\n{listing}")
            return 1
        print(f"[WARN] uncommitted changes; a real build would refuse:\n{listing}")

    ran, ok, output = run_validate(plugin_dir)
    if not ran:
        print(f"[NOTE] claude CLI not found, so `claude plugin validate plugins/{args.plugin}` did not run; "
              "run it before uploading")
    elif not ok:
        print(f"[SKIP] plugins/{args.plugin}: claude plugin validate failed:\n{output}")
        return 1

    manifest = json.loads((plugin_dir / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    zip_name = f"{manifest['name']}-{manifest['version']}.zip"

    with tempfile.TemporaryDirectory() as scratch:
        built = Path(scratch) / zip_name
        names = build_plugin_zip(plugin_dir, built)
        problems = check_plugin_zip(built, args.plugin)
        if problems:
            print(f"[SKIP] plugins/{args.plugin}: the zip failed its checks:")
            for problem in problems:
                print(f"    {problem}")
            return 1
        digest, size = sha256(built), built.stat().st_size
        if not args.dry_run:
            for old in plugin_dir.glob(f"{manifest['name']}-*.zip"):
                old.unlink()
            shutil.copyfile(built, plugin_dir / zip_name)

    for name in names:
        print(f"    {name}")
    where = "(dry run, not kept)" if args.dry_run else f"-> {plugin_dir / zip_name}"
    print(f"[{'DRY-RUN' if args.dry_run else 'OK'}] plugins/{args.plugin} {where}")
    print(f"    {len(names)} files, {size} bytes, sha256 {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
