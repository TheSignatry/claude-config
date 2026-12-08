#!/usr/bin/env python3
"""Compare a signed PDF to its Word draft, or a Word draft to its template,
and write diff.json: every difference ("hunk") with the evidence needed to
classify it and the exact XML positions the redline builder will edit.

    python3 scripts/compare.py signed   --pdf SIGNED.pdf --docx DRAFT.docx --out diff.json [--images] [--force-ocr 3,4]
    python3 scripts/compare.py template --template TEMPLATE.docx --docx DRAFT.docx --out diff.json

Signed mode compares three things separately, so none pollutes the others:
the body, each footnote/endnote, and page headers. Running footers, page
counts and e-signature envelope IDs are recorded under "ignored", never
compared. Restricted values (SSNs, EINs, account and card numbers) are
masked on both sides before comparing and never written to diff.json.

Exit status: 0 = written (hunks may need review); 2 = refused (a stop
marking such as "Privileged" or "Board Only" was found).
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from difflib import SequenceMatcher
from pathlib import Path
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lc_common import (MASK_TOKEN, NORMALIZE_VERSION, DocxText, Stream, Token,
                       dump_json, find_stop_markings, location_label, mask_tokens,
                       sha256_file, tokens_with_spans)
import lc_pdf

CONTEXT = 6


# --------------------------------------------------------------------------
# PDF side: lines -> tokens with page/bbox/confidence provenance
# --------------------------------------------------------------------------

class PdfTok:
    __slots__ = ("text", "sp", "page", "bbox", "conf", "bold", "brk")

    def __init__(self, text, sp, page, bbox, conf, bold=False, brk=False):
        self.text, self.sp, self.page, self.bbox, self.conf = text, sp, page, bbox, conf
        self.bold, self.brk = bold, brk


def _draft_vocab(doc: DocxText) -> Tuple[set, set]:
    words, compounds = set(), set()
    for paras in doc.paragraphs.values():
        for p in paras:
            low = p.text.lower()
            words.update(t for t, _, _ in tokens_with_spans(low))
            compounds.update(re.findall(r"[^\W_]+-[^\W_]+", low.replace("‑", "-")))
    return words, compounds


def lines_to_tokens(lines: List[lc_pdf.Line], vocab: Tuple[set, set], decisions: list) -> List[PdfTok]:
    words_vocab, compounds = vocab
    seq = [(wd, li) for li, ln in enumerate(lines) for wd in ln.words]
    out: List[PdfTok] = []
    i = 0
    first = True
    while i < len(seq):
        wd, li = seq[i]
        text = wd.text
        glue_next = False
        # A word ending in "-" at the end of a line, followed by another line.
        if (text.endswith("-") and len(text) > 1 and i + 1 < len(seq)
                and seq[i + 1][1] != li and lines[li].words[-1] is wd):
            nxt = seq[i + 1][0].text
            stem = text[:-1]
            joined, hyph = (stem + nxt).lower(), (stem + "-" + nxt).lower()
            joined_core = re.sub(r"\W+$", "", joined)
            hyph_core = re.sub(r"\W+$", "", hyph)
            if hyph_core in compounds:
                decision = "kept hyphen (compound in draft)"
                text = text + nxt
            elif joined_core in words_vocab:
                decision = "rejoined (line-break hyphenation)"
                text = stem + nxt
            else:
                decision = "kept hyphen (not found in draft either way)"
                text = text + nxt
            glue_next = True
            decisions.append({"page": wd.page, "pdf": f"{wd.text} / {nxt}", "decision": decision})
        conf = wd.conf
        if glue_next and seq[i + 1][0].conf is not None:
            conf = min(c for c in (wd.conf, seq[i + 1][0].conf) if c is not None)
        # The (possibly rejoined) word is tokenized as one string, so
        # "bene-" + "ficiary" yields the single token "beneficiary".
        # brk: the first token of a line that starts a paragraph (layout only).
        starts_para = lines[li].para_break and lines[li].words[0] is wd
        for k, (tok, _, _) in enumerate(tokens_with_spans(text)):
            out.append(PdfTok(tok, (k == 0 and not first), wd.page,
                              [wd.x0, wd.y0, wd.x1, wd.y1], conf, wd.bold, k == 0 and starts_para))
        first = False
        i += 2 if glue_next else 1
    return out


# --------------------------------------------------------------------------
# Hunks
# --------------------------------------------------------------------------

def _render(tokens: List[str], spaces: List[bool]) -> str:
    s = ""
    for i, (t, sp) in enumerate(zip(tokens, spaces)):
        s += (" " if sp and i else "") + t
    return s


def _phrase(before, side, after, bold=False) -> str:
    def join(parts):
        out = ""
        for i, (t, sp) in enumerate(parts):
            out += (" " if sp and i else "") + t
        return out
    left, mid, right = join(before), join(side), join(after)
    if bold:
        mid = f"**{mid}**" if mid else "**(nothing)**"
    sp_mid = bool(side) and side[0][1]
    sp_right = bool(after) and after[0][1]
    out = left
    if mid:
        out += (" " if out and (sp_mid or bold) else "") + mid
    if right:
        out += (" " if out and (sp_right or (bold and not side)) else "") + right
    return out.strip()


def _pos(tok: Token) -> list:
    return [tok.part, tok.para, tok.start, tok.end, tok.editable]


def _slide(opcodes, base: Stream, a: List[str], b: List[str]):
    """Shift each pure deletion/insertion along a run of identical tokens to
    the position that best matches paragraph boundaries.

    "x. 2.2 Text." minus "2.2 Text." can be read as deleting ". 2.2 Text" or
    "2.2 Text." -- the same tokens, but only the second is a whole paragraph.
    Diff libraries pick arbitrarily; the redline builder needs the second.
    """
    def para_start(i):
        return i < len(base.tokens) and (i == 0 or (base.tokens[i].part, base.tokens[i].para) !=
                                         (base.tokens[i - 1].part, base.tokens[i - 1].para))

    def para_end(i):
        return 0 <= i < len(base.tokens) and (i == len(base.tokens) - 1 or (base.tokens[i].part, base.tokens[i].para) !=
                                              (base.tokens[i + 1].part, base.tokens[i + 1].para))

    out = []
    for op, a0, a1, b0, b1 in opcodes:
        if op == "delete":
            while a0 > 0 and b0 > 0 and a[a0 - 1] == a[a1 - 1] and a[a0 - 1] == b[b0 - 1]:
                a0, a1, b0, b1 = a0 - 1, a1 - 1, b0 - 1, b1 - 1
            best = (para_start(a0) * 2 + para_end(a1 - 1), 0)
            d = 0
            while a1 + d < len(a) and b0 + d < len(b) and a[a0 + d] == a[a1 + d] == b[b0 + d]:
                d += 1
                score = para_start(a0 + d) * 2 + para_end(a1 + d - 1)
                if score > best[0]:
                    best = (score, d)
            d = best[1]
            out.append((op, a0 + d, a1 + d, b0 + d, b1 + d))
        elif op == "insert":
            while a0 > 0 and b0 > 0 and b[b0 - 1] == b[b1 - 1] and a[a0 - 1] == b[b0 - 1]:
                a0, a1, b0, b1 = a0 - 1, a1 - 1, b0 - 1, b1 - 1
            best = (para_start(a0) * 2 + para_end(a0 - 1), 0)
            d = 0
            while b1 + d < len(b) and a0 + d < len(a) and b[b0 + d] == b[b1 + d] == a[a0 + d]:
                d += 1
                score = para_start(a0 + d) * 2 + para_end(a0 + d - 1)
                if score > best[0]:
                    best = (score, d)
            d = best[1]
            out.append((op, a0 + d, a1 + d, b0 + d, b1 + d))
        else:
            out.append((op, a0, a1, b0, b1))
    return out


def _prefer_punctuation_moves(opcodes, a: List[str], b: List[str]) -> list:
    """When a word and a punctuation mark swap places ("30, 2021" became
    "30 2021,"), report the punctuation as moved, not the word: the diff
    may equally say "2021" moved, but the comma is what changed."""
    ops = [tuple(o) for o in opcodes]
    out, i = [], 0
    while i < len(ops):
        if i + 2 < len(ops) and ops[i + 1][0] == "equal":
            x, e, y = ops[i], ops[i + 1], ops[i + 2]
            eq = a[e[1]:e[2]]
            if ({x[0], y[0]} == {"insert", "delete"} and len(eq) <= 2 and not any(_is_alnum(t) for t in eq)):
                moved = (b[x[3]:x[4]] if x[0] == "insert" else a[x[1]:x[2]])
                other = (a[y[1]:y[2]] if y[0] == "delete" else b[y[3]:y[4]])
                if moved == other and any(_is_alnum(t) for t in moved):
                    m, k = len(eq), len(moved)
                    if x[0] == "insert":   # a: E X   b: X E
                        ia, jb = x[1], x[3]
                        out += [("delete", ia, ia + m, jb, jb), ("equal", ia + m, ia + m + k, jb, jb + k),
                                ("insert", ia + m + k, ia + m + k, jb + k, jb + k + m)]
                    else:                  # a: X E   b: E X
                        ia, jb = x[1], x[3]
                        out += [("insert", ia, ia, jb, jb + m), ("equal", ia, ia + k, jb + m, jb + m + k),
                                ("delete", ia + k, ia + k + m, jb + m + k, jb + m + k)]
                    i += 3
                    continue
        out.append(ops[i])
        i += 1
    return out


_CURRENCY = set("$€£¥")
_NUM_PUNCT = set(".,/:-")


def _is_alnum(t: str) -> bool:
    return bool(re.match(r"[^\W_]", t))


def _expand_to_words(opcodes, a: List[str], b: List[str], a_sp: List[bool], b_sp: List[bool],
                     same_para) -> list:
    """Widen each change that touches a word or number to the whole of it.

    "$10,000.00" -> "$1,000.00" otherwise diffs as "10" -> "1", which a
    redline shows as "$110,000.00". A change made only of punctuation (the
    comma in "2021, describing") is left alone, so it stays one struck comma.
    Tokens pulled in are equal on both sides, so the result is still exact.
    """
    out = []
    for op, a0, a1, b0, b1 in opcodes:
        if op == "equal" or not any(_is_alnum(t) for t in a[a0:a1] + b[b0:b1]):
            out.append([op, a0, a1, b0, b1])
            continue

        def attached_left():  # is the first changed token glued to what precedes it?
            if a1 > a0:
                return not a_sp[a0]
            return b1 > b0 and not b_sp[b0]

        # Only a change that starts (ends) with a letter or digit is inside a
        # word; ", Inc." appended after "Ministries" stays a pure insertion.
        starts_in_word = (a1 > a0 and _is_alnum(a[a0])) or (b1 > b0 and _is_alnum(b[b0]))
        ends_in_word = (a1 > a0 and _is_alnum(a[a1 - 1])) or (b1 > b0 and _is_alnum(b[b1 - 1]))

        while starts_in_word and a0 > 0 and b0 > 0 and a[a0 - 1] == b[b0 - 1] and same_para(a0 - 1, a0 if a0 < len(a) else a0 - 1):
            prev = a[a0 - 1]
            glued = attached_left()
            if glued and (_is_alnum(prev) or prev in _CURRENCY or
                          (prev in _NUM_PUNCT and a0 >= 2 and not a_sp[a0 - 1] and _is_alnum(a[a0 - 2]))):
                a0, b0 = a0 - 1, b0 - 1
            else:
                break
        while ends_in_word and a1 < len(a) and b1 < len(b) and a[a1] == b[b1] and not a_sp[a1] and same_para(a1 - 1 if a1 else a1, a1):
            nxt = a[a1]
            follow_ok = a1 + 1 < len(a) and not a_sp[a1 + 1] and _is_alnum(a[a1 + 1])
            if _is_alnum(nxt) or nxt == "%" or (nxt in _NUM_PUNCT and follow_ok):
                a1, b1 = a1 + 1, b1 + 1
            else:
                break
        out.append(["replace" if (a1 > a0 and b1 > b0) else op, a0, a1, b0, b1])
    # Merge changes that now touch or overlap; rebuild the equal runs between.
    merged = []
    for o in out:
        if o[0] == "equal":
            continue
        if merged and o[1] <= merged[-1][2] and o[3] <= merged[-1][4]:
            m = merged[-1]
            m[1], m[2], m[3], m[4] = min(m[1], o[1]), max(m[2], o[2]), min(m[3], o[3]), max(m[4], o[4])
            m[0] = "replace" if (m[2] > m[1] and m[4] > m[3]) else ("delete" if m[2] > m[1] else "insert")
        else:
            merged.append(list(o))
    return [tuple(m) for m in merged]


COALESCE_MAX_EQUAL = 3


def _coalesce(opcodes: list) -> list:
    """Join changes separated by a few coincidentally equal tokens.

    A new section that replaces "The rest of this page is intentionally left
    blank" shares words like "the", "of" and "this" with it; a word diff
    matches them and shreds one replacement into many interleaved pieces.
    Like diff-match-patch's semantic cleanup, an equal run of at most 3
    tokens is absorbed when both changes around it are at least three times
    as long as the run. Small separate edits ("$5,000 within 30 days" to
    "$7,500 within 45 days") stay separate. Tokens absorbed are equal on
    both sides, so the result is still exact.
    """
    changes = [list(o) for o in opcodes if o[0] != "equal"]
    size = lambda c: max(c[2] - c[1], c[4] - c[3])  # noqa: E731
    merged = True
    while merged:
        merged = False
        for i in range(len(changes) - 1):
            x, y = changes[i], changes[i + 1]
            gap = y[1] - x[2]
            if gap == y[3] - x[4] and 0 < gap <= COALESCE_MAX_EQUAL and min(size(x), size(y)) >= 3 * gap:
                x[2], x[4] = y[2], y[4]
                x[0] = "replace" if (x[2] > x[1] and x[4] > x[3]) else ("delete" if x[2] > x[1] else "insert")
                del changes[i + 1]
                merged = True
                break
    return [tuple(c) for c in changes]


def _paragraph_opcodes(base: Stream, a: List[str], other: Stream, b: List[str]) -> list:
    """Word-to-Word opcodes: match paragraphs first, then words inside each
    matched pair, as Word's own Compare does. A paragraph present on only
    one side becomes a whole-paragraph insertion or deletion instead of
    being smeared across its neighbours."""
    def groups(st: Stream):
        out, start = [], 0
        for i in range(1, len(st.tokens) + 1):
            if i == len(st.tokens) or (st.tokens[i].part, st.tokens[i].para) != (st.tokens[i - 1].part, st.tokens[i - 1].para):
                out.append((start, i))
                start = i
        return out
    ga, gb = groups(base), groups(other)
    ka = [tuple(a[s:e]) for s, e in ga]
    kb = [tuple(b[s:e]) for s, e in gb]
    ops = []

    def emit(op, i0, i1, j0, j1):
        a0 = ga[i0][0] if i0 < len(ga) else len(a)
        a1 = ga[i1 - 1][1] if i1 > i0 else a0
        b0 = gb[j0][0] if j0 < len(gb) else len(b)
        b1 = gb[j1 - 1][1] if j1 > j0 else b0
        if op == "pair":
            sm = SequenceMatcher(None, a[a0:a1], b[b0:b1], autojunk=False)
            ops.extend((o, x0 + a0, x1 + a0, y0 + b0, y1 + b0) for o, x0, x1, y0, y1 in sm.get_opcodes())
        else:
            ops.append((op, a0, a1, b0, b1))

    def sim(x, y):
        return SequenceMatcher(None, x, y, autojunk=False).ratio()

    for op, i0, i1, j0, j1 in SequenceMatcher(None, ka, kb, autojunk=False).get_opcodes():
        if op in ("equal", "insert", "delete"):
            emit(op, i0, i1, j0, j1)
            continue
        i, j = i0, j0
        while i < i1 or j < j1:
            if i < i1 and j < j1 and sim(ka[i], kb[j]) >= 0.5:
                emit("pair", i, i + 1, j, j + 1)
                i, j = i + 1, j + 1
            elif j < j1 and (i >= i1 or any(sim(ka[i], kb[x]) >= 0.5 for x in range(j + 1, j1))):
                emit("insert", i, i, j, j + 1)
                j += 1
            elif i < i1:
                emit("delete", i, i + 1, j, j)
                i += 1
    return ops


def build_hunks(stream_name: str, base: Stream, base_texts: List[str],
                target_texts: List[str], target_sp: List[bool],
                doc: DocxText, target_meta: Optional[List[PdfTok]],
                start_id: int, extra: Optional[dict] = None,
                opcodes: Optional[list] = None) -> List[dict]:
    if opcodes is None:
        opcodes = SequenceMatcher(None, base_texts, target_texts, autojunk=False).get_opcodes()
    opcodes = _prefer_punctuation_moves(opcodes, base_texts, target_texts)
    opcodes = _slide(opcodes, base, base_texts, target_texts)

    def same_para(i, j):
        if not (0 <= i < len(base.tokens) and 0 <= j < len(base.tokens)):
            return True
        return (base.tokens[i].part, base.tokens[i].para) == (base.tokens[j].part, base.tokens[j].para)

    opcodes = _expand_to_words(opcodes, base_texts, target_texts,
                               [t.space_before for t in base.tokens], target_sp, same_para)
    opcodes = _coalesce(opcodes)
    hunks = []
    hid = start_id
    for op, a0, a1, b0, b1 in opcodes:
        if op == "equal":
            continue
        hid += 1
        old = base.tokens[a0:a1]
        before = base.tokens[a0 - 1] if a0 > 0 else None
        after = base.tokens[a0] if a0 < len(base.tokens) else None
        ref = old[0] if old else (before or after)
        h = {
            "id": f"{stream_name[:1].upper()}{hid}",
            "stream": stream_name,
            "op": {"replace": "replace", "delete": "delete", "insert": "insert"}[op],
            "old_text": _render(base_texts[a0:a1], [t.space_before for t in old]),
            "new_text": _render(target_texts[b0:b1], target_sp[b0:b1]),
            "old_tokens": base_texts[a0:a1],
            "new_tokens": [{"t": t, "sp": sp} for t, sp in zip(target_texts[b0:b1], target_sp[b0:b1])],
            "target_span": [b0, b1],
            "old_positions": [_pos(t) for t in old],
            "anchor_before": _pos(before) if before else None,
            "anchor_after": _pos(after) if after else None,
            "context_before": " ".join(base_texts[max(0, a0 - CONTEXT):a0]),
            "context_after": " ".join(base_texts[a1:a1 + CONTEXT]),
            "location": location_label(doc, ref.part, ref.para) if ref else "",
            "touches_autonumber": any(not t.editable for t in old),
            "involves_masked": MASK_TOKEN in base_texts[a0:a1] + target_texts[b0:b1],
            "suggested": None,
            "classification": None,
            "note": "",
            "comment": "",
            "bold": False,
            "new_paragraph": False,
            "_b0": b0,
        }
        # Readable phrases with each token's real spacing: a few tokens of
        # base context either side of the old (or new) text.
        cb = base.tokens[max(0, a0 - CONTEXT):a0]
        ca = base.tokens[a1:a1 + CONTEXT]
        before = [(t.text, t.space_before) for t in cb]
        after = [(t.text, t.space_before) for t in ca]
        old_side = [(t.text, t.space_before) for t in old]
        new_side = list(zip(target_texts[b0:b1], target_sp[b0:b1]))
        h["ctx_before"], h["ctx_after"] = before, after
        h["old_phrase"] = _phrase(before, old_side, after)
        h["new_phrase"] = _phrase(before, new_side, after)
        h["old_display"] = _phrase(before, old_side, after, bold=True)
        h["new_display"] = _phrase(before, new_side, after, bold=True)
        if target_meta is not None:
            span = target_meta[b0:b1] or [m for m in (target_meta[b0 - 1] if b0 > 0 else None,
                                                     target_meta[b0] if b0 < len(target_meta) else None) if m]
            pages: Dict[int, list] = {}
            for m in span:
                bb = pages.setdefault(m.page, list(m.bbox))
                bb[0], bb[1] = min(bb[0], m.bbox[0]), min(bb[1], m.bbox[1])
                bb[2], bb[3] = max(bb[2], m.bbox[2]), max(bb[3], m.bbox[3])
            h["pages"] = sorted(pages)
            h["bbox"] = {str(k): [round(v, 1) for v in bb] for k, bb in pages.items()}
            confs = [m.conf for m in target_meta[b0:b1] if m.conf is not None]
            h["min_ocr_confidence"] = min(confs) if confs else None
            h["uncertain"] = bool(confs) and min(confs) < lc_pdf.LOW_CONFIDENCE
            # Layout of the new text as printed: bold words and paragraph
            # starts, so the builder can insert real paragraphs.
            for nt, m in zip(h["new_tokens"], target_meta[b0:b1]):
                if m.bold:
                    nt["b"] = True
                if m.brk:
                    nt["brk"] = True
            h["paragraphs"] = 1 + sum(1 for nt in h["new_tokens"][1:] if nt.get("brk"))
        if h["touches_autonumber"] and all(not t.editable for t in old):
            h["suggested"] = "formatting"
        if h["involves_masked"]:
            h["suggested"] = "restricted_excluded"
        if extra:
            h.update(extra)
        hunks.append(h)
    _pair_moves(hunks)
    return hunks


def _pair_moves(hunks: List[dict]) -> None:
    dels = [h for h in hunks if h["op"] == "delete" and len(h["old_tokens"]) >= 4]
    ins = [h for h in hunks if h["op"] == "insert" and len(h["new_tokens"]) >= 4]
    for d in dels:
        for i in ins:
            if i.get("moved_pair") is None and [t["t"] for t in i["new_tokens"]] == d["old_tokens"]:
                d["moved_pair"], i["moved_pair"] = i["id"], d["id"]
                d["suggested"] = i["suggested"] = "moved"
                break


def _masked(texts: List[str], kinds: Dict[str, int]) -> List[str]:
    out, found = mask_tokens(texts)
    for k in found:
        kinds[k] = kinds.get(k, 0) + 1
    return out


def _stop_check(texts: List[Tuple[str, str]]) -> List[str]:
    hits = []
    for where, t in texts:
        for m in find_stop_markings(t):
            hits.append(f"{where}: \"{m}\"")
    return hits


# --------------------------------------------------------------------------
# Modes
# --------------------------------------------------------------------------

SPACING_RES = [
    re.compile(r"\b\d{1,2}\s*/\s*\d{1,2}\s*/\s*\d{2,4}\b"),        # 12/2/ 2026
    re.compile(r"[$€£]\s+\d"),                                        # $ 1,000
    re.compile(r"[$€£]\s?\d{1,3}(?:\s?,\s?\d{3})+(?:\s?\.\s?\d{2})?"),  # $1, 000.00
]


def _spacing_anomalies(lines: List[lc_pdf.Line], doc: DocxText) -> List[dict]:
    """Dates and amounts printed with a stray space ("12/2/ 2026"). The
    comparison ignores spacing, so these are listed for review instead. Only
    the date or amount itself is recorded, never the surrounding text."""
    draft = " ".join(p.text for ps in doc.paragraphs.values() for p in ps)
    out = []
    for ln in lines:
        for rx in SPACING_RES:
            for m in rx.finditer(ln.text):
                val = m.group()
                if " " in val and not any(o["text"] == val and o["page"] == ln.page for o in out):
                    out.append({"page": ln.page, "text": val, "same_in_draft": val in draft})
    return out


def _review_fields() -> dict:
    return {"signature_exceptions": [], "fill_ins": [], "comments": [], "review_notes": ""}


def compare_signed(args) -> int:
    pdf, docx = Path(args.pdf), Path(args.docx)
    workdir = Path(args.workdir or (Path(args.out).parent / (Path(args.out).stem + "_work")))
    doc = DocxText(docx, view="accept")
    rev = doc.revisions_and_comments()
    force = [int(x) for x in args.force_ocr.split(",")] if args.force_ocr else []
    pages = lc_pdf.extract_pdf(pdf, workdir, force)

    stops = _stop_check([(f"PDF page {p.number}", ln.text) for p in pages for ln in p.lines] +
                        [(f"draft {part}", para.text) for part, ps in doc.paragraphs.items() for para in ps])
    if stops:
        print("STOP: Restricted marking found; this document must not be processed (IT15).")
        for s in stops:
            print("  " + s)
        return 2

    header_streams = {p: doc.part_stream(p) for p in doc.header_parts()}
    footer_text = any(doc.part_stream(p).tokens for p in doc.footer_parts())
    has_header = any(s.tokens for s in header_streams.values())
    lc_pdf.classify_regions(pages, doc.section_margins(), has_header, footer_text)
    notes = doc.note_streams()
    note_lines = lc_pdf.assign_footnotes(pages, [n for _, n, _ in notes if n])
    bold_known = lc_pdf.mark_bold(pdf, pages)

    vocab = _draft_vocab(doc)
    hyphen = []
    kinds: Dict[str, int] = {}
    hunks: List[dict] = []

    # Body
    body = doc.body()
    body_lines = [ln for p in pages for ln in p.lines if ln.region == "body"]
    lc_pdf.mark_paragraph_breaks(body_lines, {p.number: p.width for p in pages})
    pdf_body = lines_to_tokens(body_lines, vocab, hyphen)
    base_t = _masked(body.texts(), kinds)
    tgt_t = _masked([t.text for t in pdf_body], kinds)
    hunks += build_hunks("body", body, base_t, tgt_t, [t.sp for t in pdf_body], doc, pdf_body, len(hunks))
    target_streams = {"body": tgt_t}

    # Footnotes / endnotes, each against its own block
    for nid, num, st in notes:
        lines = note_lines.get(num, [])
        toks = lines_to_tokens(lines, vocab, hyphen)
        bt = _masked(st.texts(), kinds)
        tt = _masked([t.text for t in toks], kinds)
        target_streams[f"note:{nid}"] = tt
        hunks += build_hunks(f"note:{nid}", st, bt, tt, [t.sp for t in toks], doc, toks, len(hunks),
                             {"note_number": num, "note_found_in_pdf": bool(lines)})

    # Headers: each page's header text against the closest draft header part
    header_hunks: Dict[tuple, dict] = {}
    page_headers = {}
    for p in pages:
        lines = [ln for ln in p.lines if ln.region == "header"]
        if not lines:
            continue
        toks = lines_to_tokens(lines, vocab, hyphen)
        tt = _masked([t.text for t in toks], kinds)
        best, best_ratio = None, -1.0
        for part, st in header_streams.items():
            r = SequenceMatcher(None, st.texts(), tt, autojunk=False).ratio()
            if r > best_ratio:
                best, best_ratio = part, r
        if best is None:
            continue
        page_headers[p.number] = {"part": best, "tokens": tt}
        st = header_streams[best]
        bt = _masked(st.texts(), kinds)
        for h in build_hunks(f"header:{best}", st, bt, tt, [t.sp for t in toks], doc, toks, 0):
            key = (best, tuple(h["old_tokens"]), tuple(t["t"] for t in h["new_tokens"]))
            if key in header_hunks:
                header_hunks[key]["pages"] = sorted(set(header_hunks[key]["pages"]) | set(h["pages"]))
            else:
                h["id"] = f"H{len(header_hunks) + 1}"
                header_hunks[key] = h
    hunks += list(header_hunks.values())
    for h in hunks:
        h.pop("_b0", None)
    target_streams["page_headers"] = {str(k): v for k, v in page_headers.items()}

    ignored = [{"page": ln.page, "region": ln.region, "reason": ln.reason, "text": ln.text[:120]}
               for p in pages for ln in p.lines if ln.region in ("noise", "footer")]
    unmatched_notes = [num for _, num, _ in notes if num and num not in note_lines]

    if args.images:
        _crop_images(pdf, hunks, workdir)

    result = {
        "schema": "legal-compare-diff/1",
        "mode": "signed",
        "created": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "normalize_version": NORMALIZE_VERSION,
        "base": {"role": "draft", "path": str(docx), "name": docx.name, "sha256": sha256_file(docx)},
        "target": {"role": "signed_pdf", "path": str(pdf), "name": pdf.name, "sha256": sha256_file(pdf)},
        "pages": [{"page": p.number, "method": p.method,
                   "columns_reordered": getattr(p, "columns_reordered", False)} for p in pages],
        "ocr_pages": [p.number for p in pages if p.method == "ocr"],
        "draft_existing_revisions": rev,
        "masked": kinds,
        "hyphenation": hyphen,
        "bold_detected": bold_known,
        "spacing_anomalies": _spacing_anomalies(body_lines, doc),
        "ignored": ignored,
        "notes_not_found_in_pdf": unmatched_notes,
        "hunks": hunks,
        **_review_fields(),
        "target_streams": target_streams,
    }
    dump_json(result, args.out)
    _summary(result)
    return 0


def _attach_new_paragraphs(hunks: List[dict], ost: Stream, other: DocxText) -> None:
    """Template mode: when an insertion is exactly one or more whole draft
    paragraphs, record each paragraph's properties (style, numbering) and
    text, so the builder inserts real paragraphs with automatic numbering
    instead of typing "2.2 ..." onto the end of the previous paragraph."""
    import xml.etree.ElementTree as ET
    from lc_common import w as wtag
    idx_of = {}
    for i, t in enumerate(ost.tokens):
        idx_of.setdefault((t.part, t.para), []).append(i)
    for h in hunks:
        if h["op"] != "insert" or not h["new_tokens"]:
            continue
        b0 = h.pop("_b0", None)
        if b0 is None:
            continue
        b1 = b0 + len(h["new_tokens"])
        keys = []
        for t in ost.tokens[b0:b1]:
            if (t.part, t.para) not in keys:
                keys.append((t.part, t.para))
        whole = all(idx_of[k][0] >= b0 and idx_of[k][-1] < b1 for k in keys)
        if not whole or len({k[0] for k in keys}) != 1:
            continue
        paras = []
        for part, pi in keys:
            para = other.paragraphs[part][pi]
            ppr = para.element.find(wtag("pPr"))
            first_run = para.element.find(f".//{wtag('r')}/{wtag('rPr')}")
            paras.append({
                "ppr": ET.tostring(ppr, encoding="unicode") if ppr is not None else None,
                "rpr": ET.tostring(first_run, encoding="unicode") if first_run is not None else None,
                "text": para.text[len(para.label) + 1:] if para.label else para.text,
            })
        h["new_paragraph"] = True
        h["new_paragraphs"] = paras
    for h in hunks:
        h.pop("_b0", None)


def compare_template(args) -> int:
    tpl, docx = Path(args.template), Path(args.docx)
    base = DocxText(tpl, view="accept")
    other = DocxText(docx, view="accept")
    stops = _stop_check([(f"{n} {part}", para.text) for n, d in (("template", base), ("draft", other))
                         for part, ps in d.paragraphs.items() for para in ps])
    if stops:
        print("STOP: Restricted marking found; this document must not be processed (IT15).")
        for s in stops:
            print("  " + s)
        return 2
    kinds: Dict[str, int] = {}
    hunks: List[dict] = []
    target_streams = {}

    def add(name, bst: Stream, ost: Stream):
        bt = _masked(bst.texts(), kinds)
        ot = _masked(ost.texts(), kinds)
        target_streams[name] = ot
        new = build_hunks(name, bst, bt, ot, [t.space_before for t in ost.tokens], base, None, len(hunks),
                          opcodes=_paragraph_opcodes(bst, bt, ost, ot))
        _attach_new_paragraphs(new, ost, other)
        hunks.extend(new)

    add("body", base.body(), other.body())
    add("notes", base.notes(), other.notes())
    unpaired = []
    for kind, bparts, oparts in (("header", base.header_parts(), other.header_parts()),
                                 ("footer", base.footer_parts(), other.footer_parts())):
        bparts = [p for p in bparts if base.part_stream(p).tokens]
        oparts = [p for p in oparts if other.part_stream(p).tokens]
        for i in range(max(len(bparts), len(oparts))):
            if i < len(bparts) and i < len(oparts):
                add(f"{kind}:{bparts[i]}", base.part_stream(bparts[i]), other.part_stream(oparts[i]))
            else:
                unpaired.append({"kind": kind, "template_part": bparts[i] if i < len(bparts) else None,
                                 "draft_part": oparts[i] if i < len(oparts) else None})
    result = {
        "schema": "legal-compare-diff/1",
        "mode": "template",
        "created": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "normalize_version": NORMALIZE_VERSION,
        "base": {"role": "template", "path": str(tpl), "name": tpl.name, "sha256": sha256_file(tpl)},
        "target": {"role": "draft", "path": str(docx), "name": docx.name, "sha256": sha256_file(docx)},
        "template_existing_revisions": base.revisions_and_comments(),
        "draft_existing_revisions": other.revisions_and_comments(),
        "masked": kinds,
        "unpaired_header_footer_parts": unpaired,
        "hunks": hunks,
        **_review_fields(),
        "target_streams": target_streams,
    }
    dump_json(result, args.out)
    _summary(result)
    return 0


def _crop_images(pdf: Path, hunks: List[dict], workdir: Path) -> None:
    try:
        from PIL import Image
    except ImportError:
        Image = None
    dpi = 150
    rendered: Dict[int, Path] = {}
    for h in hunks:
        h["images"] = []
        for page, bb in (h.get("bbox") or {}).items():
            page = int(page)
            if page not in rendered:
                rendered[page] = lc_pdf.render_page(pdf, page, dpi, workdir / f"page-{page}")
            if Image is None:
                h["images"].append(str(rendered[page]))
                continue
            scale = dpi / 72.0
            with Image.open(rendered[page]) as im:
                box = (0, max(0, int((bb[1] - 36) * scale)), im.width,
                       min(im.height, int((bb[3] + 36) * scale)))
                out = workdir / f"hunk-{h['id'].replace(':', '_')}-p{page}.png"
                im.crop(box).save(out)
                h["images"].append(str(out))


def _summary(result: dict) -> None:
    hunks = result["hunks"]
    by = {}
    for h in hunks:
        by[h["stream"].split(":")[0]] = by.get(h["stream"].split(":")[0], 0) + 1
    print(f"mode={result['mode']}  hunks={len(hunks)}  " + "  ".join(f"{k}={v}" for k, v in sorted(by.items())))
    if result.get("ocr_pages"):
        print(f"OCR used on pages: {result['ocr_pages']}")
    for key in ("draft_existing_revisions", "template_existing_revisions"):
        r = result.get(key) or {}
        if any(r.values()):
            print(f"WARNING {key}: {r} -- tell the user before building a redline")
    if result.get("masked"):
        print(f"Restricted values masked (not compared): {result['masked']}")
    if result.get("notes_not_found_in_pdf"):
        print(f"Footnotes not located in the PDF: {result['notes_not_found_in_pdf']}")
    for h in hunks:
        flag = " [UNCERTAIN]" if h.get("uncertain") else ""
        sug = f" (suggested: {h['suggested']})" if h.get("suggested") else ""
        pages = f" p{','.join(map(str, h.get('pages', [])))}" if h.get("pages") else ""
        print(f"  {h['id']:>5} {h['op']:<7}{pages} {h['location'][:50]}: "
              f"[{h['old_text'][:60]}] -> [{h['new_text'][:60]}]{sug}{flag}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="mode", required=True)
    s = sub.add_parser("signed")
    s.add_argument("--pdf", required=True)
    s.add_argument("--docx", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--workdir")
    s.add_argument("--images", action="store_true", help="crop a page image for every hunk")
    s.add_argument("--force-ocr", help="comma-separated page numbers to OCR even if they have text")
    t = sub.add_parser("template")
    t.add_argument("--template", required=True)
    t.add_argument("--docx", required=True)
    t.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    return compare_signed(args) if args.mode == "signed" else compare_template(args)


if __name__ == "__main__":
    sys.exit(main())
