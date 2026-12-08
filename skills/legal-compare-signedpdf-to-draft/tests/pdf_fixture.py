"""Build small synthetic "signed" PDFs for the tests with reportlab.

    make_pdf(path, pages=[["GRANT AGREEMENT", "This Grant ...", ...], [...]],
             header="Grant Agreement", footer="Confidential",
             footnotes={1: ["1 Net of expenses."]}, scanned_pages={2})

Each page is a list of paragraphs; long paragraphs are wrapped, and one
starting with "**" is set in bold (the marker is not printed). A page in
scanned_pages is rasterized (pdftoppm, 200 dpi) and re-embedded as an image
with no text layer, like a scanned counterpart signature page.
"""
from __future__ import annotations

import subprocess
import tempfile
import textwrap
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

W, H = letter
MARGIN = 72
LEADING = 14


def _draw_pages(c, pages, header, footer, footnotes, columns_page=None, wrap=95):
    for n, paras in enumerate(pages, start=1):
        c.setFont("Times-Roman", 11)
        if header:
            c.drawString(MARGIN, H - 45, header)
        if footer:
            c.drawString(MARGIN, 40, footer)
        if n == columns_page:
            half = (len(paras) + 1) // 2
            for col, chunk in enumerate((paras[:half], paras[half:])):
                y = H - MARGIN - 12
                for p in chunk:
                    for line in textwrap.wrap(p, 42):
                        c.drawString(MARGIN + col * 240, y, line)
                        y -= LEADING
                    y -= 4
        else:
            y = H - MARGIN - 12
            for p in paras:
                bold = p.startswith("**")
                c.setFont("Times-Bold" if bold else "Times-Roman", 11)
                for line in textwrap.wrap(p[2:] if bold else p, wrap, break_on_hyphens=False) or [""]:
                    c.drawString(MARGIN, y, line)
                    y -= LEADING
                y -= 4
            c.setFont("Times-Roman", 11)
        notes = (footnotes or {}).get(n, [])
        y = MARGIN + 10 + LEADING * (len(notes) - 1)
        c.setFont("Times-Roman", 9)
        for note in notes:
            c.drawString(MARGIN, y, note)
            y -= LEADING
        c.showPage()


def make_pdf(path, pages, header=None, footer=None, footnotes=None, scanned_pages=(),
             columns_page=None, wrap=95):
    path = Path(path)
    c = canvas.Canvas(str(path), pagesize=letter)
    _draw_pages(c, pages, header, footer, footnotes, columns_page, wrap)
    c.save()
    if not scanned_pages:
        return path
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        images = {}
        for n in scanned_pages:
            prefix = td / f"p{n}"
            subprocess.run(["pdftoppm", "-r", "200", "-f", str(n), "-l", str(n), "-png",
                            "-singlefile", str(path), str(prefix)], check=True)
            images[n] = str(prefix) + ".png"
        out = canvas.Canvas(str(path) + ".tmp", pagesize=letter)
        text_only = td / "text.pdf"
        path.replace(text_only)
        # Rebuild: scanned pages as images, the rest redrawn as text.
        for n, paras in enumerate(pages, start=1):
            if n in images:
                out.drawImage(images[n], 0, 0, W, H)
                out.showPage()
            else:
                _draw_pages(out, [paras], header, footer, {1: (footnotes or {}).get(n, [])} if footnotes else None)
        out.save()
        Path(str(path) + ".tmp").replace(path)
    return path
