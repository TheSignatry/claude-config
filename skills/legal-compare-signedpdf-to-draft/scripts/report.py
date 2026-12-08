#!/usr/bin/env python3
"""Render the chat summary and the attorney email from reviewed diff files.

    python3 scripts/report.py --signed diffA.json [diffB.json ...] [--template diffT.json ...] --out-dir OUT

Writes OUT/summary.md and OUT/attorney_email.md. Everything fixed is
written here, word for word, so it never varies: the tables, the method
note, the required DRAFT header and both disclaimers. Claude fills only the
places marked <!-- CLAUDE: ... --> (the cross-document judgement and the
attorney-facing wording) and deletes each marker once filled.

Refuses if any hunk is unclassified: an unreviewed difference must never
reach a summary.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import List

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lc_common import CLASSIFICATIONS, NORMALIZE_VERSION, load_json

INTERNAL_DISCLAIMER = ("This is informational only and is not professional advice. Review by the "
                       "appropriate internal team is required before use.")
EXTERNAL_DISCLAIMER = ("The Signatry does not provide legal, tax, financial, or other professional "
                       "advice. You should consult professional advisors concerning the legal, tax, "
                       "or financial consequences of your charitable activities.")
DRAFT_HEADER = "DRAFT — REQUIRES HUMAN REVIEW"

_NO_SPACE_BEFORE = set(",.;:)]}%'\"?!")
_NO_SPACE_AFTER = set("([{$#")


def detok(tokens: List[str]) -> str:
    out = ""
    for t in tokens:
        if out and not (t in _NO_SPACE_BEFORE or out[-1] in _NO_SPACE_AFTER):
            out += " "
        out += t
    return out


MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
DATE_RE = re.compile(rf"\b(?:{MONTHS})\s+(?:\d{{1,2}}|_+)?\s*,?\s*\d{{4}}\b|\b\d{{1,2}}\s*/\s*\d{{1,2}}\s*/\s*\d{{2,4}}\b")
PLACEHOLDER_RE = re.compile(r"_{3,}|\[\s*\]|\[[●•]\]|\bTBD\b|\[[A-Z][A-Z ]{1,30}\]|\bXX+\b")
EVEN_DATE_RE = re.compile(r"(?i)[^.]{0,80}\bof\s+even\s+date\b[^.]{0,80}")
EFFECTIVE_RE = re.compile(r"(?i)[^.]{0,100}\bEffective\s+Date\b[^.]{0,100}")
CONSENT_RE = re.compile(r"(?i)\b(?:consent|joinder|ratif\w*|acknowledg\w*|spous\w*)\b")


def _cell(s: str) -> str:
    return (s or "—").replace("|", "\\|").replace("\n", " ")


def _change_rows(diff: dict) -> List[str]:
    rows = []
    for h in diff["hunks"]:
        if h["classification"] != "change":
            continue
        where = h["location"] + (f" (p. {', '.join(map(str, h['pages']))})" if h.get("pages") else "")
        rows.append(f"| {h['id']} | {_cell(where)} | …{_cell(h['old_display'])}… | …{_cell(h['new_display'])}… |")
    return rows


def _status(diff: dict) -> str:
    n = sum(1 for h in diff["hunks"] if h["classification"] == "change")
    return "Identical (no text changes)" if n == 0 else f"Changed: {n} text change(s)"


def _candidates(name: str, tokens: List[str]) -> List[str]:
    text = detok(tokens)
    out = []
    dates = sorted(set(m.group().strip() for m in DATE_RE.finditer(text)))
    if dates:
        out.append(f"- {name}: dates found: {'; '.join(dates)}")
    for m in EFFECTIVE_RE.finditer(text):
        out.append(f"- {name}: Effective Date reference: “…{m.group().strip()}…”")
        break
    for m in EVEN_DATE_RE.finditer(text):
        out.append(f"- {name}: “of even date” reference: “…{m.group().strip()}…”")
    ph = sorted(set(m.group() for m in PLACEHOLDER_RE.finditer(text)))
    if ph:
        out.append(f"- {name}: unfilled placeholders in the signed text: {', '.join(ph)}")
    return out


def _is_consent(d: dict) -> bool:
    head = " ".join(d["target_streams"].get("body", [])[:40])
    return any(CONSENT_RE.search(x) for x in (d["target"]["name"], d["base"]["name"], head))


def _consent_candidates(signed: List[dict]) -> List[str]:
    """A consent or joinder signed alongside an agreement that changed may
    not cover the changed terms (a spouse who consented to the terms as
    drafted, before a section was added)."""
    out = []
    for c in signed:
        if not _is_consent(c):
            continue
        for o in signed:
            changes = [h for h in o["hunks"] if h["classification"] == "change"]
            if o is c or not changes or _is_consent(o):
                continue
            added = sum(h["paragraphs"] for h in changes if (h.get("paragraphs") or 1) > 1)
            extra = f", including {added} added paragraph(s)" if added else ""
            out.append(f"- {c['target']['name']} may rely on {o['target']['name']}, which has {len(changes)} "
                       f"text change(s){extra}: check whether the consent or joinder covers the changed terms.")
    return out


def build(signed: List[dict], templates: List[dict]) -> tuple:
    for d in signed + templates:
        bad = [h["id"] for h in d["hunks"] if h.get("classification") not in CLASSIFICATIONS]
        if bad:
            raise SystemExit(f"REFUSED: {d['base']['name']} has unclassified hunks: {', '.join(bad)}")

    s = ["# Signed PDF vs. draft comparison", ""]
    s.append("<!-- CLAUDE: one or two sentences: overall result across all documents, substantive changes first. -->")
    s.append("")
    email_docs = []
    for d in signed:
        draft, pdf = d["base"]["name"], d["target"]["name"]
        s += [f"## {draft}", "", f"Signed PDF: {pdf}  ", f"Result: **{_status(d)}**", ""]
        rows = _change_rows(d)
        if rows:
            s += ["### Changes (shown as tracked changes in the redline)", "",
                  "| Ref | Location | Draft | Signed PDF |", "|---|---|---|---|", *rows, ""]
        sig = d.get("signature_exceptions") or []
        if sig:
            s += ["### Signature exceptions", ""] + [f"- {x}" for x in sig] + [""]
        fills = [f"{h['location']}: {h.get('note') or h['new_text']}" for h in d["hunks"]
                 if h["classification"] == "handwriting"] + list(d.get("fill_ins") or [])
        if fills:
            s += ["### Handwritten fill-ins (comments in the redline, not text changes)", ""] + [f"- {x}" for x in fills] + [""]
        corrected = [h for h in d["hunks"] if h.get("corrected")]
        if corrected:
            s += ["### Read from the page image (the PDF text differed)", ""]
            s += [f"- {h['id']} {h['location']}"
                  + (f" (p. {', '.join(map(str, h.get('pages', [])))})" if h.get("pages") else "")
                  + f": the PDF text reads “{h['pdf_reading']['text']}”; the page image shows “{h['new_text']}”."
                  + (f" {h['note']}" if h.get("note") else "") for h in corrected] + [""]
        uncertain = [h for h in d["hunks"] if h.get("uncertain") and h["classification"] != "extraction_error"]
        if uncertain:
            s += ["### Uncertain readings (check the page)", ""]
            s += [f"- {h['id']} p. {', '.join(map(str, h.get('pages', [])))}: “{h['new_text']}” "
                  f"(OCR confidence {h.get('min_ocr_confidence')})" for h in uncertain] + [""]
        counts = {}
        for h in d["hunks"]:
            if h["classification"] != "change":
                counts[h["classification"]] = counts.get(h["classification"], 0) + 1
        if counts:
            s.append("Reviewed and not counted as changes: " +
                     ", ".join(f"{v} {k.replace('_', ' ')}" for k, v in sorted(counts.items())) + ".")
            s.append("")
        email_docs.append((draft, d))

    if templates:
        s += ["## Redline against the current template", ""]
        for d in templates:
            s += [f"### {d['target']['name']} vs. template {d['base']['name']}", "", f"Result: **{_status(d)}**", ""]
            rows = _change_rows(d)
            if rows:
                s += ["| Ref | Location | Template | Draft |", "|---|---|---|---|", *rows, ""]

    s += ["## Cross-document items for the attorney", "",
          "<!-- CLAUDE: judge each generated candidate below (date mismatches across documents, an execution "
          "date before the Effective Date, “of even date herewith” references, consents or joinders relying on "
          "changed terms, signature-block wording that differs between related agreements, unfilled "
          "placeholders, parties who have not signed). Keep only real issues, reworded plainly; delete this "
          "marker and the candidate list. -->", ""]
    for d in signed:
        s += _candidates(d["target"]["name"], d["target_streams"]["body"])
        for a in d.get("spacing_anomalies") or []:
            s.append(f"- {d['target']['name']}: stray space in “{a['text']}” (p. {a['page']})"
                     + (" (the draft has it too)" if a.get("same_in_draft") else ""))
    s += _consent_candidates(signed)
    s.append("")

    ocr = [f"{d['target']['name']} (pages {', '.join(map(str, d['ocr_pages']))})" for d in signed if d.get("ocr_pages")]
    masked = sum(sum(d.get("masked", {}).values()) for d in signed + templates)
    s += ["## Method", "",
          "- Each signed PDF was compared to its Word draft token by token, including every punctuation mark, "
          f"using one fixed normalizer (version {NORMALIZE_VERSION}).",
          f"- OCR: {'used for ' + '; '.join(ocr) + '. OCR readings were checked against the page images.' if ocr else 'not needed; every page had a text layer.'}",
          "- Not compared: formatting, fonts, spacing, line wrapping, quote style (curly vs. straight), dash style "
          "(hyphen vs. en/em dash), running footers, page-count fields and e-signature envelope IDs. Stray spaces "
          "inside dates and amounts are listed for review.",
          "- Headers and footnotes were compared separately from the body.",
          "- Every difference was checked against the page image and classified; each redline passed an "
          "automated proof (accepting all changes reproduces the signed text, rejecting them reproduces the draft).",
          ]
    n_corr = sum(1 for d in signed for h in d["hunks"] if h.get("corrected"))
    if n_corr:
        s.append(f"- {n_corr} reading(s) were taken from the page image because the PDF text layer or OCR "
                 "misread them; each is listed with the original reading.")
    if masked:
        s.append(f"- {masked} Restricted value(s) (account numbers or government IDs) were masked and left out "
                 "of the comparison under IT15. Report Restricted data in these files to the Technology Team "
                 "(IT14 Policy 10).")
    s += ["- Redlines open in All Markup view. If Word for Mac shows Simple Markup, choose Review > Display for "
          "Review > All Markup.", "", INTERNAL_DISCLAIMER, ""]

    e = [DRAFT_HEADER, "", "<!-- CLAUDE: greeting line -->", ""]
    intro = ("The signed PDFs were compared character by character, including punctuation, to the latest "
             "editable Word versions.")
    if templates:
        intro += " Those Word versions were then redlined against the current templates, and the redlines are attached."
    else:
        intro += " Redlines showing the differences are attached."
    e += [intro, ""]
    for draft, d in email_docs:
        items = [f"{h['location']}: “{h['old_phrase']}” → “{h['new_phrase']}”" for h in d["hunks"]
                 if h["classification"] == "change"]
        items += [f"Handwritten: {h['location']}: {h.get('note') or h['new_text']}" for h in d["hunks"]
                  if h["classification"] == "handwriting"] + [f"Handwritten: {x}" for x in d.get("fill_ins") or []]
        items += [f"Signature: {x}" for x in d.get("signature_exceptions") or []]
        e.append(f"{draft}:")
        e += [f"- {x}" for x in items] if items else ["- No differences from the draft."]
        e.append("")
    e += ["<!-- CLAUDE: cross-document notes for the attorney, if any (same items kept in the summary). -->", "",
          "<!-- CLAUDE: sign-off -->", "", EXTERNAL_DISCLAIMER, ""]
    return "\n".join(s), "\n".join(e)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--signed", nargs="*", default=[])
    ap.add_argument("--template", nargs="*", default=[])
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args(argv)
    summary, email = build([load_json(p) for p in args.signed], [load_json(p) for p in args.template])
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.md").write_text(summary, encoding="utf-8")
    (out / "attorney_email.md").write_text(email, encoding="utf-8")
    print(f"wrote {out / 'summary.md'} and {out / 'attorney_email.md'}")
    print("Fill every <!-- CLAUDE: ... --> marker, then delete the markers.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
