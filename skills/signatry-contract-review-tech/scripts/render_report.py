#!/usr/bin/env python3
"""Render a Signatry IT contract review report from findings.json.

Usage:
  python3 render_report.py findings.json --contract-text contract.txt --out report.html

Verifies every non-null quote appears verbatim (whitespace- and quote-style-
normalized) in the contract text; exits non-zero listing failures otherwise.

Uncatalogued findings (UC-nn) are validated separately from catalog rules:
quote required, title and policy_basis required, basis must cite a specific
policy section or be exactly "Basis to confirm", status yellow or red, and
red only with a specific basis. See references/policy-rules.md, "UC".
"""
import argparse, base64, datetime, html, json, re, sys
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
CATS = {"VR": "Vendor risk & governance", "DP": "Data protection & classification",
        "IR": "Incident response", "RT": "Retention & termination",
        "AI": "AI & technology", "LR": "Liability (data-related)",
        "NDA": "NDA terms", "PT": "Partner data-sharing"}
ORDER = list(CATS)
STATUS = {"red": ("RED", "p-red"), "yellow": ("YELLOW", "p-yellow"),
          "green": ("GREEN", "p-green"), "na": ("N/A", "p-na")}
UC_ID = re.compile(r"^UC-\d{2}$")
BASIS_TO_CONFIRM = "Basis to confirm"
# A specific basis names a policy code plus a section/policy number, or a Privacy Notice ID.
SPECIFIC_BASIS = re.compile(r"\bITS?\d{2}\b[^;]*?(§\s*\d|\bPolicy\s+\d|\bTier\s+\d)|\bPN-\d{2}\b")


def norm(s):
    s = s.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    s = s.replace("–", "-").replace("—", "-").replace(" ", " ")
    return re.sub(r"\s+", " ", s).strip().lower()


def load_rules():
    """Parse **ID Title.** Basis: ... lines from policy-rules.md."""
    rules = {}
    text = (SKILL / "references" / "policy-rules.md").read_text(encoding="utf-8")
    for m in re.finditer(r"^\*\*([A-Z]+-\d+) ([^*]+?)\.\*\*(.*)$", text, re.M):
        rid, title, rest = m.group(1), m.group(2).strip(), m.group(3)
        b = re.search(r"Basis:\s*([^.]+(?:\.\d[^.]*)*)", rest)
        rules[rid] = (title, b.group(1).strip() if b else "")
    return rules


def esc(s):
    return html.escape(s or "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("findings")
    ap.add_argument("--contract-text", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    data = json.loads(Path(a.findings).read_text(encoding="utf-8"))
    src = norm(Path(a.contract_text).read_text(encoding="utf-8"))
    rules = load_rules()

    def quote_ok(label, q):
        for p in [p for p in re.split(r"\s*(?:\.\.\.|…)\s*", q) if p.strip()]:
            if norm(p) not in src:
                errors.append(f"{label}: quote not found verbatim -> {p[:90]!r}")

    errors = []
    if not (data.get("uncatalogued_sweep") or "").strip():
        errors.append("uncatalogued_sweep: missing (state the sections swept in step 4b)")

    uc = [f for f in data["findings"] if UC_ID.match(f.get("rule_id", ""))]
    data["findings"] = [f for f in data["findings"] if not UC_ID.match(f.get("rule_id", ""))]
    for f in uc:
        rid = f["rule_id"]
        if f.get("status") not in ("red", "yellow"):
            errors.append(f"{rid}: uncatalogued findings must be yellow or red")
        for k in ("title", "issue", "recommendation", "policy_basis"):
            if not f.get(k):
                errors.append(f"{rid}: missing {k}")
        basis = (f.get("policy_basis") or "").strip()
        specific = bool(SPECIFIC_BASIS.search(basis))
        if basis and not specific and basis != BASIS_TO_CONFIRM:
            errors.append(f"{rid}: policy_basis must cite a policy section (e.g. 'IT10 §5.1.6', "
                          f"'IT14 Policy 6', 'PN-08') or be exactly '{BASIS_TO_CONFIRM}'")
        if f.get("status") == "red" and not specific:
            errors.append(f"{rid}: red requires a specific policy_basis; use yellow with '{BASIS_TO_CONFIRM}'")
        if not f.get("quote"):
            errors.append(f"{rid}: uncatalogued findings need a verbatim quote (missing terms are not UC findings)")
        else:
            quote_ok(rid, f["quote"])
    if len({f["rule_id"] for f in uc}) != len(uc):
        errors.append("UC: duplicate UC ids")

    counsel = data.get("counsel_review") or []
    for i, c in enumerate(counsel, 1):
        if not c.get("topic"):
            errors.append(f"counsel_review[{i}]: missing topic")
        if c.get("quote"):
            quote_ok(f"counsel_review[{i}]", c["quote"])

    for f in data["findings"]:
        if f["rule_id"] not in rules:
            errors.append(f"{f['rule_id']}: unknown rule id (use UC-nn for issues outside the catalog)")
        if f["status"] not in STATUS:
            errors.append(f"{f['rule_id']}: bad status {f['status']}")
        q = f.get("quote")
        if q:
            quote_ok(f["rule_id"], q)
        if f["status"] in ("red", "yellow"):
            for k in ("issue", "recommendation"):
                if not f.get(k):
                    errors.append(f"{f['rule_id']}: missing {k}")
            if not q and not f.get("absent"):
                errors.append(f"{f['rule_id']}: needs quote or absent")
    if errors:
        print("VERIFICATION FAILED:\n  " + "\n  ".join(errors), file=sys.stderr)
        sys.exit(1)

    fs = sorted(data["findings"], key=lambda f: (ORDER.index(f["rule_id"].split("-")[0]), f["rule_id"]))
    counts = {k: sum(1 for f in fs if f["status"] == k) for k in STATUS}

    rows, last = [], None
    for f in fs:
        cat = f["rule_id"].split("-")[0]
        if cat != last:
            rows.append(f'<tr class="cat"><td colspan="5">{CATS[cat]}</td></tr>')
            last = cat
        title, basis = rules[f["rule_id"]]
        label, cls = STATUS[f["status"]]
        pill = f'<span class="pill {cls}">{label}</span>'
        if f["status"] in ("red", "yellow"):
            pill = f'<a class="jump" href="#{f["rule_id"]}">{pill}</a>'
        sec = esc(f.get("section") or ("—" if f["status"] != "na" else f.get("note", "")))
        rows.append(f"<tr><td><b>{f['rule_id']}</b></td><td>{esc(title)}"
                    + (f'<div class="refs">{esc(f["note"])}</div>' if f.get("note") and f["status"] == "green" else "")
                    + f"</td><td class='refs'>{esc(basis)}</td><td>{pill}</td><td>{sec}</td></tr>")

    cards = []
    for status in ("red", "yellow"):
        for f in [x for x in fs if x["status"] == status]:
            title, basis = rules[f["rule_id"]]
            label, cls = STATUS[status]
            ev = (f"<blockquote>&ldquo;{esc(f['quote'])}&rdquo;</blockquote>" if f.get("quote")
                  else f'<p class="absent">No provision found. Searched: {esc(f.get("absent"))}</p>')
            refs = ", ".join(f"<code>{esc(c)}</code>" for c in f.get("clause_ref", [])) or "—"
            cards.append(f'''<article class="card {status}" id="{f["rule_id"]}">
<div class="hd"><span class="pill {cls}">{label}</span><span class="id">{f["rule_id"]}</span><h3>{esc(title)}</h3></div>
<div class="bd"><div class="lbl">Contract section</div><div>{esc(f.get("section") or "—")}</div>
<div class="lbl">Contract language</div>{ev}
<div class="lbl">Issue</div><p>{esc(f["issue"])}</p>
<div class="lbl">Recommendation</div><p>{esc(f["recommendation"])}</p>
<div class="refs"><b>Policy basis:</b> {esc(basis)} &nbsp;·&nbsp; <b>Standard clause:</b> {refs}</div></div></article>''')
    if not cards:
        cards = ['<p>No yellow or red findings.</p>']

    uc_cards = []
    for status in ("red", "yellow"):
        for f in sorted((x for x in uc if x["status"] == status), key=lambda x: x["rule_id"]):
            label, cls = STATUS[status]
            refs = ", ".join(f"<code>{esc(c)}</code>" for c in f.get("clause_ref", [])) or "None in library"
            confirm = ' <span class="pill p-na">CONFIRM BASIS</span>' if f["policy_basis"].strip() == BASIS_TO_CONFIRM else ""
            uc_cards.append(f'''<article class="card {status}" id="{f["rule_id"]}">
<div class="hd"><span class="pill {cls}">{label}</span><span class="id">{f["rule_id"]}</span><h3>{esc(f["title"])}</h3></div>
<div class="bd"><div class="lbl">Contract section</div><div>{esc(f.get("section") or "—")}</div>
<div class="lbl">Contract language</div><blockquote>&ldquo;{esc(f["quote"])}&rdquo;</blockquote>
<div class="lbl">Issue</div><p>{esc(f["issue"])}</p>
<div class="lbl">Recommendation</div><p>{esc(f["recommendation"])}</p>
<div class="refs"><b>Policy basis:</b> {esc(f["policy_basis"])}{confirm} &nbsp;·&nbsp; <b>Standard clause:</b> {refs}</div></div></article>''')
    sweep = f'<p class="refs"><b>Sections swept:</b> {esc(data["uncatalogued_sweep"])}</p>'
    uc_html = sweep + ("\n".join(uc_cards) if uc_cards
                       else "<p>No issues found outside the rule catalog.</p>")

    if counsel:
        counsel_html = "<ul class='counsel'>" + "".join(
            f"<li><b>{esc(c.get('section') or '—')}</b> {esc(c['topic'])}"
            + (f"<blockquote>&ldquo;{esc(c['quote'])}&rdquo;</blockquote>" if c.get("quote") else "")
            + "</li>" for c in counsel) + "</ul>"
    else:
        counsel_html = "<p>No items routed to counsel.</p>"

    c = data["contract"]
    meta_fields = [("Counterparty", c.get("counterparty")), ("Signatry entity", c.get("client_entity")),
                   ("Contract type", c.get("type")), ("Contract date", c.get("date")),
                   ("File reviewed", c.get("file")), ("Data in scope", c.get("data_scope")),
                   ("Major System / Service", c.get("major_system_or_service")),
                   ("Prepared for", c.get("reviewer")), ("Review date", c.get("review_date"))]
    meta = "".join(f"<div><b>{k}</b>{esc(v)}</div>" for k, v in meta_fields if v)
    notes = data.get("notes") or []
    notes_html = ("<ul class='notes'>" + "".join(f"<li>{esc(n)}</li>" for n in notes) + "</ul>") if notes else ""

    logo = base64.b64encode((SKILL / "assets" / "logo_white_1C.png").read_bytes()).decode()
    t = (SKILL / "assets" / "report-template.html").read_text(encoding="utf-8")
    rep = {
        "TITLE": f"{c.get('counterparty', 'Contract')} IT Review",
        "CONTRACT_TITLE": esc(c.get("title")), "LOGO": f"data:image/png;base64,{logo}",
        "META": meta, "N_RED": str(counts["red"]), "N_YELLOW": str(counts["yellow"]),
        "N_GREEN": str(counts["green"]), "N_NA": str(counts["na"]), "N_UC": str(len(uc)),
        "UC_SECTION": uc_html, "COUNSEL": counsel_html,
        "SUMMARY": esc(data.get("summary")), "NOTES": notes_html,
        "ROWS": "\n".join(rows), "CARDS": "\n".join(cards),
        "BENCHMARKS": "IT07 v1.2, IT08 v1.3, IT10 v1.0, IT11 v1.2, IT14 v2.0, IT15 v1.0, ITS06 v1.0, Privacy Notice (eff. 9 SEP 2026)",
        "GENERATED": datetime.date.today().isoformat(),
    }
    for k, v in rep.items():
        t = t.replace("{{" + k + "}}", v)
    Path(a.out).write_text(t, encoding="utf-8")
    print(f"OK: {a.out}  red={counts['red']} yellow={counts['yellow']} green={counts['green']} "
          f"na={counts['na']} uncatalogued={len(uc)} counsel={len(counsel)}")


if __name__ == "__main__":
    main()
