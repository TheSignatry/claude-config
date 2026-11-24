# Changelog — signatry-contract-review-tech

## 2026-11-24 — v0.2, issues outside the rule catalog and a counsel-review list

An evaluation found the review was closed-world: it only rated clauses against the rules in `references/policy-rules.md`. A clause that touched data protection, security, vendor risk, incident response, retention, or AI use but matched no rule had nowhere to go. It was either skipped, because the guardrail "every finding must trace to a rule ID" made skipping the safe choice; forced into the nearest rule, with the wrong basis and clause reference; or left as an unscored note. `render_report.py` rejected any rule ID outside the catalog. Test clauses that fell through this way included a cyber-insurance waiver, suspension with data deletion over late payment, a "backups at our discretion" disclaimer, and vendor AI messaging donors without review.

Changes:

- **New `UC-nn` finding type** (`policy-rules.md`, "UC" section). It records a clause that is in scope but uncatalogued. It requires a verbatim quote, so a missing term is never a UC finding and requirements can't be invented. It also requires a `title` and a `policy_basis`, which must cite a specific section (for example "IT10 §5.1.6," "IT14 Policy 6," or "PN-08") or say exactly "Basis to confirm." Status is Yellow, or Red only with a specific basis that the clause conflicts with. Where a rule partly covers a clause, the rule is rated and a UC finding covers only the remainder.
- **New workflow step 4b** (`SKILL.md`). After the rule pass, sweep the whole contract for in-scope uncatalogued clauses. The required `uncatalogued_sweep` field records which sections were swept, so a skipped sweep fails rendering instead of passing silently. Added a "UC sweep" row to `contract-type-profiles.md` for every contract type.
- **New `counsel_review` list** in `findings.json`. The existing guardrail already said to route purely legal questions to counsel, but the schema had no field for them. They now render in their own report section, with optional quotes checked verbatim.
- **`render_report.py`**: validates UC findings with the rules above, checks UC and counsel quotes verbatim, and requires `uncatalogued_sweep`. Made-up IDs within existing categories (for example `VR-11`) are still rejected, and the error now points to `UC-nn`.
- **`report-template.html`**: adds a fifth "Uncatalogued" tile, an "Outside the rule catalog: confirm policy basis" section with a CONFIRM BASIS marker, and a "Counsel review" section. UC findings stay out of the scorecard table and its Red/Yellow counts.
- Delivery step: the chat summary now gives the Uncatalogued count, says when any finding needs its basis confirmed, and points out recurring UC findings as candidates for new catalog rules.

## v0.1 — initial build

First version: the rule catalog (VR, DP, IR, RT, AI, LR, NDA, and PT), contract-type profiles, Privacy Notice commitments, the standard clause library (draft, pending Legal review), and the HTML report renderer with verbatim-quote verification. Recorded after the fact, when this changelog was created in v0.2.
