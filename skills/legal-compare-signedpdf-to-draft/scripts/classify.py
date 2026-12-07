#!/usr/bin/env python3
"""Record the reviewer's decisions in diff.json (never hand-edit the JSON).

    python3 scripts/classify.py diff.json --list
    python3 scripts/classify.py diff.json --set B1=change B2=extraction_error \\
        --note B2="PDF text layer dropped 'the' beside the curly quote; page image shows it" \\
        --comment B4="Date handwritten by signer" --bold B3 --new-paragraph B7
    python3 scripts/classify.py diff.json --signature-exception "Recipient signature line left unsigned (p. 4)"
    python3 scripts/classify.py diff.json --fill-in "Handwritten initials beside 3.2 (p. 2)"
    python3 scripts/classify.py diff.json --anchor-comment "By: ____" "Signature line left blank"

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

from lc_common import CLASSIFICATIONS, dump_json, load_json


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
    ap.add_argument("--signature-exception", action="append", default=[])
    ap.add_argument("--fill-in", action="append", default=[])
    ap.add_argument("--anchor-comment", nargs=2, action="append", default=[], metavar=("ANCHOR_TEXT", "COMMENT"))
    args = ap.parse_args(argv)

    d = load_json(args.diff)
    by_id = {h["id"]: h for h in d["hunks"]}
    sets, notes, comments = _pairs(args.set, "set"), _pairs(args.note, "note"), _pairs(args.comment, "comment")
    for hid in list(sets) + list(notes) + list(comments) + args.bold + args.new_paragraph:
        if hid not in by_id:
            raise SystemExit(f"unknown hunk id {hid!r}")
    for hid, cls in sets.items():
        if cls not in CLASSIFICATIONS:
            raise SystemExit(f"{hid}: unknown classification {cls!r}; use one of {', '.join(CLASSIFICATIONS)}")
        by_id[hid]["classification"] = cls
    for hid, text in notes.items():
        by_id[hid]["note"] = text
    for hid, text in comments.items():
        by_id[hid]["comment"] = text
    for hid in args.bold:
        by_id[hid]["bold"] = True
    for hid in args.new_paragraph:
        by_id[hid]["new_paragraph"] = True
    d["signature_exceptions"] = list(d.get("signature_exceptions") or []) + args.signature_exception
    d["fill_ins"] = list(d.get("fill_ins") or []) + args.fill_in
    d["comments"] = list(d.get("comments") or []) + [{"anchor_text": a, "text": t} for a, t in args.anchor_comment]
    changed = any([sets, notes, comments, args.bold, args.new_paragraph, args.signature_exception,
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
