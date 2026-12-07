"""Build small, fully synthetic .docx files for the tests.

No real agreement is ever used as a fixture: signed legal documents can be
privileged, so every test document is generated here from a short spec.

    make_docx(path, [
        {"text": "AGREEMENT", "style": "Title"},
        {"runs": ["The ", "Donor", " agrees."], "num": 0},     # numbered, level 0
        {"text": "Fees are due.{fn1}", "num": 1},              # level 1, footnote ref
    ], header="Grant Agreement", footer="Confidential",
       footnotes={"fn1": "Net of expenses."})
"""
from __future__ import annotations

import zipfile
from xml.sax.saxutils import escape

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
ROOT_NS = (f'xmlns:w="{W}" xmlns:r="{R}" '
           'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
           'xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml" mc:Ignorable="w14"')


def _run(text: str, bold: bool = False) -> str:
    rpr = "<w:rPr><w:b/></w:rPr>" if bold else ""
    return f'<w:r>{rpr}<w:t xml:space="preserve">{escape(text)}</w:t></w:r>'


def _runs_with_notes(text: str, notes_order: list, bold=False) -> str:
    out = []
    while "{fn" in text:
        pre, rest = text.split("{fn", 1)
        num, text = rest.split("}", 1)
        if pre:
            out.append(_run(pre, bold))
        key = f"fn{num}"
        if key not in notes_order:
            notes_order.append(key)
        nid = notes_order.index(key) + 1
        out.append(f'<w:r><w:rPr><w:vertAlign w:val="superscript"/></w:rPr>'
                   f'<w:footnoteReference w:id="{nid}"/></w:r>')
    if text:
        out.append(_run(text, bold))
    return "".join(out)


def _para(spec: dict, notes_order: list) -> str:
    ppr = []
    if spec.get("style"):
        ppr.append(f'<w:pStyle w:val="{spec["style"]}"/>')
    if spec.get("num") is not None:
        ppr.append(f'<w:numPr><w:ilvl w:val="{spec["num"]}"/><w:numId w:val="1"/></w:numPr>')
    if spec.get("align"):
        ppr.append(f'<w:jc w:val="{spec["align"]}"/>')
    body = "".join(_runs_with_notes(r, notes_order, spec.get("bold", False))
                   for r in spec.get("runs", [spec.get("text", "")]))
    return f'<w:p>{"<w:pPr>" + "".join(ppr) + "</w:pPr>" if ppr else ""}{body}</w:p>'


NUMBERING = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:numbering {ROOT_NS}>
<w:abstractNum w:abstractNumId="0">
<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/><w:pPr><w:ind w:left="360" w:hanging="360"/></w:pPr></w:lvl>
<w:lvl w:ilvl="1"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1.%2"/><w:pPr><w:ind w:left="720" w:hanging="360"/></w:pPr></w:lvl>
<w:lvl w:ilvl="2"><w:start w:val="1"/><w:numFmt w:val="lowerLetter"/><w:lvlText w:val="(%3)"/><w:pPr><w:ind w:left="1080" w:hanging="360"/></w:pPr></w:lvl>
</w:abstractNum>
<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>
</w:numbering>"""

STYLES = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles {ROOT_NS}>
<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Liberation Serif" w:hAnsi="Liberation Serif"/><w:sz w:val="22"/></w:rPr></w:rPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:pPr><w:spacing w:after="120"/></w:pPr></w:style>
<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:pPr><w:jc w:val="center"/></w:pPr><w:rPr><w:b/><w:sz w:val="28"/></w:rPr></w:style>
</w:styles>"""

SETTINGS = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:settings {ROOT_NS}><w:revisionView w:markup="false"/><w:defaultTabStop w:val="720"/></w:settings>"""


def make_docx(path, paragraphs, header=None, footer=None, footnotes=None):
    notes_order: list = []
    body = "".join(_para(p, notes_order) for p in paragraphs)
    refs = ""
    if header:
        refs += '<w:headerReference w:type="default" r:id="rIdH"/>'
    if footer:
        refs += '<w:footerReference w:type="default" r:id="rIdF"/>'
    sect = (f'<w:sectPr>{refs}<w:pgSz w:w="12240" w:h="15840"/>'
            '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" '
            'w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>')
    document = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                f'<w:document {ROOT_NS}><w:body>{body}{sect}</w:body></w:document>')
    rels = ['<Relationship Id="rIdS" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>',
            '<Relationship Id="rIdN" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" Target="numbering.xml"/>',
            '<Relationship Id="rIdT" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/settings" Target="settings.xml"/>']
    overrides = [("/word/document.xml", "document.main"), ("/word/styles.xml", "styles"),
                 ("/word/numbering.xml", "numbering"), ("/word/settings.xml", "settings")]
    parts = {"word/document.xml": document, "word/styles.xml": STYLES,
             "word/numbering.xml": NUMBERING, "word/settings.xml": SETTINGS}
    if header:
        parts["word/header1.xml"] = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                                     f'<w:hdr {ROOT_NS}><w:p>{_run(header)}</w:p></w:hdr>')
        rels.append('<Relationship Id="rIdH" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header" Target="header1.xml"/>')
        overrides.append(("/word/header1.xml", "header"))
    if footer:
        parts["word/footer1.xml"] = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                                     f'<w:ftr {ROOT_NS}><w:p>{_run(footer)}</w:p></w:ftr>')
        rels.append('<Relationship Id="rIdF" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" Target="footer1.xml"/>')
        overrides.append(("/word/footer1.xml", "footer"))
    if notes_order:
        notes_xml = ('<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
                     '<w:footnote w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r></w:p></w:footnote>')
        for i, key in enumerate(notes_order, start=1):
            notes_xml += (f'<w:footnote w:id="{i}"><w:p><w:r><w:rPr><w:vertAlign w:val="superscript"/></w:rPr>'
                          f'<w:footnoteRef/></w:r>{_run(" " + (footnotes or {}).get(key, ""))}</w:p></w:footnote>')
        parts["word/footnotes.xml"] = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                                       f'<w:footnotes {ROOT_NS}>{notes_xml}</w:footnotes>')
        rels.append('<Relationship Id="rIdFN" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes" Target="footnotes.xml"/>')
        overrides.append(("/word/footnotes.xml", "footnotes"))
    ct = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="xml" ContentType="application/xml"/>'
          + "".join(f'<Override PartName="{p}" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.{t}+xml"/>'
                    for p, t in overrides) + "</Types>")
    pkg_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                '</Relationships>')
    doc_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                + "".join(rels) + "</Relationships>")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", ct)
        zf.writestr("_rels/.rels", pkg_rels)
        zf.writestr("word/_rels/document.xml.rels", doc_rels)
        for name, xml in parts.items():
            zf.writestr(name, xml)
    return path
