#!/usr/bin/env python3
"""Build a tracked-change redline from a classified diff.json.

    python3 scripts/build_redline.py --diff diff.json --out-dir OUT [--author "Client Counsel"] [--date 2026-01-01T00:00:00Z]

Applies every hunk classified "change" as real Word Track Changes
(w:ins / w:del, one author, one timestamp) on a copy of the diff's base
document: the Word draft in signed mode, the template in template mode.
Adds the reviewer's comments, and leaves the file in All Markup view.

Refuses (exit 1, nothing written) when: any hunk is unclassified; the base
file changed since compare.py ran; the base already contains tracked
changes; a "change" would edit an auto-number or masked Restricted value.
Run proof.py on the output before delivering it.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lc_common import (AUTHOR_DEFAULT, CLASSIFICATIONS, CT_NS, MASK_TOKEN, REL_NS, W_NS,
                       XML_NS, DocxPackage, DocxText, load_json, parse_xml,
                       normalize_text, sha256_file, tokens_with_spans, w)

COMMENTS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments"
COMMENTS_CT = "application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"
RPR_ORDER = ["rStyle", "rFonts", "b", "bCs", "i", "iCs"]


class BuildError(Exception):
    pass


def output_name(diff: dict) -> str:
    if diff["mode"] == "signed":
        return f"{Path(diff['base']['name']).stem}_redline to signed.docx"
    return f"{Path(diff['target']['name']).stem}_redline to template.docx"


class Redliner:
    def __init__(self, pkg: DocxPackage, author: str, date: str):
        self.pkg = pkg
        self.author = author
        self.date = date
        self.next_id = self._max_id() + 1
        self.doc = DocxText(pkg, view="raw")
        self.mark_deleted: set = set()

    # ---- ids / elements ------------------------------------------------

    def _max_id(self) -> int:
        best = 0
        for name in list(self.pkg.data):
            if name.startswith("word/") and name.endswith(".xml"):
                for m in re.finditer(rb'w:id="(\d+)"', self.pkg.data[name]):
                    best = max(best, int(m.group(1)))
        return best

    def _rev(self, tag: str) -> ET.Element:
        el = ET.Element(w(tag))
        el.set(w("id"), str(self.next_id))
        el.set(w("author"), self.author)
        el.set(w("date"), self.date)
        self.next_id += 1
        return el

    def para(self, part: str, index: int) -> ET.Element:
        return self.doc.paragraphs[part][index].element

    @staticmethod
    def _parents(root: ET.Element) -> Dict[ET.Element, ET.Element]:
        return {c: p for p in root.iter() for c in p}

    # ---- run surgery -----------------------------------------------------

    def _chars(self, para):
        # Same reader, same footnote numbers and label as compare.py used.
        return self.doc.para_chars(para)

    def _split_at(self, para, pos: int) -> None:
        p = para.element
        _, chars = self._chars(para)
        if pos <= 0 or pos >= len(chars):
            return
        c, prev = chars[pos], chars[pos - 1]
        if c is None or prev is None or c.run is None or prev.run is not c.run:
            return
        run, child, offset = c.run, c.child, c.offset
        parents = self._parents(p)
        parent = parents[run]
        kids = [k for k in run if k.tag != w("rPr")]
        idx = kids.index(child)
        new_run = ET.Element(run.tag, dict(run.attrib))
        rpr = run.find(w("rPr"))
        if rpr is not None:
            new_run.append(copy.deepcopy(rpr))
        if offset > 0:
            t2 = ET.Element(child.tag)
            t2.text = (child.text or "")[offset:]
            t2.set(f"{{{XML_NS}}}space", "preserve")
            child.text = (child.text or "")[:offset]
            child.set(f"{{{XML_NS}}}space", "preserve")
            moving = [t2] + kids[idx + 1:]
        else:
            moving = kids[idx:]
        for k in moving:
            if k in list(run):
                run.remove(k)
            new_run.append(k)
        parent.insert(list(parent).index(run) + 1, new_run)

    def delete_range(self, para, s: int, e: int) -> None:
        p = para.element
        self._split_at(para, e)
        self._split_at(para, s)
        _, chars = self._chars(para)
        runs = []
        for c in chars[s:e]:
            if c is None:
                raise BuildError("deletion would remove an automatic number")
            if c.run is not None and c.run not in runs:
                runs.append(c.run)
        parents = self._parents(p)
        for run in runs:
            parent = parents[run]
            if parent.tag == w("del"):
                continue
            for k in run:
                if k.tag == w("t"):
                    k.tag = w("delText")
                    k.set(f"{{{XML_NS}}}space", "preserve")
                elif k.tag == w("instrText"):
                    k.tag = w("delInstrText")
            d = self._rev("del")
            idx = list(parent).index(run)
            parent.remove(run)
            d.append(run)
            parent.insert(idx, d)

    def _new_run(self, text: str, template_run: Optional[ET.Element], bold: Optional[bool]) -> ET.Element:
        """bold: True adds bold, False removes it (layout read from the PDF),
        None keeps whatever the template run has."""
        r = ET.Element(w("r"))
        rpr = None
        if template_run is not None and template_run.find(w("rPr")) is not None:
            rpr = copy.deepcopy(template_run.find(w("rPr")))
            for bad in ("ins", "del", "rPrChange", "vanish", "webHidden"):
                for el in rpr.findall(w(bad)):
                    rpr.remove(el)
        if bold is False and rpr is not None:
            for tag in ("b", "bCs"):
                for el in rpr.findall(w(tag)):
                    rpr.remove(el)
        if bold:
            if rpr is None:
                rpr = ET.Element(w("rPr"))
            if rpr.find(w("b")) is None:
                pos = sum(1 for k in rpr if k.tag in (w("rStyle"), w("rFonts")))
                rpr.insert(pos, ET.Element(w("b")))
        if rpr is not None and len(rpr):
            r.append(rpr)
        t = ET.SubElement(r, w("t"))
        t.text = text
        t.set(f"{{{XML_NS}}}space", "preserve")
        return r

    def insert_text(self, para, pos: int, text: str, bold: Optional[bool], runs=None) -> None:
        p = para.element
        self._split_at(para, pos)
        _, chars = self._chars(para)
        parents = self._parents(p)
        ins = self._rev("ins")
        anchor, after = None, True
        if pos > 0 and pos - 1 < len(chars) and chars[pos - 1] is not None and chars[pos - 1].run is not None:
            anchor = chars[pos - 1].run
        elif pos < len(chars) and chars[pos] is not None and chars[pos].run is not None:
            anchor, after = chars[pos].run, False
        for rt, rb in (runs or [(text, bold)]):
            ins.append(self._new_run(rt, anchor, rb))
        if anchor is None:
            ppr = p.find(w("pPr"))
            p.insert(1 if ppr is not None else 0, ins)
            return
        container = anchor
        while parents.get(container) is not None and parents[container].tag in (w("del"), w("ins")):
            container = parents[container]
        parent = parents[container]
        idx = list(parent).index(container)
        parent.insert(idx + 1 if after else idx, ins)

    def delete_mark(self, p: ET.Element) -> None:
        ppr = p.find(w("pPr"))
        if ppr is None:
            ppr = ET.Element(w("pPr"))
            p.insert(0, ppr)
        rpr = ppr.find(w("rPr"))
        if rpr is None:
            rpr = ET.Element(w("rPr"))
            tail_tags = (w("sectPr"), w("pPrChange"))
            idx = next((i for i, k in enumerate(ppr) if k.tag in tail_tags), len(ppr))
            ppr.insert(idx, rpr)
        rpr.insert(0, self._rev("del"))

    def insert_paragraph_after(self, p: ET.Element, part_root: ET.Element, text: str,
                               template_run: Optional[ET.Element], bold: Optional[bool],
                               ppr_xml: Optional[str] = None, runs=None,
                               style_from: Optional[ET.Element] = None) -> ET.Element:
        """A new paragraph after p, its mark and text both tracked as inserted.

        ppr_xml (template mode) is the draft paragraph's own properties, so
        style and automatic numbering come across. Without it the paragraph
        takes the anchor's style but is explicitly unnumbered, so it never
        renumbers the anchor's list.
        """
        parents = self._parents(part_root)
        parent = parents[p]
        new_p = ET.Element(w("p"))
        if ppr_xml:
            ppr = parse_xml(ppr_xml.encode("utf-8"))
            for el in list(ppr):
                if el.tag in (w("sectPr"), w("pPrChange")):
                    ppr.remove(el)
            new_p.append(ppr)
        else:
            ppr = ET.SubElement(new_p, w("pPr"))
            old_ppr = (style_from if style_from is not None else p).find(w("pPr"))
            if old_ppr is not None and old_ppr.find(w("pStyle")) is not None:
                ppr.append(copy.deepcopy(old_ppr.find(w("pStyle"))))
            numpr = ET.SubElement(ppr, w("numPr"))
            ET.SubElement(numpr, w("ilvl")).set(w("val"), "0")
            ET.SubElement(numpr, w("numId")).set(w("val"), "0")
        rpr = ppr.find(w("rPr"))
        if rpr is None:
            rpr = ET.SubElement(ppr, w("rPr"))
        for el in rpr.findall(w("ins")) + rpr.findall(w("del")):
            rpr.remove(el)
        rpr.insert(0, self._rev("ins"))
        if text or runs:
            ins = self._rev("ins")
            for rt, rb in (runs or [(text, bold)]):
                ins.append(self._new_run(rt, template_run, rb))
            new_p.append(ins)
        parent.insert(list(parent).index(p) + 1, new_p)
        return new_p

    # ---- comments ----------------------------------------------------------

    def add_comment(self, p: ET.Element, text: str) -> None:
        name = "word/comments.xml"
        if not self.pkg.has(name):
            tpl = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
                   f'<w:comments xmlns:w="{W_NS}"></w:comments>').encode()
            ET.register_namespace("w", W_NS)
            self.pkg.set_root(name, ET.fromstring(tpl), tpl)
            self._add_rel_and_ct()
        root = self.pkg.root(name)
        cid = max([int(c.get(w("id"), "0")) for c in root.findall(w("comment"))] + [-1]) + 1
        c = ET.SubElement(root, w("comment"))
        c.set(w("id"), str(cid))
        c.set(w("author"), self.author)
        c.set(w("date"), self.date)
        c.set(w("initials"), "".join(x[0] for x in self.author.split() if x)[:3] or "CC")
        cp = ET.SubElement(c, w("p"))
        ET.SubElement(ET.SubElement(cp, w("r")), w("annotationRef"))
        t = ET.SubElement(ET.SubElement(cp, w("r")), w("t"))
        t.text = text
        t.set(f"{{{XML_NS}}}space", "preserve")
        ppr = p.find(w("pPr"))
        start = ET.Element(w("commentRangeStart"))
        start.set(w("id"), str(cid))
        p.insert(1 if ppr is not None else 0, start)
        end = ET.SubElement(p, w("commentRangeEnd"))
        end.set(w("id"), str(cid))
        ref_run = ET.SubElement(p, w("r"))
        ET.SubElement(ref_run, w("commentReference")).set(w("id"), str(cid))

    def _add_rel_and_ct(self) -> None:
        rels_name = "word/_rels/document.xml.rels"
        rels = self.pkg.root(rels_name)
        if not any(r.get("Type") == COMMENTS_REL for r in rels):
            ids = {r.get("Id") for r in rels}
            n = 1
            while f"rId{n}" in ids:
                n += 1
            rel = ET.SubElement(rels, f"{{{REL_NS}}}Relationship")
            rel.set("Id", f"rId{n}")
            rel.set("Type", COMMENTS_REL)
            rel.set("Target", "comments.xml")
        ct = self.pkg.root("[Content_Types].xml")
        if not any(o.get("PartName") == "/word/comments.xml" for o in ct):
            o = ET.SubElement(ct, f"{{{CT_NS}}}Override")
            o.set("PartName", "/word/comments.xml")
            o.set("ContentType", COMMENTS_CT)

    # ---- settings ----------------------------------------------------------

    def set_all_markup(self) -> None:
        name = "word/settings.xml"
        if not self.pkg.has(name):
            return
        root = self.pkg.root(name)
        for rv in root.findall(w("revisionView")):
            rv.attrib.clear()
            for k in ("markup", "comments", "insDel", "formatting"):
                rv.set(w(k), "true")


def _render_new(tokens: List[dict]) -> str:
    s = ""
    for i, t in enumerate(tokens):
        s += (" " if t["sp"] and i else "") + t["t"]
    return s


def segments(h: dict, explicit_bold: bool) -> List[dict]:
    """Split a hunk's new text into the paragraphs the PDF prints it as.

    Each segment is {"starts": True if the PDF starts a paragraph at its
    first token, "runs": [(text, bold)]}. Runs follow the PDF's bold words;
    bold is True/False when the PDF's fonts were read (explicit_bold),
    otherwise True/None (None keeps the surrounding formatting). A manual
    --bold makes every run bold.
    """
    segs: List[dict] = []
    for i, t in enumerate(h["new_tokens"]):
        if not segs or (i and t.get("brk")):
            segs.append({"starts": bool(t.get("brk")), "tokens": []})
        segs[-1]["tokens"].append(t)
    for seg in segs:
        runs: List[list] = []
        for k, t in enumerate(seg["tokens"]):
            b = True if (h.get("bold") or t.get("b")) else (False if explicit_bold else None)
            piece = (" " if t["sp"] and k else "") + t["t"]
            if runs and runs[-1][1] == b:
                runs[-1][0] += piece
            else:
                runs.append([piece, b])
        seg["runs"] = [tuple(r) for r in runs]
        seg["text"] = "".join(r[0] for r in runs)
        del seg["tokens"]
    return segs


def _host_fully_deleted(ops: dict, key, host) -> bool:
    label = len(host.label) + 1 if host.label else 0
    toks = [t for t in tokens_with_spans(host.text) if t[1] >= label]
    return bool(toks) and any(o[2] == "del" and o[0] <= toks[0][1] and o[3] >= toks[-1][2]
                              for o in ops.get(key, []))


def _at_para_end(para, pos: int) -> bool:
    toks = tokens_with_spans(para.text)
    return not toks or toks[-1][2] <= pos


def plan_and_apply(diff: dict, base_path: Path, out_path: Path, author: str, date: str,
                   allow_existing_revisions: bool = False) -> dict:
    hunks = diff["hunks"]
    missing = [h["id"] for h in hunks if h.get("classification") not in CLASSIFICATIONS]
    if missing:
        raise BuildError(f"unclassified or invalid classification on hunks: {', '.join(missing)}")
    if sha256_file(base_path) != diff["base"]["sha256"]:
        raise BuildError(f"{base_path} changed since compare.py ran; re-run the comparison")
    pkg = DocxPackage(base_path)
    rl = Redliner(pkg, author, date)
    existing = rl.doc.revisions_and_comments()
    if (existing["insertions"] or existing["deletions"]) and not allow_existing_revisions:
        raise BuildError(f"base document already has tracked changes {existing}; ask the user whether to "
                         "accept or reject them first (then re-run compare.py on the clean file)")

    changes = [h for h in hunks if h["classification"] == "change"]
    for h in changes:
        if h.get("involves_masked") or MASK_TOKEN in [t["t"] for t in h["new_tokens"]]:
            raise BuildError(f"hunk {h['id']} involves masked Restricted data and cannot be applied; "
                             "classify it restricted_excluded")

    # Per paragraph: list of ops (pos, order, kind, payload)
    ops: Dict[Tuple[str, int], list] = {}
    new_paras: List[tuple] = []
    paras_text = {}
    for part, plist in rl.doc.paragraphs.items():
        for para in plist:
            paras_text[(part, para.index)] = para

    explicit_bold = bool(diff.get("bold_detected"))
    layout_fallbacks: List[str] = []
    order = 0
    for h in changes:
        olds = h["old_positions"]
        text = _render_new(h["new_tokens"])
        by_para: Dict[Tuple[str, int], List[list]] = {}
        for pos in olds:
            by_para.setdefault((pos[0], pos[1]), []).append(pos)
        keys = list(by_para)
        insert_at = None
        # Signed mode: new text the PDF prints as several paragraphs (an
        # added section) is inserted as real paragraphs, not run together.
        segs = segments(h, explicit_bold) if (text and diff["mode"] == "signed" and
                                             not h.get("new_paragraph")) else []
        all_new = False
        if keys and len(segs) > 1:
            x = paras_text[keys[0]]
            x_label = len(x.label) + 1 if x.label else 0
            xs = min(p[2] for p in by_para[keys[0]])
            x_toks = [t for t in tokens_with_spans(x.text) if t[1] >= x_label]
            x_full = bool(x_toks) and xs <= x_toks[0][1] and max(p[3] for p in by_para[keys[0]]) >= x_toks[-1][2]
            x_last = x.index == len(rl.doc.paragraphs[keys[0][0]]) - 1
            # A wholly replaced, unnumbered paragraph gives way entirely, so
            # the new section doesn't inherit its formatting ("The rest of
            # this page is intentionally left blank" is often centred).
            all_new = x_full and not x.label and not x_last
        for k_i, key in enumerate(keys):
            para = paras_text[key]
            label_len = len(para.label) + 1 if para.label else 0
            positions = by_para[key]
            s, e = min(p[2] for p in positions), max(p[3] for p in positions)
            para_toks = [t for t in tokens_with_spans(para.text) if t[1] >= label_len]
            fully = bool(para_toks) and s <= para_toks[0][1] and e >= para_toks[-1][2]
            # A fully deleted paragraph loses its mark too (it merges away),
            # unless the hunk's replacement text is going into it.
            keep_mark = k_i == 0 and bool(text) and not all_new
            if s < label_len:
                if not fully:
                    raise BuildError(f"hunk {h['id']} edits the automatic number at {h['location']}; "
                                     "classify it formatting (numbering is not text)")
                s = label_len
            if fully:
                s, e = label_len, len(para.text)
                last_in_part = para.index == len(rl.doc.paragraphs[key[0]]) - 1
                if not keep_mark and not last_in_part:
                    rl.mark_deleted.add(key)
            elif not text and len(keys) == 1:
                # Deleting a whole word between two spaces would leave a
                # double space: take one space with it. Punctuation such as
                # the comma in "2021, describing" keeps its neighbours.
                space_before = s > label_len and para.text[s - 1] == " "
                space_after = e < len(para.text) and para.text[e] == " "
                if space_before and (space_after or e == len(para.text)):
                    s -= 1
                elif s <= label_len and space_after:
                    e += 1
            if e > s:
                ops.setdefault(key, []).append((s, 0, "del", e))
            if k_i == 0:
                # Replacement text goes after the struck text: Word readers
                # expect deletion first, then insertion.
                insert_at = (key, e)
        if not text:
            continue
        order += 1
        if segs and keys and len(segs) > 1:
            key, pos = insert_at
            host = paras_text[key]
            if all_new:
                prev = rl.doc.paragraphs[key[0]][host.index - 1] if host.index else host
                new_paras.append((key, order, [{"runs": sg["runs"], "text": sg["text"]} for sg in segs],
                                  None, prev.element))
                continue
            if key in rl.mark_deleted or _at_para_end(host, pos) or not any(
                    t[1] >= pos for t in tokens_with_spans(host.text)):
                rest = segs[1:]
                if segs[0]["starts"] and key not in rl.mark_deleted and not _host_fully_deleted(ops, key, host):
                    rest = segs
                else:
                    ops.setdefault(key, []).append((pos, 1, "ins", segs[0]["text"], None, segs[0]["runs"]))
                new_paras.append((key, order, [{"runs": sg["runs"], "text": sg["text"]} for sg in rest], None, None))
                continue
            layout_fallbacks.append(h["id"])
        if insert_at is None:  # pure insertion
            before, after = h.get("anchor_before"), h.get("anchor_after")
            if segs and before and (len(segs) > 1 or segs[0]["starts"]):
                key = (before[0], before[1])
                if _at_para_end(paras_text[key], before[3]):
                    rest = segs
                    if not segs[0]["starts"]:
                        lead = " " if h["new_tokens"][0]["sp"] else ""
                        runs0 = list(segs[0]["runs"])
                        runs0[0] = (lead + runs0[0][0], runs0[0][1])
                        ops.setdefault(key, []).append((before[3], 1, "ins", lead + segs[0]["text"], None, runs0))
                        rest = segs[1:]
                    new_paras.append((key, order, [{"runs": sg["runs"], "text": sg["text"]} for sg in rest],
                                      None, None))
                    continue
                if len(segs) > 1:
                    layout_fallbacks.append(h["id"])
            if h.get("new_paragraph") and before:
                new_paras.append(((before[0], before[1]), order, h.get("new_paragraphs") or
                                  [{"text": text, "ppr": None, "rpr": None}], h.get("bold") or None, None))
                continue
            if before:  # after the preceding token (end of its paragraph at a boundary)
                key = (before[0], before[1])
                lead = " " if h["new_tokens"][0]["sp"] else ""
                ops.setdefault(key, []).append((before[3], 1, "ins", lead + text, h.get("bold", False)))
            elif after:
                key = (after[0], after[1])
                ops.setdefault(key, []).append((after[2], 1, "ins", text + " ", h.get("bold", False)))
            continue
        key, s = insert_at
        if h.get("new_paragraph"):
            new_paras.append((key, order, [{"text": text, "ppr": None, "rpr": None}], h.get("bold") or None, None))
        else:
            ops.setdefault(key, []).append((s, 1, "ins", text, h.get("bold", False)))

    for key, plist in ops.items():
        para = paras_text[key]
        # Right to left; at the same position delete first, then insert.
        for op in sorted(plist, key=lambda o: (-o[0], o[1])):
            if op[2] == "del":
                rl.delete_range(para, op[0], op[3])
            else:
                rl.insert_text(para, op[0], op[3], op[4], op[5] if len(op) > 5 else None)
    for key in rl.mark_deleted:
        rl.delete_mark(paras_text[key].element)
    # Bottom-up, and later hunks first at the same paragraph, so each
    # hunk's paragraphs land in document order.
    for key, _order, specs, bold, style_from in sorted(new_paras, key=lambda x: (-x[0][1], -x[1])):
        para = paras_text[key]
        src = style_from if style_from is not None else para.element
        runs = [r for r in src.findall(f".//{w('r')}") if r.find(w("t")) is not None] or \
            src.findall(f".//{w('r')}")
        anchor = para.element
        for spec in specs:
            template_run = runs[-1] if runs else None
            if spec.get("rpr"):
                template_run = ET.Element(w("r"))
                template_run.append(parse_xml(spec["rpr"].encode("utf-8")))
            anchor = rl.insert_paragraph_after(anchor, pkg.root(key[0]), spec["text"], template_run,
                                               bold, spec.get("ppr"), spec.get("runs"), style_from)

    # Comments: per-hunk comments and free-standing ones anchored by text.
    comment_count = 0
    body = rl.doc.paragraphs["word/document.xml"]

    def surviving(index: int):
        for p in body[index:]:
            if ("word/document.xml", p.index) not in rl.mark_deleted:
                return p.element
        return body[-1].element

    for h in hunks:
        if not h.get("comment"):
            continue
        ref = (h["old_positions"] or [h.get("anchor_before") or h.get("anchor_after")])[0]
        idx = ref[1] if ref and ref[0] == "word/document.xml" else 0
        prefix = "" if ref and ref[0] == "word/document.xml" else f"[{h['location']}] "
        rl.add_comment(surviving(idx), prefix + h["comment"])
        comment_count += 1
    for c in diff.get("comments", []):
        target = normalize_text(c["anchor_text"]).lower().strip()
        hit = next((p for p in body if target and target in normalize_text(p.text).lower()), None)
        if hit is None:
            raise BuildError(f"comment anchor text not found in the document: {c['anchor_text']!r}")
        rl.add_comment(surviving(hit.index), c["text"])
        comment_count += 1

    rl.set_all_markup()
    pkg.save(out_path)
    return {"output": str(out_path), "changes_applied": len(changes), "comments": comment_count,
            "paragraph_marks_deleted": len(rl.mark_deleted),
            "paragraphs_inserted": sum(len(x[2]) for x in new_paras),
            "layout_fallbacks": layout_fallbacks}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--diff", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--author", default=AUTHOR_DEFAULT)
    ap.add_argument("--date", help="ISO timestamp for every revision (default: now, UTC)")
    ap.add_argument("--allow-existing-revisions", action="store_true")
    args = ap.parse_args(argv)
    diff = load_json(args.diff)
    date = args.date or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / output_name(diff)
    try:
        summary = plan_and_apply(diff, Path(diff["base"]["path"]), out, args.author, date,
                                 args.allow_existing_revisions)
    except BuildError as exc:
        print(f"REFUSED: {exc}")
        return 1
    fallbacks = summary.pop("layout_fallbacks")
    for k, v in summary.items():
        print(f"{k}: {v}")
    if fallbacks:
        print(f"LAYOUT: hunks {', '.join(fallbacks)} add several paragraphs in the middle of an existing "
              "paragraph, so they were inserted as running text. Add a --comment on each saying the PDF "
              "prints them as separate paragraphs.")
    print("Next: run proof.py on this file before delivering it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
