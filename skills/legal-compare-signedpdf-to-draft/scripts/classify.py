#!/usr/bin/env python3
"""Record the reviewer's decisions in diff.json (never hand-edit the JSON).

    python3 scripts/classify.py diff.json --list
    python3 scripts/classify.py diff.json --set B1=change B2=extraction_error \\
        --note B2="PDF text layer dropped 'the' beside the curly quote; page image shows it" \\
        --comment B4="Date handwritten by signer" --bold B3 --new-paragraph B7
    python3 scripts/classify.py diff.json --signature-exception "Recipient signature line left unsigned (p. 4)"
    python3 scripts/classify.py diff.json --fill-in "Handwritten initials beside 3.2 (p. 2)"
    python3 scripts/classify.py diff.json --anchor-comment "By: ____" "Signature line left blank"
    python3 scripts/classify.py diff.json --set B5=change --correct B5="Kristina Kraushar" \
        --note B5="Text layer reads 'Kristina Kraushar ,the'; page image shows 'Kristina Kraushar'"

--correct ID="text" replaces a hunk's new text with what the page image
shows, for a real change whose extracted text is partly misread (OCR, or a
dropped word beside a curly quote). The redline tracks the corrected text,
proof.py checks the redline against it, and the summary lists every
correction with the original reading. Needs a --note saying what the image
shows. Body and footnote hunks only.

Classifications: change, handwriting, signature, formatting, extraction_error,
moved, restricted_excluded. Unknown hunk ids or classifications are refused.
--list shows every hunk still unclassified, with its suggestion, OCR
confidence and image path, and exits 1 while any remain.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lc_common import CLASSIFICATIONS, dump_json, load_json, mask_tokens, tokens_with_spans
from compare import _phrase


def apply_correction(h: dict, text: str) -> None:
    """Replace h's new side with corrected text (keeping the PDF reading)."""
    if h["stream"].startswith("header:"):
        raise SystemExit(f"{h['id']}: --correct is for body and footnote hunks, not page headers")
    if h.get("target_span") is None:
        raise SystemExit(f"{h['id']}: this diff predates --correct; re-run compare.py")
    spans = tokens_with_spans(text)
    toks = [t for t, _, _ in spans]
    masked, found = mask_tokens(toks)
    if found:
        raise SystemExit(f"{h['id']}: the correction contains a Restricted value; classify it "
                         "restricted_excluded instead (IT15)")
    if toks == h["old_tokens"]:
        raise SystemExit(f"{h['id']}: the correction matches the draft, so there is no change; "
                         "classify it extraction_error instead")
    original = h.get("pdf_reading") or {"text": h["new_text"], "tokens": h["new_tokens"]}
    first_sp = original["tokens"][0]["sp"] if original["tokens"] else True
    new = []
    for k, (t, s, _e) in enumerate(spans):
        new.append({"t": t, "sp": first_sp if k == 0 else (s > 0 and text[s - 1].isspace())})
    h["pdf_reading"] = original
    h["new_tokens"] = new
    h["new_text"] = text.strip()
    side = [(t["t"], t["sp"]) for t in new]
    before = [tuple(x) for x in h.get("ctx_before", [])]
    after = [tuple(x) for x in h.get("ctx_after", [])]
    h["new_phrase"] = _phrase(before, side, after)
    h["new_display"] = _phrase(before, side, after, bold=True)
    h["corrected"] = True


def _pairs(items, what):
    out = {}
    for it in items or []:
        if "=" not in it:
            raise SystemExit(f"--{what} expects ID=value, got {it!r}")
        k, v = it.split("=", 1)
        out[k.strip()] = v
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("diff")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--set", nargs="*", default=[], metavar="ID=CLASS")
    ap.add_argument("--note", nargs="*", default=[], metavar="ID=TEXT")
    ap.add_argument("--comment", nargs="*", default=[], metavar="ID=TEXT")
    ap.add_argument("--bold", nargs="*", default=[], metavar="ID")
    ap.add_argument("--new-paragraph", nargs="*", default=[], metavar="ID")
    ap.add_argument("--correct", nargs="*", default=[], metavar="ID=TEXT")
    ap.add_argument("--signature-exception", action="append", default=[])
    ap.add_argument("--fill-in", action="append", default=[])
    ap.add_argument("--anchor-comment", nargs=2, action="append", default=[], metavar=("ANCHOR_TEXT", "COMMENT"))
    args = ap.parse_args(argv)

    d = load_json(args.diff)
    by_id = {h["id"]: h for h in d["hunks"]}
    sets, notes, comments = _pairs(args.set, "set"), _pairs(args.note, "note"), _pairs(args.comment, "comment")
    corrections = _pairs(args.correct, "correct")
    for hid in list(sets) + list(notes) + list(comments) + list(corrections) + args.bold + args.new_paragraph:
        if hid not in by_id:
            raise SystemExit(f"unknown hunk id {hid!r}")
    for hid, cls in sets.items():
        if cls not in CLASSIFICATIONS:
            raise SystemExit(f"{hid}: unknown classification {cls!r}; use one of {', '.join(CLASSIFICATIONS)}")
        by_id[hid]["classification"] = cls
    for hid, text in notes.items():
        by_id[hid]["note"] = text
    for hid, text in corrections.items():
        if not by_id[hid].get("note"):
            raise SystemExit(f"{hid}: a correction needs --note {hid}=\"...\" saying what the page image shows")
        apply_correction(by_id[hid], text)
    for hid, text in comments.items():
        by_id[hid]["comment"] = text
    for hid in args.bold:
        by_id[hid]["bold"] = True
    for hid in args.new_paragraph:
        by_id[hid]["new_paragraph"] = True
    d["signature_exceptions"] = list(d.get("signature_exceptions") or []) + args.signature_exception
    d["fill_ins"] = list(d.get("fill_ins") or []) + args.fill_in
    d["comments"] = list(d.get("comments") or []) + [{"anchor_text": a, "text": t} for a, t in args.anchor_comment]
    changed = any([sets, notes, comments, corrections, args.bold, args.new_paragraph, args.signature_exception,
                   args.fill_in, args.anchor_comment])
    if changed:
        dump_json(d, args.diff)

    pending = [h for h in d["hunks"] if h.get("classification") not in CLASSIFICATIONS]
    if args.list or not changed:
        for h in d["hunks"]:
            mark = h.get("classification") or "UNCLASSIFIED"
            extra = []
            if h.get("suggested"):
                extra.append(f"suggested={h['suggested']}")
            if h.get("uncertain"):
                extra.append(f"UNCERTAIN ocr={h.get('min_ocr_confidence')}")
            if h.get("corrected"):
                extra.append(f"CORRECTED from “{h['pdf_reading']['text']}”")
            if (h.get("paragraphs") or 1) > 1:
                extra.append(f"{h['paragraphs']} paragraphs")
            if h.get("touches_autonumber"):
                extra.append("touches auto-number")
            if h.get("images"):
                extra.append("image=" + ";".join(h["images"]))
            print(f"{h['id']:>5} {mark:<19} {h['location'][:45]}: “{h.get('old_phrase', h['old_text'])}” "
                  f"→ “{h.get('new_phrase', h['new_text'])}”  {' '.join(extra)}")
    print(f"{len(d['hunks']) - len(pending)}/{len(d['hunks'])} hunks classified")
    return 1 if pending else 0


if __name__ == "__main__":
    sys.exit(main())
