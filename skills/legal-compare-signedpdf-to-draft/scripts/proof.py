#!/usr/bin/env python3
"""Proof gate: a redline may be delivered only if this exits 0.

    python3 scripts/proof.py --diff diff.json --redline "OUT/<name>_redline to signed.docx" [--render]

Checks, all against the same normalizer and tokenizer compare.py used:
  1. Structure: every part parses; every w:ins/w:del has an id, author and
     date; revision ids are unique; deleted text uses w:delText; the
     settings leave All Markup on.
  2. Reject all changes == the original base document, in every stream
     (body, notes, headers, footers). Any difference is an untracked edit.
  3. Accept all changes == the target (the signed PDF's text, or the
     draft in template mode). Signed mode: the only differences allowed to
     remain are hunks classified as something other than "change"
     (signature, handwriting, formatting, extraction_error, moved,
     restricted_excluded). Template mode: none may remain except
     restricted_excluded. A hunk corrected with classify.py --correct is
     checked against the corrected text (what the page image shows), not
     the misread extraction; the original reading must still be at the
     recorded position, or the correction is refused.
  4. --render: the best visual check available. LibreOffice converts the
     redline to PDF for the visual check of changed pages; without it (or if
     it fails to start) Pandoc writes <redline>.markup.md with every
     insertion and deletion marked. A render problem is a warning, never a
     proof failure: checks 1-3 decide.
  5. When the general docx skill is installed beside this one, its schema
     validator also runs (optional; a schema failure blocks delivery).
"""
from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path
from typing import List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lc_common import (DocxPackage, DocxText, NON_CHANGE, find_soffice, load_json,
                       mask_tokens, run, sha256_file, w, which)


def _residuals(a: List[str], b: List[str]) -> List[Tuple[tuple, tuple]]:
    sm = SequenceMatcher(None, a, b, autojunk=False)
    return [(tuple(a[a0:a1]), tuple(b[b0:b1])) for op, a0, a1, b0, b1 in sm.get_opcodes() if op != "equal"]


def _m(tokens: List[str]) -> List[str]:
    return mask_tokens(tokens)[0]


def expected_streams(diff: dict) -> Tuple[dict, dict, List[str]]:
    """What accept-all must produce, per stream, built exactly from the
    target and the recorded spans: each hunk not applied ("signature",
    "moved" ...) puts the base's own tokens back at its span, and each
    --correct puts in the corrected text. No re-alignment, so a repeated
    phrase or a moved paragraph can't be matched differently from the way
    compare.py matched it. Returns (expected, counts of non-change hunks,
    problems). Streams whose hunks lack spans (page headers, diffs made
    before 2.1) are left out and judged by residuals instead."""
    tgt = diff["target_streams"]
    mode = diff["mode"]
    problems = []
    by_stream: dict = {}
    for h in diff["hunks"]:
        by_stream.setdefault(h["stream"], []).append(h)
    expected, counts = {}, {}
    for stream, hs in by_stream.items():
        toks = tgt.get(stream)
        if not isinstance(toks, list) or any(h.get("target_span") is None for h in hs):
            continue
        toks = list(toks)
        n = 0
        for h in sorted(hs, key=lambda x: -x["target_span"][0]):
            b0, b1 = h["target_span"]
            reading = _m([t["t"] for t in (h.get("pdf_reading") or {"tokens": h["new_tokens"]})["tokens"]])
            if toks[b0:b1] != reading:
                problems.append(f"{h['id']}: its text is not at its recorded position in the target "
                                "(re-run compare.py and classify again)")
                continue
            cls = h.get("classification")
            kept_out = cls in NON_CHANGE and (mode == "signed" or cls == "restricted_excluded")
            if kept_out:
                toks[b0:b1] = _m(list(h["old_tokens"]))
                n += 1
            elif h.get("corrected"):
                toks[b0:b1] = _m([t["t"] for t in h["new_tokens"]])
        expected[stream], counts[stream] = toks, n
    return expected, counts, problems


def check_structure(pkg: DocxPackage, author: str) -> List[str]:
    problems = []
    ids = Counter()
    for name in pkg.data:
        if not name.endswith(".xml") and not name.endswith(".rels"):
            continue
        try:
            root = pkg.root(name)
        except Exception as exc:  # noqa: BLE001 - report any parse failure
            problems.append(f"{name}: does not parse ({exc})")
            continue
        if not name.startswith("word/"):
            continue
        for tag in ("ins", "del"):
            for el in root.iter(w(tag)):
                for attr in ("id", "author", "date"):
                    if el.get(w(attr)) is None:
                        problems.append(f"{name}: w:{tag} missing w:{attr}")
                ids[el.get(w("id"))] += 1
        for d in root.iter(w("del")):
            if d.find(f".//{w('t')}") is not None:
                problems.append(f"{name}: w:t inside w:del (must be w:delText)")
    dup = [i for i, n in ids.items() if n > 1 and i is not None]
    if dup:
        problems.append(f"duplicate revision ids: {dup[:10]}")
    if pkg.has("word/settings.xml"):
        for rv in pkg.root("word/settings.xml").iter(w("revisionView")):
            for k in ("markup", "comments", "insDel", "formatting"):
                if rv.get(w(k)) not in (None, "true", "1"):
                    problems.append(f"settings.xml: revisionView {k}={rv.get(w(k))} (not All Markup)")
    authors = {el.get(w("author")) for n in pkg.data if n.startswith("word/") and n.endswith(".xml")
               for el in pkg.root(n).iter() if el.tag in (w("ins"), w("del"))}
    if authors and authors != {author}:
        problems.append(f"revision authors {sorted(a for a in authors if a)} (expected only {author!r})")
    return problems


def _streams(doc: DocxText) -> dict:
    out = {"body": doc.body().texts(), "notes": doc.notes().texts()}
    for nid, _num, st in doc.note_streams():
        out[f"note:{nid}"] = st.texts()
    for part in doc.header_parts() + doc.footer_parts():
        out[part] = doc.part_stream(part).texts()
    return out


def proof(diff: dict, redline: Path, render: bool = False) -> Tuple[bool, List[str]]:
    lines: List[str] = []
    ok = True
    base_path = Path(diff["base"]["path"])
    if sha256_file(base_path) != diff["base"]["sha256"]:
        return False, [f"FAIL base document {base_path} changed since compare.py ran"]
    author = None
    pkg = DocxPackage(redline)
    for n in pkg.data:
        if n.startswith("word/") and n.endswith(".xml"):
            for el in pkg.root(n).iter():
                if el.tag in (w("ins"), w("del")):
                    author = el.get(w("author"))
                    break
        if author:
            break
    probs = check_structure(pkg, author or "")
    lines.append(("PASS" if not probs else "FAIL") + " structure" + "".join(f"\n    - {p}" for p in probs))
    ok &= not probs

    # 2. reject == base
    base = _streams(DocxText(base_path, view="accept"))
    rejected = _streams(DocxText(DocxPackage(redline), view="reject"))
    untracked = []
    for name, toks in base.items():
        got = rejected.get(name, [])
        if _m(got) != _m(toks):
            for a, b in _residuals(_m(toks), _m(got))[:5]:
                untracked.append(f"{name}: original [{' '.join(a)}] became [{' '.join(b)}]")
    lines.append(("PASS" if not untracked else "FAIL") + " reject-all reproduces the original"
                 + "".join(f"\n    - {u}" for u in untracked))
    ok &= not untracked

    # 3. accept == target, except explained residuals
    accepted = _streams(DocxText(DocxPackage(redline), view="accept"))
    allowed = {}
    for h in diff["hunks"]:
        if h.get("classification") in NON_CHANGE:
            if diff["mode"] == "template" and h["classification"] != "restricted_excluded":
                continue
            key = (tuple(h["old_tokens"]), tuple(t["t"] for t in h["new_tokens"]))
            allowed.setdefault(h["stream"].split(":", 1)[0] if h["stream"].startswith("header:") else h["stream"],
                               Counter())[key] += 1
    tgt = diff["target_streams"]
    exact, exact_counts, span_problems = expected_streams(diff)
    unexplained = list(span_problems)
    explained = 0

    def judge(stream_key: str, got: List[str], want: List[str], unlimited=False):
        nonlocal explained
        if stream_key in exact:  # exact check: no alignment involved
            for a, b in _residuals(_m(got), exact[stream_key]):
                unexplained.append(f"{stream_key}: redline [{' '.join(a)}] vs expected [{' '.join(b)}]")
            explained += exact_counts[stream_key]
            return
        pool = allowed.get(stream_key, Counter())
        for a, b in _residuals(_m(got), want):
            if pool[(a, b)] > 0 or (unlimited and (a, b) in pool):
                if not unlimited:
                    pool[(a, b)] -= 1
                explained += 1
            else:
                unexplained.append(f"{stream_key}: redline [{' '.join(a)}] vs target [{' '.join(b)}]")

    if diff["mode"] == "signed":
        judge("body", accepted["body"], tgt["body"])
        for name, want in tgt.items():
            if name.startswith("note:"):
                judge(name, accepted.get(name, []), want)
        for page, info in (tgt.get("page_headers") or {}).items():
            part = info["part"]
            judge("header", accepted.get(part, []), info["tokens"], unlimited=True)
    else:
        judge("body", accepted["body"], tgt["body"])
        judge("notes", accepted["notes"], tgt.get("notes", []))
        for name, want in tgt.items():
            if name.startswith(("header:", "footer:")):
                part = name.split(":", 1)[1]
                judge(name if name.startswith("footer:") else "header", accepted.get(part, []), want,
                      unlimited=True)
    lines.append(("PASS" if not unexplained else "FAIL")
                 + f" accept-all matches the {'signed PDF' if diff['mode'] == 'signed' else 'draft'}"
                 + f" ({explained} classified non-change difference(s) remain, as expected)"
                 + "".join(f"\n    - {u}" for u in unexplained[:25]))
    ok &= not unexplained

    if render:
        lines.extend(render_check(redline))
    for line in docx_skill_validation(redline, base_path, author):
        lines.append(line)
        ok &= not line.startswith("FAIL")
    return ok, lines


def render_check(redline: Path) -> List[str]:
    """Best available visual check. Never decides pass or fail on its own:
    the accept/reject proof does that. A failed LibreOffice run can mean a
    broken install as easily as a broken file, so it is a warning, and the
    Pandoc view is written instead.

      1. LibreOffice: a PDF of the redline (proves it opens; shows layout).
      2. Pandoc: <redline>.markup.md, every insertion and deletion marked
         ([text]{.insertion} / [text]{.deletion}) for checking placement.
      3. Neither: say so.
    """
    out = []
    soffice = find_soffice()
    if soffice:
        res = run([soffice, "--headless", "--convert-to", "pdf", "--outdir", str(redline.parent), str(redline)],
                  timeout=300)
        pdf = redline.with_suffix(".pdf")
        if res.returncode == 0 and pdf.exists():
            return [f"PASS render: {pdf}"]
        out.append(f"WARN render: LibreOffice is installed but did not run (exit {res.returncode}); "
                   "falling back to a marked-up text view")
    if which("pandoc"):
        md = redline.with_suffix(".markup.md")
        res = run(["pandoc", "--track-changes=all", "-t", "markdown", "--wrap=none", str(redline), "-o", str(md)])
        if res.returncode == 0 and md.exists():
            out.append(f"{'WARN' if soffice else 'INFO'} render: no PDF; marked-up view of every change written to {md} "
                       "(check that each insertion and deletion sits where the signed PDF has it)")
            return out
        out.append(f"WARN render: pandoc failed ({res.stderr.strip()[:200]})")
    out.append("SKIP render: neither LibreOffice nor Pandoc is available; say that the redline could not be rendered")
    return out


def _docx_validator() -> Optional[Path]:
    """The general docx skill's validate.py, if that skill is installed
    beside this one (or named by LEGAL_COMPARE_DOCX_VALIDATE). Optional: this
    skill never requires it."""
    env = os.environ.get("LEGAL_COMPARE_DOCX_VALIDATE")
    if env:
        return Path(env) if Path(env).is_file() else None
    skill_root = Path(__file__).resolve().parents[1]
    candidates = [skill_root.parent / "docx"]
    if len(skill_root.parents) > 1:
        candidates += sorted(skill_root.parents[1].glob("*/docx"))
    for c in candidates:
        v = c / "scripts" / "office" / "validate.py"
        if v.is_file():
            return v
    return None


def docx_skill_validation(redline: Path, base: Path, author: Optional[str]) -> List[str]:
    """Run the docx skill's schema validation when it is available.

    PASS or FAIL when it runs (a schema failure means Word may refuse the
    file, so it blocks delivery like any other proof failure); INFO when the
    validator is absent or cannot start in this environment."""
    v = _docx_validator()
    if v is None:
        return []
    cmd = [sys.executable, str(v), str(redline), "--original", str(base)]
    if author:
        cmd += ["--author", author]
    res = run(cmd, timeout=300)
    text = (res.stdout + res.stderr).strip()
    if res.returncode == 0:
        return [f"PASS docx-skill schema validation ({v})"]
    # A crash before validating anything (older Python, missing module) says
    # nothing about the file: report it, don't fail the proof on it.
    if any(k in text for k in ("Traceback", "SyntaxError", "ModuleNotFoundError", "ImportError")):
        return [f"INFO docx-skill validator could not run here: {text.splitlines()[-1][:200]}"]
    return ["FAIL docx-skill schema validation" + "".join(f"\n    - {l}" for l in text.splitlines()[:25])]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--diff", required=True)
    ap.add_argument("--redline", required=True)
    ap.add_argument("--render", action="store_true")
    args = ap.parse_args(argv)
    ok, lines = proof(load_json(args.diff), Path(args.redline), args.render)
    print("\n".join(lines))
    print("PROOF PASSED" if ok else "PROOF FAILED: do not deliver this redline; investigate every line above.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
