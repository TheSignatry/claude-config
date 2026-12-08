---
name: legal-compare-signedpdf-to-draft
description: Compares signed PDF agreements to their editable Word drafts, then redlines the drafts against current Word templates, producing tracked-change redlines in All Markup, a change list and an attorney email summary. Use when someone uploads signed PDFs with Word drafts or templates, asks if a signed document matches its draft, what changed before signing, or for a redline against a template.
version: "2.1"
release_date: "2026-12-07"
---

# Legal Signed PDF vs. draft comparison

Goal: tell the user whether each signed PDF is the same legal version as its Word draft and, if not, exactly what changed. When templates are provided, also redline each verified Word draft against the current template (Part B). Deliver Word redlines with real Track Changes, left in All Markup view, plus a change list and an email summary an attorney can review. Accuracy matters more than speed: every reported difference must be verified, and nothing may be missed.

The user should not need to give any further instructions. If they upload the files with a one-line request, run the whole process below.

## How the work is split

The scripts in `scripts/` do everything mechanical, identically on every run: extraction (with per-page OCR), normalization, the comparison, building the tracked changes, the proof, and the fixed report text. Your job is the judgement the scripts cannot make: classifying each difference against the page image, signatures and handwriting, cross-document issues, and the wording of the summary. Never hand-edit `diff.json` or Word XML, and never bypass a script that refuses: fix the cause it names.

Run the scripts; read their source only when a script fails and you need to understand why. `scripts/lc_common.py` and `scripts/lc_pdf.py` are shared libraries the others import, never run directly. Requires poppler (`pdftotext`, `pdftoppm`; its `pdftohtml` supplies bold text) and, for scanned pages, `tesseract`. LibreOffice is optional: `proof.py --render` uses it for a PDF of the redline, or falls back to Pandoc's marked-up view. Work in one output folder, `OUT` below.

## Step 1: Preflight

`python3 scripts/preflight.py <every uploaded file> --out OUT/preflight.json`

- Exit 2 means a document is marked Privileged or Board Only: stop, do not process it, point the user to IT15, and remind them to report it to the Technology Team (IT14 Policy 10).
- Show the user the proposed pairing (signed PDF to draft, draft to template). Ask only about pairs marked UNCLEAR.
- If a PDF has scanned pages, tell the user early that OCR is needed for those pages, since OCR adds risk.
- If a draft already has tracked changes or comments, tell the user and ask whether to accept or reject them before comparing.
- If no templates were uploaded, do Part A, then ask once whether the user wants a template redline.
- Optional context (which party is The Signatry, who signed first) helps decide what to put first in the summary.

## Part A: signed PDF vs. Word draft

1. Compare: `python3 scripts/compare.py signed --pdf SIGNED.pdf --docx DRAFT.docx --out OUT/<name>.json --images`. The body, each footnote and the page headers are compared separately; running footers, page counts and e-signature envelope IDs are listed under `ignored`, never compared. Restricted values are masked (see Rules).
2. Review: `python3 scripts/classify.py OUT/<name>.json --list`. For every hunk, open its cropped page image (`images`) and decide what it is, using "Classifying differences" below. Record each decision with `classify.py --set ID=<classification>`, adding `--note ID="..."` for anything not obvious (always for extraction errors and moves, saying what the page image shows). Treat `suggested` values as hints to verify, never as decisions. If a real change sits beside a misread (a typed name next to an OCR error), never classify the whole hunk `extraction_error`: classify it `change` and add `--correct ID="<what the page image shows>"` with a `--note`. The redline then tracks the corrected text, and the summary lists the original reading.
3. Look at every page image that holds a signature block, a blank or a date line, even with no hunk there: handwriting is not in the text layer. Record what you find with `--signature-exception "..."`, `--fill-in "..."`, and `--anchor-comment "<text in that paragraph>" "<comment>"` (or `--comment ID="..."` on a hunk).
4. Build: `python3 scripts/build_redline.py --diff OUT/<name>.json --out-dir OUT`. This writes `[draft name]_redline to signed.docx` with every `change` as a tracked change by "Client Counsel", plus your comments, in All Markup view. Added sections come in as separate paragraphs with the PDF's bold text, read from the page layout. If the build prints `LAYOUT:`, add a `--comment` on each hunk it names, then rebuild.
5. Proof (required): `python3 scripts/proof.py --diff OUT/<name>.json --redline "OUT/<file>" --render`. It must print PROOF PASSED. A failure names the exact text: correct the classification or the cause, rebuild, and prove again. Never deliver a redline that has not passed.
6. Look at the changed pages in the `--render` PDF. If proof.py reports no PDF, read the `.markup.md` file it wrote instead (insertions and deletions are marked) and check each change sits where the signed PDF has it; if neither was possible, say the redline could not be rendered. Render warnings never block delivery; a FAIL line always does, including the docx skill's schema check when it runs.

Write comments an attorney can act on. Say what the page shows and what it affects, and point out what is still wrong nearby. Examples: wording that no longer fits after a change ("all of the members" after a member was removed), or a stray space in a date or amount ("12/2/ 2026").

## Classifying differences

- `change`: typed text in the PDF that differs from the draft, including a filled-in blank (a date typed into "December ___, 2020"). Punctuation always counts: a moved comma or decimal point can change meaning.
- `handwriting`: handwritten fill-ins (dates, initials, names written in) and text struck through by hand. Not text changes; give them a `--comment` and they are listed as fill-ins.
- `signature`: a signature, or text that appears only because of one. If the signer named in the draft signed their line, it is not a change; add no comment. Report signature exceptions instead: a line left unsigned, a signer added or removed, a signature block that differs from the draft (name, title, entity), a signature on a line meant for someone else, or a separate counterpart signature page. Removed or added signature-block text is a `change`; an unsigned line gets a comment.
- `formatting`: "3.1" typed in the PDF vs. automatic numbering in Word, footer page-count fields, layout-only differences.
- `extraction_error`: the PDF text layer or OCR misread the page (for example "Ifa" for "If a", or a word dropped beside a curly quote). Confirm against the page image first; never report one as a change.
- `moved`: a block deleted in one place and inserted in another, confirmed identical.
- `restricted_excluded`: the difference involves a masked Restricted value.
- Never guess at text you can't read. If the image is unclear (hunks marked UNCERTAIN have low OCR confidence), say so in the note and the summary, with the page.

## Part B: verified Word draft vs. current template

1. Compare: `python3 scripts/compare.py template --template TEMPLATE.docx --docx DRAFT.docx --out OUT/<name>_template.json`. Paragraphs are matched first, then words, so added or removed paragraphs come through as whole paragraphs with the draft's numbering.
2. Classify every hunk `change` unless it involves masked data (`restricted_excluded`), then build and prove as in Part A steps 4 and 5. The output is `[draft name]_redline to template.docx`. The proof requires accepting all changes to reproduce the draft and rejecting them to reproduce the template.

## Deliverables

1. Run `python3 scripts/report.py --signed OUT/<each signed diff>.json --template OUT/<each template diff>.json --out-dir OUT`. It writes `summary.md` and `attorney_email.md`, including the tables, the method note, the DRAFT header and both disclaimers, word for word. Fill each `<!-- CLAUDE: ... -->` marker, then delete it.
2. Cross-document issues: the report lists candidates (dates, Effective Date and "of even date herewith" references, unfilled placeholders, stray spaces in dates and amounts, and consents or joinders signed alongside an agreement that changed). Keep only real issues and add what only you can judge: an execution date earlier than the Effective Date, a consent or joinder that may not cover terms added or changed in the agreement it consents to (and any joinder or consent the changed agreement now requires but no document provides), signature-block wording that differs between related agreements, and parties who haven't signed yet.
3. Send the user the redlined .docx files and the summary (in chat, substantive changes first). Give them the email as paste-ready text and tell them they can remove the DRAFT header and the disclaimer before sending it to their own attorney. If a redline opens in Simple Markup on Word for Mac, they can choose Review > Display for Review > All Markup.

## Rules

- Don't give legal conclusions. Flag issues for the attorney.
- Follow The Signatry's data rules (IT14, IT15): never process documents marked "Privileged" or "Board Only" (the scripts stop on these). Account numbers and government IDs are masked and left out of the comparison; tell the user when the report says values were masked, and remind them to report Restricted data to the Technology Team.
- The summary ends with the internal disclaimer `report.py` writes; do not remove it.
