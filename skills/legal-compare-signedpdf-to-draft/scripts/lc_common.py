"""Shared library for the legal-compare-signedpdf-to-draft scripts.

One copy of every rule that must behave identically everywhere it runs:
text normalization and tokenizing, reading a .docx into token streams (with
the XML position of every token, so the redline builder can edit exactly
what the comparison found), Word auto-numbering, accept/reject views of a
tracked-change document, Restricted-data masking, and safe XML/zip I/O.

Standard library only. defusedxml is used when installed; otherwise any XML
part carrying a DOCTYPE is refused, which closes the entity-expansion attacks
defusedxml exists to stop (a .docx never legitimately contains a DOCTYPE).
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple
import xml.etree.ElementTree as ET

try:  # pragma: no cover - depends on the runtime
    import defusedxml.ElementTree as _SAFE_ET
except ImportError:  # pragma: no cover
    _SAFE_ET = None

# Bump whenever normalize_text / tokenize / masking change behavior: every
# diff.json records the version that produced it, so a result can always be
# traced to the exact rules behind it.
NORMALIZE_VERSION = "2.0.0"

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
XML_NS = "http://www.w3.org/XML/1998/namespace"


def w(tag: str) -> str:
    return f"{{{W_NS}}}{tag}"


AUTHOR_DEFAULT = "Client Counsel"

# Classifications the reviewer (Claude) assigns to every hunk. Only "change"
# is written into a redline; everything else must be explained, and the
# proof step accepts it as a legitimate residual difference.
CLASSIFICATIONS = {
    "change": "Real typed change: becomes a tracked change.",
    "handwriting": "Handwritten fill-in or hand strike-through: a Word comment, listed as a fill-in.",
    "signature": "Signature or signature-area text: not a text change (exceptions go in signature_exceptions).",
    "formatting": "Formatting only (numbering style, footer fields, layout).",
    "extraction_error": "PDF text-layer or OCR error confirmed against the page image.",
    "moved": "Layout reordering confirmed identical on both sides.",
    "restricted_excluded": "Involves masked Restricted data: left out of the comparison per IT15.",
}
NON_CHANGE = set(CLASSIFICATIONS) - {"change"}


# --------------------------------------------------------------------------
# Normalization and tokenizing
# --------------------------------------------------------------------------

# Characters deleted outright before comparing (invisible or soft).
_DELETE_CHARS = dict.fromkeys(map(ord, "­​‌‍⁠﻿"), None)
# Typography folded to one form: quote style and dash style are not changes.
_FOLD = {
    **dict.fromkeys(map(ord, "‘’‚‛′ʼ`´"), "'"),
    **dict.fromkeys(map(ord, "“”„‟″«»"), '"'),
    **dict.fromkeys(map(ord, "‐‑‒–—―−﹘﹣－"), "-"),
    **dict.fromkeys(map(ord, "       　\t\r\n\v\f"), " "),
    ord("…"): "...",
    ord("•"): " ",  # bullet glyphs carry no text
}
_WS_RE = re.compile(r"\s+")
# A token is a run of letters/digits (Unicode-aware, no underscore) or any
# single other non-space character. Punctuation is always its own token.
TOKEN_RE = re.compile(r"[^\W_]+|[^\w\s]|_", re.UNICODE)


def normalize_text(text: str) -> str:
    """Fold typography that is not a change; keep every content character."""
    text = text.translate(_DELETE_CHARS)
    text = unicodedata.normalize("NFKC", text)  # ligatures, full-width forms
    text = text.translate(_FOLD)
    return _WS_RE.sub(" ", text)


def tokenize(text: str) -> List[str]:
    return TOKEN_RE.findall(normalize_text(text))


def tokens_with_spans(text: str) -> List[Tuple[str, int, int]]:
    """Tokens of *raw* text with (start, end) offsets into that raw text.

    Normalization is applied per character so offsets stay valid: a deleted
    character (soft hyphen) is skipped, a folded one maps 1:1, and an NFKC
    expansion (a ligature) maps all its output characters to the one source
    character.
    """
    norm_chars: List[str] = []
    src_index: List[int] = []
    for i, ch in enumerate(text):
        if ord(ch) in _DELETE_CHARS:
            continue
        out = unicodedata.normalize("NFKC", ch).translate(_FOLD)
        for oc in out:
            norm_chars.append(oc)
            src_index.append(i)
    norm = "".join(norm_chars)
    spans = []
    for m in TOKEN_RE.finditer(norm):
        s, e = m.start(), m.end()
        spans.append((m.group(), src_index[s], src_index[e - 1] + 1))
    return spans


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def tokens_fingerprint(tokens: Iterable[str]) -> str:
    return hashlib.sha256("\x1f".join(tokens).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# Restricted data (IT15): markings that stop the run, values that are masked
# --------------------------------------------------------------------------

# A document *marked* Privileged or Board Only is never processed. Matching
# is on marking-style text (capitalized legends), not the ordinary word
# "privileged" inside a sentence, which appears in normal contract language.
STOP_MARKING_RES = [
    re.compile(r"\bPRIVILEGED\b"),
    re.compile(r"\bPrivileged\s*(?:&|and)\s*Confidential\b"),
    re.compile(r"\bAttorney[- ]Client\s+Privileged\b"),       # the legend, not "the attorney-client privilege"
    re.compile(r"\bATTORNEY[- ]CLIENT\s+PRIVILEGE"),
    re.compile(r"\bBoard\s+Only\b"),
    re.compile(r"\bBOARD\s+ONLY\b"),
    re.compile(r"\bBoard\s+Confidential\b"),
    re.compile(r"\bBOARD\s+CONFIDENTIAL\b"),
]


def find_stop_markings(text: str) -> List[str]:
    hits = []
    for rx in STOP_MARKING_RES:
        for m in rx.finditer(text):
            hits.append(m.group())
    return hits


MASK_TOKEN = "MASKED"

# Patterns run over the space-joined *token* string, so an SSN written
# ddd-dd-dddd appears as "ddd - dd - dddd". Each pattern's group "v" is masked.
_MASK_PATTERNS = [
    ("ssn", re.compile(r"(?<![\w-])(?P<v>\d{3} - \d{2} - \d{4})(?![\w-])")),
    ("ein", re.compile(r"(?<![\w-])(?P<v>\d{2} - \d{7})(?![\w-])")),
    ("account", re.compile(
        r"(?i)\b(?:account|acct|routing|iban|aba)(?: (?:number|no|num))?(?: \.)?(?: [:#])? (?P<v>\d{6,}(?: - \d+)*)")),
    ("long_number", re.compile(r"(?<![\w.,-] )(?<![\w])(?P<v>\d{9,})(?![\w])")),
]
_CARD_RE = re.compile(r"(?<![\w])(?P<v>\d{4}(?: -)? \d{4}(?: -)? \d{4}(?: -)? \d{1,7})(?![\w])")


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def mask_tokens(tokens: List[str]) -> Tuple[List[str], List[str]]:
    """Return (masked tokens, kinds masked). Length is preserved: every token
    inside a masked value becomes MASK_TOKEN, so positions stay aligned."""
    joined = " ".join(tokens)
    starts = []
    pos = 0
    for t in tokens:
        starts.append(pos)
        pos += len(t) + 1
    masked = list(tokens)
    kinds: List[str] = []

    def apply(s: int, e: int, kind: str):
        hit = False
        for i, st in enumerate(starts):
            if st >= s and st < e:
                masked[i] = MASK_TOKEN
                hit = True
        if hit:
            kinds.append(kind)

    for kind, rx in _MASK_PATTERNS:
        for m in rx.finditer(joined):
            apply(m.start("v"), m.end("v"), kind)
    for m in _CARD_RE.finditer(joined):
        digits = re.sub(r"\D", "", m.group("v"))
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            apply(m.start("v"), m.end("v"), "card")
    return masked, kinds


# --------------------------------------------------------------------------
# Safe XML and zip I/O
# --------------------------------------------------------------------------

def parse_xml(data: bytes) -> ET.Element:
    if _SAFE_ET is not None:
        return _SAFE_ET.fromstring(data)
    if b"<!DOCTYPE" in data[:4096].upper() or b"<!ENTITY" in data.upper():
        raise ValueError("refusing XML with a DOCTYPE/ENTITY declaration")
    return ET.fromstring(data)


_ROOT_TAG_RE = re.compile(rb"<(?!\?)(?!!)[^>]*>", re.S)


_XMLNS_RE = re.compile(rb'\sxmlns(?::([A-Za-z0-9_.-]+))?="([^"]*)"')


def _register_namespaces(data: bytes) -> None:
    # The whole part, not just the root: Word declares some prefixes (drawing,
    # picture) locally, and mc:Choice Requires="..." names them by prefix.
    for prefix, uri in _XMLNS_RE.findall(data):
        if not prefix:
            continue
        try:
            ET.register_namespace(prefix.decode(), uri.decode())
        except ValueError:
            pass


def serialize_xml(root: ET.Element, original: bytes) -> bytes:
    """Serialize, keeping the original root start tag's declarations.

    ElementTree declares only namespaces it uses, all on the root, but Word
    parts list prefixes in mc:Ignorable that must stay declared or Word
    reports the file as corrupt. The result's root tag is the original one
    plus any declaration ElementTree hoisted from deeper in the part.
    """
    orig_tag = _ROOT_TAG_RE.search(original).group(0)
    default = None
    for prefix, uri in _XMLNS_RE.findall(orig_tag):
        if not prefix:
            default = uri.decode()
    body = ET.tostring(root, encoding="utf-8", xml_declaration=False)
    if default:
        # Default-namespace parts (.rels, [Content_Types].xml) are flat lists
        # with unprefixed attributes, which ElementTree's default_namespace
        # option rejects. Serialize with its generated prefix, then drop it.
        m = re.search(rb'xmlns:(ns\d+)="' + re.escape(default.encode()) + rb'"', body)
        if m:
            pfx = m.group(1)
            body = body.replace(b"<" + pfx + b":", b"<").replace(b"</" + pfx + b":", b"</")
            body = body.replace(b" xmlns:" + pfx + b'="' + default.encode() + b'"', b"")
    new_tag = _ROOT_TAG_RE.search(body).group(0)
    have = {(p or b"") for p, _ in _XMLNS_RE.findall(orig_tag)}
    extra = b"".join(m.group(0) for m in _XMLNS_RE.finditer(new_tag) if (m.group(1) or b"") not in have)
    closing = b"/>" if new_tag.endswith(b"/>") else b">"
    core = orig_tag[:-2] if orig_tag.endswith(b"/>") else orig_tag[:-1]
    body = body.replace(new_tag, core.rstrip() + extra + closing, 1)
    return b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n' + body


class DocxPackage:
    """A .docx read fully into memory: no extraction to disk, no zip-slip."""

    def __init__(self, path):
        self.path = Path(path)
        with zipfile.ZipFile(self.path) as zf:
            self.order = [i.filename for i in zf.infolist()]
            self.data: Dict[str, bytes] = {n: zf.read(n) for n in self.order}
        self._roots: Dict[str, ET.Element] = {}

    def has(self, name: str) -> bool:
        return name in self.data

    def root(self, name: str) -> ET.Element:
        if name not in self._roots:
            _register_namespaces(self.data[name])
            self._roots[name] = parse_xml(self.data[name])
        return self._roots[name]

    def set_root(self, name: str, root: ET.Element, template: Optional[bytes] = None) -> None:
        self._roots[name] = root
        if name not in self.data:
            self.data[name] = template or b""
            self.order.append(name)

    def save(self, out_path) -> None:
        out = {}
        for name in self.order:
            if name in self._roots:
                orig = self.data[name] or ET.tostring(self._roots[name])
                out[name] = serialize_xml(self._roots[name], orig)
            else:
                out[name] = self.data[name]
        tmp = Path(str(out_path) + ".tmp")
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            for name in self.order:
                zf.writestr(name, out[name])
        tmp.replace(out_path)

    def part_names(self, prefix: str) -> List[str]:
        return sorted(n for n in self.data if n.startswith(prefix) and n.endswith(".xml") and "/_rels/" not in n)


# --------------------------------------------------------------------------
# Word numbering
# --------------------------------------------------------------------------

def _to_roman(n: int) -> str:
    vals = [(1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"),
            (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")]
    out = ""
    for v, s in vals:
        while n >= v:
            out += s
            n -= v
    return out or "0"


def _to_letter(n: int) -> str:
    if n <= 0:
        return ""
    return chr(ord("a") + (n - 1) % 26) * ((n - 1) // 26 + 1)


def format_number(n: int, fmt: str) -> str:
    if fmt in ("lowerLetter",):
        return _to_letter(n)
    if fmt in ("upperLetter",):
        return _to_letter(n).upper()
    if fmt == "lowerRoman":
        return _to_roman(n)
    if fmt == "upperRoman":
        return _to_roman(n).upper()
    if fmt == "decimalZero":
        return f"{n:02d}"
    if fmt in ("bullet", "none"):
        return ""
    return str(n)  # decimal and anything unrecognized


class Numbering:
    """Computes Word auto-numbering labels ("3.1", "(a)") paragraph by paragraph.

    Covers what agreements use: multi-level decimal/letter/roman lists,
    lvlText templates, start values and startOverride, isLgl, and numPr
    inherited from paragraph styles. Counters are kept per numId.
    """

    def __init__(self, pkg: DocxPackage):
        self.abstract: Dict[str, Dict[int, dict]] = {}
        self.num_to_abs: Dict[str, str] = {}
        self.overrides: Dict[str, Dict[int, int]] = {}
        self.style_numpr: Dict[str, Tuple[Optional[str], Optional[int]]] = {}
        self.counters: Dict[str, Dict[int, int]] = {}
        if pkg.has("word/numbering.xml"):
            self._load(pkg.root("word/numbering.xml"))
        if pkg.has("word/styles.xml"):
            self._load_styles(pkg.root("word/styles.xml"))

    def _load(self, root):
        for an in root.findall(w("abstractNum")):
            aid = an.get(w("abstractNumId"))
            levels = {}
            for lvl in an.findall(w("lvl")):
                il = int(lvl.get(w("ilvl"), "0"))
                def val(tag, default=None):
                    el = lvl.find(w(tag))
                    return el.get(w("val")) if el is not None else default
                levels[il] = {
                    "start": int(val("start", "1") or 1),
                    "fmt": val("numFmt", "decimal"),
                    "text": val("lvlText", ""),
                    "isLgl": lvl.find(w("isLgl")) is not None,
                }
            self.abstract[aid] = levels
        for num in root.findall(w("num")):
            nid = num.get(w("numId"))
            ref = num.find(w("abstractNumId"))
            if ref is not None:
                self.num_to_abs[nid] = ref.get(w("val"))
            for ov in num.findall(w("lvlOverride")):
                so = ov.find(w("startOverride"))
                if so is not None:
                    self.overrides.setdefault(nid, {})[int(ov.get(w("ilvl"), "0"))] = int(so.get(w("val")))

    def _load_styles(self, root):
        raw = {}
        for st in root.findall(w("style")):
            sid = st.get(w("styleId"))
            based = st.find(w("basedOn"))
            numpr = st.find(f"{w('pPr')}/{w('numPr')}")
            nid = ilvl = None
            if numpr is not None:
                n = numpr.find(w("numId"))
                i = numpr.find(w("ilvl"))
                nid = n.get(w("val")) if n is not None else None
                ilvl = int(i.get(w("val"))) if i is not None else None
            raw[sid] = (based.get(w("val")) if based is not None else None, nid, ilvl)
        for sid in raw:
            seen, cur, nid, ilvl = set(), sid, None, None
            while cur and cur in raw and cur not in seen:
                seen.add(cur)
                b, n, i = raw[cur]
                nid = nid if nid is not None else n
                ilvl = ilvl if ilvl is not None else i
                cur = b
            if nid is not None:
                self.style_numpr[sid] = (nid, ilvl)

    def label_for(self, p: ET.Element) -> str:
        ppr = p.find(w("pPr"))
        nid = ilvl = None
        if ppr is not None:
            numpr = ppr.find(w("numPr"))
            if numpr is not None:
                n = numpr.find(w("numId"))
                i = numpr.find(w("ilvl"))
                nid = n.get(w("val")) if n is not None else None
                ilvl = int(i.get(w("val"))) if i is not None else None
            if nid is None:
                ps = ppr.find(w("pStyle"))
                if ps is not None and ps.get(w("val")) in self.style_numpr:
                    nid, sil = self.style_numpr[ps.get(w("val"))]
                    ilvl = ilvl if ilvl is not None else sil
        if nid is None or nid == "0" or nid not in self.num_to_abs:
            return ""
        ilvl = ilvl or 0
        levels = self.abstract.get(self.num_to_abs[nid], {})
        if ilvl not in levels:
            return ""
        counters = self.counters.setdefault(nid, {})
        ov = self.overrides.get(nid, {})

        def start(level):
            return ov.get(level, levels.get(level, {}).get("start", 1))

        counters[ilvl] = counters.get(ilvl, start(ilvl) - 1) + 1
        for deeper in [k for k in counters if k > ilvl]:
            del counters[deeper]
        lv = levels[ilvl]
        if lv["fmt"] in ("bullet", "none"):
            return ""

        def repl(m):
            k = int(m.group(1)) - 1
            n = counters.get(k, start(k))
            fmt = "decimal" if lv["isLgl"] else levels.get(k, {}).get("fmt", "decimal")
            return format_number(n, fmt)

        return re.sub(r"%(\d)", repl, lv["text"] or "")


# --------------------------------------------------------------------------
# Reading a .docx into paragraphs and token streams
# --------------------------------------------------------------------------

@dataclass
class Char:
    """Provenance of one character of paragraph text."""
    run: Optional[ET.Element]       # the w:r that produced it (None = synthetic)
    child: Optional[ET.Element]     # the run child (w:t, w:tab, ...) that produced it
    offset: int                     # offset inside that child's text
    editable: bool                  # False for numbering labels, footnote marks, tabs


@dataclass
class Paragraph:
    part: str
    index: int                      # index among this part's paragraphs (document order)
    element: ET.Element
    text: str
    chars: List[Char]
    label: str = ""                 # numbering label included at the start of text
    mark_state: str = ""            # "", "ins" or "del"


@dataclass
class Token:
    text: str
    part: str
    para: int
    start: int
    end: int
    editable: bool
    space_before: bool


@dataclass
class Stream:
    name: str
    tokens: List[Token] = field(default_factory=list)

    def texts(self) -> List[str]:
        return [t.text for t in self.tokens]


_SKIP_SUBTREES = {w("pPr"), w("rPr"), w("txbxContent"), f"{{{MC_NS}}}Fallback",
                  w("instrText"), w("delInstrText"), w("commentReference")}


def _mark_state(p: ET.Element) -> str:
    rpr = p.find(f"{w('pPr')}/{w('rPr')}")
    if rpr is None:
        return ""
    if rpr.find(w("del")) is not None:
        return "del"
    if rpr.find(w("ins")) is not None:
        return "ins"
    return ""


class _NoteCounter:
    def __init__(self):
        self.n = 0
        self.by_id: Dict[str, int] = {}

    def number_for(self, note_id: str) -> int:
        if note_id not in self.by_id:
            self.n += 1
            self.by_id[note_id] = self.n
        return self.by_id[note_id]


def _paragraph_chars(p: ET.Element, view: str, notes: Optional[_NoteCounter],
                     note_numbers: Optional[Dict[str, int]] = None,
                     own_note_id: Optional[str] = None) -> Tuple[str, List[Char]]:
    """Text of one paragraph in the given view.

    view: "accept" (insertions kept, deletions dropped), "reject" (the
    reverse) or "raw" (all text present, used by the redline builder so
    offsets match the unedited original).
    """
    text: List[str] = []
    chars: List[Char] = []
    field_depth = [0]  # complex-field nesting; text between begin and separate is code
    in_code = [False]

    def add(s, run, child, editable):
        for i, ch in enumerate(s):
            text.append(ch)
            chars.append(Char(run, child, i, editable))

    def walk(el, ins_ctx, del_ctx):
        for child in list(el):
            tag = child.tag
            if tag in _SKIP_SUBTREES:
                continue
            if tag == f"{{{MC_NS}}}AlternateContent":
                choice = child.find(f"{{{MC_NS}}}Choice")
                if choice is not None:
                    walk(choice, ins_ctx, del_ctx)
                continue
            if tag in (w("ins"), w("moveTo")):
                walk(child, True, del_ctx)
                continue
            if tag in (w("del"), w("moveFrom")):
                walk(child, ins_ctx, True)
                continue
            if tag == w("p"):  # nested paragraph (shouldn't happen outside txbx)
                continue
            if tag == w("r"):
                visible = (view == "raw" or (view == "accept" and not del_ctx)
                           or (view == "reject" and not ins_ctx))
                for rc in list(child):
                    rt = rc.tag
                    if rt == w("fldChar"):
                        ft = rc.get(w("fldCharType"))
                        if ft == "begin":
                            field_depth[0] += 1
                            in_code[0] = True
                        elif ft == "separate":
                            in_code[0] = False
                        elif ft == "end":
                            field_depth[0] = max(0, field_depth[0] - 1)
                            in_code[0] = False
                        continue
                    if not visible or in_code[0]:
                        continue
                    if rt in (w("t"), w("delText")):
                        add(rc.text or "", child, rc, True)
                    elif rt in (w("tab"), w("ptab")):
                        add(" ", child, rc, False)
                    elif rt in (w("br"), w("cr")):
                        add(" ", child, rc, False)
                    elif rt == w("noBreakHyphen"):
                        add("-", child, rc, False)
                    elif rt == w("sym"):
                        try:
                            add(chr(int(rc.get(w("char"), "20"), 16)), child, rc, False)
                        except ValueError:
                            pass
                    elif rt in (w("footnoteReference"), w("endnoteReference")):
                        nid = rc.get(w("id"))
                        num = notes.number_for(("f" if rt == w("footnoteReference") else "e") + nid) if notes else 0
                        add(str(num), child, rc, False)
                    elif rt in (w("footnoteRef"), w("endnoteRef")):
                        num = (note_numbers or {}).get(own_note_id or "", 0)
                        add(f"{num} " if num else "", child, rc, False)
                continue
            walk(child, ins_ctx, del_ctx)  # hyperlink, smartTag, sdt, fldSimple, ...

    walk(p, False, False)
    return "".join(text), chars


def _iter_paragraphs(root: ET.Element) -> Iterable[ET.Element]:
    """Paragraphs in document order, including table cells and text boxes
    (mc:Choice), excluding VML fallbacks so nothing is counted twice."""
    def rec(el, in_fallback):
        for child in el:
            if child.tag == f"{{{MC_NS}}}Fallback":
                continue
            if child.tag == w("p"):
                yield child
            yield from rec(child, in_fallback)
    yield from rec(root, False)


class DocxText:
    """Paragraphs and token streams for one .docx in one view."""

    def __init__(self, source, view: str = "accept"):
        self.pkg = source if isinstance(source, DocxPackage) else DocxPackage(source)
        self.view = view
        self.paragraphs: Dict[str, List[Paragraph]] = {}
        notes = _NoteCounter()
        self._read_part("word/document.xml", notes, number=True)
        self.note_numbers = {k: v for k, v in notes.by_id.items()}
        for name in self.pkg.part_names("word/header"):
            self._read_part(name, None)
        for name in self.pkg.part_names("word/footer"):
            self._read_part(name, None)
        for kind, name in (("f", "word/footnotes.xml"), ("e", "word/endnotes.xml")):
            if self.pkg.has(name):
                self._read_notes(name, kind)

    def _read_part(self, name, notes, number=False):
        root = self.pkg.root(name)
        numbering = Numbering(self.pkg) if number else None
        paras = []
        for i, p in enumerate(_iter_paragraphs(root)):
            text, chars = _paragraph_chars(p, self.view, notes)
            state = _mark_state(p)
            label = ""
            hidden = (self.view == "accept" and state == "del") or (self.view == "reject" and state == "ins")
            if numbering is not None and not hidden:
                label = numbering.label_for(p)
            elif numbering is not None and hidden and text.strip():
                label = ""
            if label:
                text = label + " " + text
                chars = [None] * (len(label) + 1) + chars
            paras.append(Paragraph(name, i, p, text, chars, label, state))
        self.paragraphs[name] = paras

    def _read_notes(self, name, kind):
        root = self.pkg.root(name)
        tag = w("footnote") if kind == "f" else w("endnote")
        paras = []
        idx = 0
        for note in root.findall(tag):
            if note.get(w("type")) in ("separator", "continuationSeparator", "continuationNotice"):
                continue
            nid = kind + note.get(w("id"), "")
            for p in _iter_paragraphs(note):
                text, chars = _paragraph_chars(p, self.view, None, self.note_numbers, nid)
                para = Paragraph(name, idx, p, text, chars, "", _mark_state(p))
                para.note_id = nid  # type: ignore[attr-defined]
                paras.append(para)
                idx += 1
        self.paragraphs[name] = paras

    def para_chars(self, para: Paragraph) -> Tuple[str, List[Optional[Char]]]:
        """Recompute one paragraph's text and character provenance exactly as
        this reader first produced it (same view, same footnote numbers, same
        numbering label), after its XML has been edited. The redline builder
        relies on this: offsets from compare.py stay valid only if both read
        a paragraph identically."""
        if para.part in ("word/footnotes.xml", "word/endnotes.xml"):
            text, chars = _paragraph_chars(para.element, self.view, None, self.note_numbers,
                                           getattr(para, "note_id", None))
        elif para.part == "word/document.xml":
            counter = _NoteCounter()
            counter.by_id = dict(self.note_numbers)
            counter.n = len(counter.by_id)
            text, chars = _paragraph_chars(para.element, self.view, counter)
        else:
            text, chars = _paragraph_chars(para.element, self.view, None)
        if para.label:
            text = para.label + " " + text
            chars = [None] * (len(para.label) + 1) + chars
        return text, chars

    # ---- streams ------------------------------------------------------

    def _stream_from(self, name: str, parts: List[str]) -> Stream:
        st = Stream(name)
        for part in parts:
            paras = self.paragraphs.get(part, [])
            pending_space = True
            for para in paras:
                hidden = (self.view == "accept" and para.mark_state == "del") or \
                         (self.view == "reject" and para.mark_state == "ins")
                first = True
                for tok, s, e in tokens_with_spans(para.text):
                    space_before = (s > 0 and para.text[s - 1].isspace()) or (first and pending_space)
                    editable = all(c is not None and c.editable for c in para.chars[s:e])
                    st.tokens.append(Token(tok, part, para.index, s, e, editable, space_before))
                    first = False
                # A paragraph whose mark is removed in this view joins the next one.
                pending_space = not hidden or bool(para.text.strip() == "")
        return st

    def body(self) -> Stream:
        return self._stream_from("body", ["word/document.xml"])

    def notes(self) -> Stream:
        return self._stream_from("notes", [n for n in ("word/footnotes.xml", "word/endnotes.xml") if n in self.paragraphs])

    def header_parts(self) -> List[str]:
        return [n for n in self.paragraphs if n.startswith("word/header")]

    def footer_parts(self) -> List[str]:
        return [n for n in self.paragraphs if n.startswith("word/footer")]

    def part_stream(self, part: str) -> Stream:
        return self._stream_from(part, [part])

    def note_streams(self) -> List[Tuple[str, int, Stream]]:
        """One stream per footnote/endnote: (note id, display number, stream)."""
        out = []
        for part in ("word/footnotes.xml", "word/endnotes.xml"):
            by_note: Dict[str, List[Paragraph]] = {}
            for para in self.paragraphs.get(part, []):
                by_note.setdefault(para.note_id, []).append(para)  # type: ignore[attr-defined]
            for nid, paras in by_note.items():
                st = Stream(f"note:{nid}")
                for para in paras:
                    for tok, s, e in tokens_with_spans(para.text):
                        sb = s > 0 and para.text[s - 1].isspace()
                        st.tokens.append(Token(tok, part, para.index, s, e,
                                               all(c is not None and c.editable for c in para.chars[s:e]), sb))
                out.append((nid, self.note_numbers.get(nid, 0), st))
        out.sort(key=lambda x: (x[1] == 0, x[1]))
        return out

    def section_margins(self) -> Dict[str, float]:
        """Top/bottom margins of the first section, in points (defaults: 1in)."""
        root = self.pkg.root("word/document.xml")
        sect = root.find(f".//{w('sectPr')}")
        out = {"top": 72.0, "bottom": 72.0, "header": 36.0, "footer": 36.0}
        if sect is not None:
            mar = sect.find(w("pgMar"))
            if mar is not None:
                for k in out:
                    v = mar.get(w(k))
                    if v is not None:
                        try:
                            out[k] = abs(int(v)) / 20.0
                        except ValueError:
                            pass
        return out

    def revisions_and_comments(self) -> Dict[str, int]:
        counts = {"insertions": 0, "deletions": 0, "comments": 0}
        for name in ["word/document.xml"] + self.header_parts() + self.footer_parts():
            root = self.pkg.root(name)
            counts["insertions"] += len(root.findall(f".//{w('ins')}"))
            counts["deletions"] += len(root.findall(f".//{w('del')}"))
        if self.pkg.has("word/comments.xml"):
            counts["comments"] = len(self.pkg.root("word/comments.xml").findall(w("comment")))
        return counts


def location_label(doc: DocxText, part: str, para_index: int) -> str:
    """A human reference for a paragraph: nearest numbering label at or above
    it, plus the opening words of the paragraph itself."""
    paras = doc.paragraphs.get(part, [])
    if part != "word/document.xml":
        kind = "Footnote" if "footnote" in part else "Endnote" if "endnote" in part else \
               "Header" if "header" in part else "Footer"
        return kind
    label, own = "", False
    for p in reversed(paras[: para_index + 1]):
        if p.label:
            label, own = p.label, p.index == para_index
            break
    snippet = paras[para_index].text[len(paras[para_index].label):].strip() if para_index < len(paras) else ""
    snippet = (snippet[:50] + "...") if len(snippet) > 50 else snippet
    where = ""
    if label:
        # A paragraph without its own number is only *after* the last one.
        where = ("Section " if own else "after Section ") + label.rstrip(".") + " — "
    return f"{where}\"{snippet}\""


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def dump_json(obj, path):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=1, ensure_ascii=False)
        fh.write("\n")


def which(cmd: str) -> Optional[str]:
    return shutil.which(cmd)


def find_soffice() -> Optional[str]:
    for c in ("soffice", "libreoffice"):
        if which(c):
            return which(c)
    mac = Path("/Applications/LibreOffice.app/Contents/MacOS/soffice")
    return str(mac) if mac.exists() else None


def run(cmd: List[str], timeout: int = 600) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
