"""PDF text extraction for legal-compare-signedpdf-to-draft.

Every page is read in reading order (pdftotext -bbox-layout, never -layout,
which scrambles two-column pages) with a bounding box for every word. A page
with no usable text layer is OCR'd on its own (pdftoppm 300 dpi + tesseract
--psm 4, TSV output for per-word confidence), so a signed packet that mixes
a DocuSign PDF with a scanned counterpart page is handled page by page.
"""
from __future__ import annotations

import html
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from lc_common import run, which

OCR_DPI = 300
MIN_TEXT_LAYER_WORDS = 8          # fewer real words than this => the page is a scan
LOW_CONFIDENCE = 60.0             # tesseract word confidence below this => uncertain

ENVELOPE_RE = re.compile(r"(?i)\b(?:docu\s*sign|signnow|adobe\s*sign)\b.{0,20}\benvelope\s*id\b|\benvelope\s*id\s*:?\s*[0-9A-F]{8}-")
PAGE_COUNT_RE = re.compile(r"(?i)^\W*page\s+\d+\s+(?:of|/)\s+\d+\W*$")


@dataclass
class Word:
    text: str
    page: int
    x0: float
    y0: float
    x1: float
    y1: float
    conf: Optional[float] = None   # None = text layer (no confidence)


@dataclass
class Line:
    page: int
    words: List[Word]
    region: str = "body"           # body | header | footer | note | noise
    reason: str = ""

    @property
    def text(self) -> str:
        return " ".join(wd.text for wd in self.words)

    @property
    def y_mid(self) -> float:
        return (min(wd.y0 for wd in self.words) + max(wd.y1 for wd in self.words)) / 2


@dataclass
class Page:
    number: int
    width: float
    height: float
    method: str                    # "text" | "ocr"
    lines: List[Line] = field(default_factory=list)


_PAGE_RE = re.compile(r'<page width="([\d.]+)" height="([\d.]+)">(.*?)</page>', re.S)
_LINE_RE = re.compile(r"<line [^>]*>(.*?)</line>", re.S)
_WORD_RE = re.compile(
    r'<word xMin="([\d.-]+)" yMin="([\d.-]+)" xMax="([\d.-]+)" yMax="([\d.-]+)">(.*?)</word>', re.S)


def _text_layer_pages(pdf: Path) -> List[Page]:
    res = run(["pdftotext", "-bbox-layout", "-enc", "UTF-8", str(pdf), "-"])
    if res.returncode != 0:
        raise RuntimeError(f"pdftotext failed on {pdf}: {res.stderr.strip()}")
    pages = []
    for n, m in enumerate(_PAGE_RE.finditer(res.stdout), start=1):
        page = Page(n, float(m.group(1)), float(m.group(2)), "text")
        for lm in _LINE_RE.finditer(m.group(3)):
            words = [Word(html.unescape(wm.group(5)), n, *map(float, wm.group(1, 2, 3, 4)))
                     for wm in _WORD_RE.finditer(lm.group(1))]
            if words:
                page.lines.append(Line(n, words))
        pages.append(page)
    return pages


def page_needs_ocr(page: Page) -> bool:
    real = [wd for ln in page.lines if not ENVELOPE_RE.search(ln.text) for wd in ln.words]
    return len(real) < MIN_TEXT_LAYER_WORDS


def render_page(pdf: Path, number: int, dpi: int, out_prefix: Path) -> Path:
    res = run(["pdftoppm", "-r", str(dpi), "-f", str(number), "-l", str(number),
               "-png", "-singlefile", str(pdf), str(out_prefix)])
    if res.returncode != 0:
        raise RuntimeError(f"pdftoppm failed on {pdf} page {number}: {res.stderr.strip()}")
    return Path(str(out_prefix) + ".png")


def _ocr_page(pdf: Path, number: int, workdir: Path) -> Page:
    img = render_page(pdf, number, OCR_DPI, workdir / f"ocr-p{number}")
    res = run(["tesseract", str(img), "stdout", "--psm", "4", "tsv"])
    if res.returncode != 0:
        raise RuntimeError(f"tesseract failed on page {number}: {res.stderr.strip()}")
    scale = 72.0 / OCR_DPI
    width = height = 0.0
    lines: Dict[tuple, List[Word]] = {}
    order: List[tuple] = []
    for row in res.stdout.splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) < 12:
            continue
        level = cols[0]
        left, top, w_, h_ = (float(c) for c in cols[6:10])
        if level == "1":
            width, height = w_ * scale, h_ * scale
            continue
        if level != "5" or not cols[11].strip():
            continue
        key = (int(cols[2]), int(cols[3]), int(cols[4]))
        if key not in lines:
            lines[key] = []
            order.append(key)
        lines[key].append(Word(cols[11], number, left * scale, top * scale,
                               (left + w_) * scale, (top + h_) * scale, float(cols[10])))
    page = Page(number, width, height, "ocr")
    page.lines = [Line(number, lines[k]) for k in order]
    return page


def reorder_columns(page: Page) -> bool:
    """Read two-column stretches column by column. Returns True if reordered.

    pdftotext's own order can interleave two columns row by row when their
    paragraphs line up. A stretch of the page (between lines that cross the
    middle) is treated as two columns only when each side has at least
    three lines, no line crosses the gutter, and the two sides overlap for
    most of their height -- so a single-column page with the odd
    right-aligned line is never reordered. Side-by-side signature blocks
    come out left block first, matching a Word table's cell order.
    """
    if not page.lines:
        return False
    mid = page.width / 2
    def x0(ln): return min(wd.x0 for wd in ln.words)
    def x1(ln): return max(wd.x1 for wd in ln.words)
    def top(ln): return min(wd.y0 for wd in ln.words)
    def bot(ln): return max(wd.y1 for wd in ln.words)
    ordered = sorted(page.lines, key=lambda ln: (round(top(ln), 1), x0(ln)))
    segments, cur = [], []
    for ln in ordered:
        if x0(ln) < mid - 8 and x1(ln) > mid + 8:
            if cur:
                segments.append(cur)
                cur = []
            segments.append([ln])
        else:
            cur.append(ln)
    if cur:
        segments.append(cur)
    changed = False
    new: List[Line] = []
    for seg in segments:
        left = [ln for ln in seg if x1(ln) <= mid + 8]
        right = [ln for ln in seg if x0(ln) >= mid - 8 and ln not in left]
        if len(left) >= 3 and len(right) >= 3 and len(left) + len(right) == len(seg):
            l_top, l_bot = min(map(top, left)), max(map(bot, left))
            r_top, r_bot = min(map(top, right)), max(map(bot, right))
            overlap = min(l_bot, r_bot) - max(l_top, r_top)
            if overlap > 0.6 * min(l_bot - l_top, r_bot - r_top):
                new += sorted(left, key=top) + sorted(right, key=top)
                changed = True
                continue
        new += seg
    if changed:
        page.lines = new
    return changed


def extract_pdf(pdf, workdir, force_ocr: Optional[List[int]] = None) -> List[Page]:
    """All pages, text layer where usable, OCR otherwise (or where forced)."""
    pdf = Path(pdf)
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    pages = _text_layer_pages(pdf)
    force = set(force_ocr or [])
    out = []
    for page in pages:
        if page.number in force or page_needs_ocr(page):
            if not which("tesseract"):
                raise RuntimeError("page %d has no text layer and tesseract is not installed" % page.number)
            out.append(_ocr_page(pdf, page.number, workdir))
        else:
            out.append(page)
        out[-1].columns_reordered = reorder_columns(out[-1])  # type: ignore[attr-defined]
    return out


def classify_regions(pages: List[Page], margins: Dict[str, float],
                     has_header: bool, has_footer: bool) -> None:
    """Mark each line as header, footer, noise or body.

    Header/footer bands come from the draft's own page margins: Word places
    body text between the top and bottom margins, so a line centred above the
    top margin is header text and one below the bottom margin is footer text.
    Bands are only applied when the draft actually has header/footer text, so
    a draft without headers never loses body lines to the heuristic.
    """
    for page in pages:
        for ln in page.lines:
            if ENVELOPE_RE.search(ln.text):
                ln.region, ln.reason = "noise", "e-signature envelope ID"
            elif PAGE_COUNT_RE.match(ln.text):
                ln.region, ln.reason = "noise", "page-count field"
            elif has_header and ln.y_mid < margins["top"] - 2:
                ln.region = "header"
            elif ln.y_mid > page.height - margins["bottom"] + 2:
                if has_footer:
                    ln.region, ln.reason = "footer", "running footer (not compared)"
                elif re.fullmatch(r"\W*\d{1,3}\W*", ln.text):
                    ln.region, ln.reason = "noise", "bare page number"


def assign_footnotes(pages: List[Page], note_numbers: List[int]) -> Dict[int, List[Line]]:
    """Find each footnote's lines at the foot of the body area.

    On a page, the footnote block starts at the first body line in the lower
    half of the page that begins with the next expected note number; every
    body line after it belongs to notes, split at lines starting with the
    following numbers. Unnumbered lines at the top of the next page's note
    area (a continued footnote) are not detected and will surface as body
    differences for review.
    """
    found: Dict[int, List[Line]] = {}
    if not note_numbers:
        return found
    queue = list(note_numbers)
    for page in pages:
        body = [ln for ln in page.lines if ln.region == "body"]
        current = None
        for ln in body:
            first = ln.words[0].text.strip()
            starts_next = queue and (first == str(queue[0]) or re.match(rf"^{queue[0]}(?=[^\d])", first))
            if starts_next and (current is not None or ln.y_mid > page.height / 2):
                current = queue.pop(0)
                found[current] = []
            if current is not None:
                ln.region = "note"
                found[current].append(ln)
    return found
