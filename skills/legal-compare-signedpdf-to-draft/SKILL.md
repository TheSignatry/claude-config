---
name: legal-compare-signedpdf-to-draft
description: Legal Signed PDF vs draft comparison skill. Compares signed PDF agreements to their editable Word drafts, then redlines the drafts against current Word templates, producing tracked-change redlines in All Markup, a change list and an attorney email summary. Use when someone uploads signed PDFs with Word drafts or templates, asks if a signed document matches its draft, what changed before signing, or for a redline against a template.
version: "1.0"
release_date: "2026-12-07"
---

# Legal Signed PDF vs. draft comparison

Goal: tell the user whether each signed PDF is the same legal version as its Word draft and, if not, exactly what changed. When templates are provided, also redline each verified Word draft against the current template (Part B). Deliver Word redlines with real Track Changes, left in All Markup view, plus a change list and an email summary an attorney can review. Accuracy matters more than speed: every reported difference must be verified, and nothing may be missed.

The user should not need to give any further instructions. If they upload the files with a one-line request, run the whole process below.

## Inputs
- One or more signed PDFs and the editable Word drafts (.docx) they were made from.
- Optional: the current Word templates, for the template redline in Part B.
- Pair files by name and agreement type, and show the pairing before starting. Ask only if a match is unclear. If templates were not uploaded, do Part A, then ask once whether the user wants a template redline.
- Optional context (which party is The Signatry, who signed first) helps decide what to put first.

## What counts as a change
- Compare content only, character by character: words, numbers, punctuation, defined terms and section numbers. Punctuation is always compared; a word-only comparison is not enough, because a moved comma or decimal point can change meaning. Ignore formatting, fonts, spacing, alignment, page breaks, line wrapping and curly vs. straight quotes, unless the user asks otherwise.
- Typed text in the PDF that differs from the draft, including filled-in blanks (such as a date typed into "December ___, 2020"), is a change. Show it as a tracked change.
- Handwritten fill-ins (dates, initials, names written in) and text struck through by hand are not text changes. Note them as Word comments and list them in the summary as fill-ins.
- Signatures:
  - If the signer named in the draft has signed their line, it is NOT a change. Leave it out of the change list and add no comment for it.
  - Do report signature exceptions: a line left unsigned, a signer added or removed, a signature block that differs from the draft (name, title, entity), a signature on a line meant for someone else, or a separate counterpart signature page. Removed or added signature-block text is a tracked change, and an unsigned line gets a comment.
- Not changes (formatting only): "3.1" typed in the PDF vs. automatic numbering in Word, footer page-count fields ("Page 1 of 4" vs. "Page 1 of 3"), DocuSign envelope IDs and running footers.

## Part A: signed PDF vs. Word draft
1. Check each PDF for a text layer (`pdffonts`, `pdftotext`). Scans have none, so OCR them: render at 300 dpi with `pdftoppm -r 300 -png`, then run `tesseract --psm 4`. Tell the user early if the PDFs are scans, since OCR adds risk. Extract in reading order (`pdftotext` without `-layout`), because `-layout` scrambles two-column pages. PDF text layers often drop words next to curly quotes (for example, (the "Company")); treat those gaps as extraction errors and verify the passage against the page image.
2. Extract the Word text with `pandoc -t plain --wrap=none`. Check the .docx for existing tracked changes or comments and tell the user if there are any.
3. Compare with Python `difflib.SequenceMatcher` (autojunk=False) on tokens that keep punctuation as separate tokens: `re.findall(r"[A-Za-z0-9]+|[^\sA-Za-z0-9]", text)`. First normalize curly quotes, dashes and non-breaking spaces, rejoin words hyphenated across line breaks, strip pandoc table borders, and turn pandoc superscripts such as `^(th)` back into plain text.
4. Check every flagged difference against the page image by eye (render with `pdftoppm`, crop and zoom). Sort each one into: real typed change, handwriting or signature, formatting only, or extraction/OCR error (such as "Ifa" for "If a"). Never report an extraction or OCR error as a change. Render the Word draft with `soffice --headless --convert-to pdf` to check automatic section numbering, because pandoc can miscount it. A block of text that appears deleted in one place and inserted in another is usually a layout reordering; confirm it is identical before dismissing it.
5. Build the redlines with the docx skill: unpack the draft, run merge_runs.py, then wrap edits in `<w:ins>`/`<w:del>` with author "Client Counsel". For a deleted paragraph, delete its runs and its paragraph mark. For an inserted paragraph, put `<w:ins/>` in the paragraph mark's rPr. Copy text exactly as it appears in the PDF, including odd spacing and unfilled placeholders, and mirror bold where the PDF shows it. Add comments with comment.py (`--author "Client Counsel"`). Anchor each comment to a paragraph that still exists after the edits, not to deleted text.
6. Save each file as `[original draft name]_redline to signed.docx`. Set All Markup (see "All Markup view" below). Validate with `validate.py --original <draft> --author "Client Counsel"`.
7. Proof step (required): accept all changes (`pandoc --track-changes=accept`) and run the comparison against the PDF again. Only signature or handwriting areas, formatting-only items and confirmed extraction errors may remain. Investigate anything else and fix it before delivering.
8. Render at least the changed pages to images and look at them.

## Part B: verified Word draft vs. current template
1. Use the verified Word draft from Part A as the revised version and the current template as the original.
2. Compare them with the same tokenizing as Part A step 3, and build the tracked changes with the docx skill on a copy of the template, using the same rules as Part A step 5 (author "Client Counsel").
3. Save each file as `[original draft name]_redline to template.docx`, set All Markup, and validate.
4. Proof step (required): accepting all changes must reproduce the draft's text, and rejecting all changes must reproduce the template's text. Fix anything else before delivering.
5. Summarize the substantive differences from the template by section, with old and new text, separately from the Part A findings.

## All Markup view (required for every redline)
- In `word/settings.xml`, replace any `<w:revisionView>` element with `<w:revisionView w:markup="true" w:comments="true" w:insDel="true" w:formatting="true"/>`, or remove it so all markup shows. Never leave a file set to show Simple Markup, No Markup or Original. Re-pack and re-validate after the change.
- Word for Mac can apply its own saved display preference when it opens a file, so tell the user: if a redline opens in Simple Markup, choose Review > Display for Review > All Markup.

## Deliverables
1. The redlined .docx files, sent to the user.
2. A chat summary, by document, with substantive changes first. For each document, say whether it is identical or changed. List each change by section or paragraph reference with the old and new text. List signature exceptions and handwritten fill-ins separately from changes. Do not list correctly signed lines.
3. Cross-document issues for the attorney: dates that don't match across documents (including an execution date earlier than the Effective Date), "of even date herewith" references, consents or joinders that rely on terms that changed, signature-block wording that differs between related agreements, placeholders left unfilled, and parties who haven't signed yet.
4. A short note on method: whether OCR was used, that punctuation was compared, and what was not compared (formatting, quote style).
5. A paste-ready email summary for the attorney, important information only. Say that the signed PDFs were compared character by character, including punctuation, to the latest editable Word versions; that those Word versions were then redlined against the current templates and the redlines are attached; then list, by document, only the differences from signing (filled-in dates, added signature pages or signers) and the cross-document notes. Start it with "DRAFT — REQUIRES HUMAN REVIEW" and end it with: "The Signatry does not provide legal, tax, financial, or other professional advice. You should consult professional advisors concerning the legal, tax, or financial consequences of your charitable activities." Tell the user they can remove both before sending to their own attorney.

## Rules
- Never guess at text you can't read. Flag it as uncertain and point to the page.
- Don't give legal conclusions. Flag issues for the attorney.
- Leave every redline in All Markup view, never Simple Markup.
- Follow The Signatry's data rules (IT14, IT15): do not process documents marked "Privileged" or "Board Only". Leave account numbers and government IDs out of the comparison and tell the user, and remind them to report Restricted data to the Technology Team.
- End the chat summary with: "This is informational only and is not professional advice. Review by the appropriate internal team is required before use."
