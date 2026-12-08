#!/usr/bin/env python3
"""Check tools, screen and pair the uploaded files before any comparison.

    python3 scripts/preflight.py FILE [FILE ...] [--templates T1.docx,T2.docx] [--out preflight.json]

  * Tools: pdftotext, pdftoppm, pdftohtml (bold text in added sections;
    optional), tesseract (only needed for scans),
    LibreOffice or, failing that, pandoc (only for proof.py --render's visual
    check; neither is required). Missing required tools fail
    here, not halfway through a comparison.
  * Each PDF, page by page: text layer or scan (OCR needed). Mixed packets
    are normal (a DocuSign PDF with a scanned counterpart page).
  * Each .docx: tracked changes or comments already present.
  * Restricted data (IT15): a "Privileged"/"Board Only" style marking stops
    the run (exit 2). SSNs, EINs, account and card numbers are counted;
    compare.py masks them so they are never compared or written out.
  * Pairing: each signed PDF is matched to the draft whose text it most
    resembles (file names break ties and cover scans with no text yet).
    Templates are paired to drafts the same way.
"""
from __future__ import annotations

import argparse
import re
import sys
from difflib import SequenceMatcher
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lc_common import (DocxText, dump_json, find_soffice, find_stop_markings, mask_tokens,
                       tokenize, which)
import lc_pdf

NAME_NOISE = re.compile(r"(?i)\b(signed|executed|fully|final|clean|draft|redline|template|form|"
                        r"copy|scan(?:ned)?|v\d+|version|rev\d*|\d{4}[-_.]\d{2}[-_.]\d{2}|\d{6,8})\b")


def _name_key(path: Path) -> str:
    s = NAME_NOISE.sub(" ", re.sub(r"[_\-.]+", " ", path.stem))
    return " ".join(s.lower().split())


def _similarity(a_tokens, b_tokens) -> float:
    if not a_tokens or not b_tokens:
        return 0.0
    a, b = a_tokens[:600], b_tokens[:600]
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def _pair(left: list, right: list) -> list:
    """Greedy best-first pairing on content similarity, then file names."""
    scores = []
    for li, l in enumerate(left):
        for ri, r in enumerate(right):
            content = _similarity(l["tokens"], r["tokens"])
            name = SequenceMatcher(None, _name_key(Path(l["path"])), _name_key(Path(r["path"]))).ratio()
            score = content * 0.8 + name * 0.2 if l["tokens"] and r["tokens"] else name
            scores.append((score, content, name, li, ri))
    scores.sort(reverse=True)
    used_l, used_r, pairs = set(), set(), []
    for score, content, name, li, ri in scores:
        if li in used_l or ri in used_r:
            continue
        runner_up = max([s for s, _, _, l2, r2 in scores if l2 == li and r2 != ri] or [0.0])
        pairs.append({"a": left[li]["path"], "b": right[ri]["path"], "score": round(score, 3),
                      "content_similarity": round(content, 3), "name_similarity": round(name, 3),
                      "confident": score >= 0.6 and score - runner_up >= 0.1})
        used_l.add(li)
        used_r.add(ri)
    for li, l in enumerate(left):
        if li not in used_l:
            pairs.append({"a": l["path"], "b": None, "score": 0, "confident": False})
    return pairs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="+")
    ap.add_argument("--templates", help="comma-separated .docx files that are templates, not drafts")
    ap.add_argument("--out", default="preflight.json")
    args = ap.parse_args(argv)

    tools = {t: bool(which(t)) for t in ("pdftotext", "pdftoppm", "pdftohtml", "tesseract", "pdffonts", "pandoc")}
    tools["soffice"] = bool(find_soffice())
    templates = {str(Path(t)) for t in (args.templates.split(",") if args.templates else [])}
    files = [Path(f) for f in args.files]
    for f in files:
        if "template" in f.stem.lower() and f.suffix.lower() == ".docx":
            templates.add(str(f))

    pdfs, drafts, tpls, problems, stops = [], [], [], [], []
    if not (tools["pdftotext"] and tools["pdftoppm"]) and any(f.suffix.lower() == ".pdf" for f in files):
        problems.append("poppler (pdftotext/pdftoppm) is not installed: PDFs cannot be read")

    for f in files:
        if not f.exists():
            problems.append(f"{f}: not found")
            continue
        if f.suffix.lower() == ".pdf" and tools["pdftotext"]:
            pages = lc_pdf._text_layer_pages(f)
            scan = [p.number for p in pages if lc_pdf.page_needs_ocr(p)]
            text = " ".join(ln.text for p in pages for ln in p.lines)
            toks = tokenize(text)
            for m in find_stop_markings(text):
                stops.append(f"{f.name}: \"{m}\"")
            pdfs.append({"path": str(f), "pages": len(pages), "scanned_pages": scan,
                         "masked_values": len(mask_tokens(toks)[1]), "tokens": toks})
            if scan and not tools["tesseract"]:
                problems.append(f"{f.name}: pages {scan} are scans and tesseract is not installed")
        elif f.suffix.lower() == ".docx":
            doc = DocxText(f, view="accept")
            body = doc.body().texts()
            for part, ps in doc.paragraphs.items():
                for p in ps:
                    for m in find_stop_markings(p.text):
                        stops.append(f"{f.name} ({part}): \"{m}\"")
            entry = {"path": str(f), "existing_revisions": doc.revisions_and_comments(),
                     "masked_values": len(mask_tokens(body)[1]), "tokens": body}
            (tpls if str(f) in templates else drafts).append(entry)
        else:
            problems.append(f"{f.name}: not a .pdf or .docx (convert .doc with LibreOffice first)")

    pdf_pairs = _pair(pdfs, drafts)
    tpl_pairs = _pair(drafts, tpls) if tpls else []
    result = {
        "tools": tools,
        "stop": stops,
        "problems": problems,
        "pdfs": [{k: v for k, v in p.items() if k != "tokens"} for p in pdfs],
        "drafts": [{k: v for k, v in d.items() if k != "tokens"} for d in drafts],
        "templates": [{k: v for k, v in t.items() if k != "tokens"} for t in tpls],
        "pairs_signed_to_draft": pdf_pairs,
        "pairs_draft_to_template": tpl_pairs,
    }
    dump_json(result, args.out)

    if stops:
        print("STOP: Restricted marking found. Do not process these documents (IT15); tell the user "
              "and remind them to report it to the Technology Team (IT14 Policy 10).")
        for s in stops:
            print("  " + s)
        return 2
    print("Tools: " + ", ".join(f"{k}={'ok' if v else 'MISSING'}" for k, v in tools.items()))
    for p in problems:
        print("PROBLEM: " + p)
    for p in result["pdfs"]:
        scan = f"scanned pages {p['scanned_pages']} (OCR)" if p["scanned_pages"] else "text layer on every page"
        print(f"PDF  {Path(p['path']).name}: {p['pages']} pages, {scan}"
              + (f", {p['masked_values']} Restricted value(s) to mask" if p["masked_values"] else ""))
    for d in result["drafts"] + result["templates"]:
        r = d["existing_revisions"]
        flag = f"  WARNING existing tracked changes/comments {r}" if any(r.values()) else ""
        print(f"DOCX {Path(d['path']).name}{flag}")
    print("Pairing (signed PDF -> draft):")
    for pr in pdf_pairs:
        print(f"  {Path(pr['a']).name} -> {Path(pr['b']).name if pr['b'] else 'NO MATCH'}"
              f"  score={pr['score']}{'' if pr['confident'] else '  (UNCLEAR: ask the user)'}")
    if tpl_pairs:
        print("Pairing (draft -> template):")
        for pr in tpl_pairs:
            print(f"  {Path(pr['a']).name} -> {Path(pr['b']).name if pr['b'] else 'NO MATCH'}"
                  f"  score={pr['score']}{'' if pr['confident'] else '  (UNCLEAR: ask the user)'}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
