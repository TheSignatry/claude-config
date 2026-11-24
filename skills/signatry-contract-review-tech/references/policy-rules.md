# Policy Rule Catalog

Built from these source versions (SharePoint `Department-Shared/Technology/01_Policies/`):

| Policy | Version | Reviewed |
|---|---|---|
| IT07 Data Retention | 1.2 | 23 OCT 2026 |
| IT08 Incident Response | 1.3 | 13 APR 2026 |
| IT10 Vendor Risk Management | 1.0 | 7 APR 2026 |
| IT11 Information Security | 1.2 | 28 JUL 2026 |
| IT14 Responsible Use of AI | 2.0 | 16 JUL 2026 |
| IT15 Data Classification | 1.0 | 28 JUL 2026 |
| ITS06 SLA Management Standards | 1.0 | 21 JAN 2026 |
| Privacy Notice (thesignatry.com/privacy) | — | Effective 9 SEP 2026 |

Status key: **G** = meets the rule, **Y** = partial, weak, or vague, **R** = missing where required, or in conflict with policy, **N/A** = doesn't apply (give the reason).

---

## VR — Vendor risk and governance (IT10, ITS06)

**VR-01 Executed contract and confidentiality.** Basis: IT10 §4.3.
- G: A signed agreement with confidentiality terms that cover Signatry information, or a separate NDA.
- Y: Confidentiality exists only in an unsigned or click-through document, or survives for less than the period the vendor keeps data.
- R: No confidentiality obligation.

**VR-02 Security attestation.** Basis: IT10 §4.4–4.6. Applies to Major Systems and Major Services.
- G: The vendor must provide a current SOC 2 Type 2 or ISO 27001 report, or complete ITM04, before contracting and every year after.
- Y: Only "on request," "if one exists," a summary instead of the report, or SOC 2 Type 1.
- R: No attestation or questionnaire commitment for a Major System or Service.

**VR-03 Right to inspect and audit.** Basis: IT10 §5.3.2.
- G: The Signatry may review security documentation, test results, audits, and DR plans, with reasonable notice.
- Y: Limited to a questionnaire or summary, or subject to vendor discretion.
- R: Expressly prohibited, or missing for a Major System or Service.

**VR-04 Risk and exception reporting.** Basis: IT10 §5.3.3.
- G: Periodic reporting on unauthorized access, compromised data, loss of integrity, inability to process, and exceptions.
- Y: Reporting only after incidents.
- R: Missing for a Major System or Service.

**VR-05 Documented security controls (system security plan).** Basis: IT10 §5.1.5.
- G: The contract or an exhibit describes the vendor's security program, or includes it by reference.
- Y: Only general wording such as "industry standard."
- R: Missing.

**VR-06 Sanctions or remedies for security failure.** Basis: IT10 §5.1.6.
- G: A security breach is a material breach, with a termination right, service credits, or uncapped or super-capped liability.
- Y: Only general breach remedies.
- R: Security failures are excluded from remedies.

**VR-07 SLA terms.** Basis: IT10 §5.1.3(e) and §5.2.3; ITS06 §3–4. Applies to SaaS and hosted services.
- G: 99.5% availability during business hours (Mon–Fri, 08:00–17:00 Central), severity-based response times consistent with the ITS06 P0–P4 scale, and monthly SLA reports.
- Y: An SLA exists but is weaker, has no reporting, or relies on the vendor's own definitions.
- R: No SLA for a Major System.

**VR-08 Policy compliance and acceptable use.** Basis: IT10 §5.1.3(a) and §5.2.1.
- G: The vendor agrees to follow The Signatry's applicable security requirements, or equivalent controls are written into the contract.
- Y: Only the vendor's own policies apply, and The Signatry can't see them.
- R: The vendor disclaims any security obligations.

**VR-09 Security contacts and notices.** Basis: IT10 §5.3.1.
- G: Security notices go to a named Signatry contact (tech@thesignatry.com), and the vendor names its own security contact.
- Y: Only the general notices clause applies.
- R: Missing. Rate it **Y**, not R, if incident notice is otherwise strong.

**VR-10 Term and annual review.** Basis: IT10 §4.4 and §5.2.2.
- G: The term is 12 months or less, or The Signatry can terminate for convenience, or for a failed annual security review.
- Y: A multi-year term, but with termination for convenience on 30–90 days' notice.
- R: A multi-year lock-in with no exit tied to security.

## DP — Data protection and classification (IT15, IT11, IT10 §5.1.3)

**DP-01 Data ownership.** Basis: IT10 §5.1.3(b).
- G: The Signatry keeps ownership of its data and of outputs derived from it.
- Y: Silent on ownership, or the vendor owns "workpapers" or "aggregates" that contain Signatry data.
- R: The vendor claims ownership of, or a broad license to, Signatry data.

**DP-02 Confidential information definition and standard of care.** Basis: IT15 §2–4; IT11 §4.1.
- G: The definition expressly covers PII, NPI, donor and grant data, and business-sensitive information. The standard of care is at least reasonable care and no less than what the vendor uses for its own data.
- Y: The definition is generic, the standard is "commercially reasonable efforts," or the disclosure carve-outs are broad (affiliates, networks, "professional standards").
- R: Narrow definition, or no standard of care.

**DP-03 Technical safeguards.** Basis: IT11 §4.1, §4.6, and §4.10; IT14 Tier 3 definition.
- G: Encryption in transit and at rest, need-to-know access controls, MFA, timely patching, anti-malware, and logging.
- Y: Only "industry-standard safeguards," or some of these are missing.
- R: No safeguards commitment.

**DP-04 Restricted data handling.** Basis: IT15 §3–4; IT11 §4.1(4)(i)–(j).
- G: Restricted data (SSNs and government IDs, PCI, PHI and hardship details, privileged material, Board Confidential material, credentials) is excluded. If it must be exchanged, the contract requires minimization, a secure channel, named recipients, and PCI-DSS-compliant handling of card data.
- Y: Silent, but the scope suggests Restricted data may be exchanged, for example in tax, payroll, or audit work.
- R: The contract requires or allows Restricted data over insecure channels, or puts redaction or security of Restricted data on The Signatry.

**DP-05 Purpose limitation and processing instructions (DPA terms).** Basis: IT10 §5.1.3(c); Privacy Notice PN-01.
- G: The vendor uses personal data only to perform the services and on The Signatry's documented instructions.
- Y: Purpose is implied but not stated.
- R: The contract allows use "for any lawful purpose," "to improve our services," or similar.

**DP-06 Secondary use, aggregation, benchmarking, and marketing.** Basis: IT14 Policies 3–4; IT15 §2 (Anonymized); Privacy Notice PN-02, PN-03, and PN-07.
- G: Prohibited, or limited to aggregate data that meets the IT15 anonymization standard, with opt-in consent and no publication that could identify The Signatry, its donors, or its nonprofits.
- Y: Allowed for "anonymized" or "de-identified" data with no definition, or by opt-out.
- R: Consent is deemed by signing, the vendor uses identifiable data for its own analytics or marketing, or there's no time limit.

**DP-07 Secure transmission and burden-shifting.** Basis: IT11 §4.1 and §4.9; ITS11 Secure File Sharing.
- G: Confidential and Restricted data moves only through encrypted, access-controlled channels (portal, SFTP, ITS11 site).
- Y: Email or fax is mentioned without limits, or "you are responsible for securing communications."
- R: The Signatry must redact data or secure its own transfers before uploading to unvetted vendor tools.

**DP-08 Subprocessors, subcontractors, and affiliates.** Basis: IT10 §4.1–4.2; Privacy Notice PN-01.
- G: Flow-down of equivalent obligations, the vendor is fully liable for them, a list is available on request, and The Signatry gets notice of new subprocessors that handle Confidential data.
- Y: Flow-down exists but there's no list, or some categories (affiliates, software vendors) are outside it.
- R: Unlimited onward disclosure, or the vendor disclaims responsibility for subprocessors.

**DP-09 Data location.** Basis: Privacy Notice PN-09.
- G: Data is stored and processed in the US, or offshore only with written consent.
- Y: Silent.
- R: Offshore processing is expressly allowed without consent.

**DP-10 Compelled disclosure.** Basis: Privacy Notice PN-11.
- G: Prompt notice before disclosure, where legally allowed, a chance to object, and disclosure limited to what is required.
- Y: Notice only "if permitted," with no right to object.
- R: Disclosure at the vendor's discretion, with no notice.

**DP-11 Individual rights support.** Basis: Privacy Notice PN-06. Applies when the vendor holds donor or constituent PII.
- G: The vendor helps with access, correction, and deletion requests within a defined time.
- Y: Silent, where the vendor holds donor PII.
- N/A: The vendor holds no individual PII.

## IR — Incident response (IT08, IT11 §4.5)

**IR-01 Notification timing.** Basis: IT10 §5.1.3(d); IT08 §4.3.
- G: Notice within 72 hours or less of becoming aware.
- Y: "Promptly" or "without undue delay" with no outer limit, or longer than 72 hours.
- R: No breach notification obligation.

**IR-02 Notification scope.** Basis: IT08 §2 (Incident definition) and §4.3.
- G: Covers actual and suspected unauthorized access, loss, ransomware or malicious code, and availability incidents, including incidents at subprocessors and tools.
- Y: Only "unauthorized access," or subprocessor incidents are not clearly covered.
- R: Only confirmed breaches, or only those the law requires.

**IR-03 Cooperation and root-cause analysis.** Basis: IT08 §4.4–4.5.
- G: The vendor investigates, contains, cooperates, gives updates, and delivers a written root-cause analysis with corrective actions.
- Y: Cooperation but no root-cause analysis.
- R: No cooperation obligation.

**IR-04 Incident costs.** Basis: Privacy Notice PN-08; IT08.
- G: The vendor bears notification, credit monitoring, forensic, and remediation costs, and regulatory fines, to the extent it caused the incident.
- Y: The costs are recoverable only as general damages under a cap.
- R: The costs are excluded as consequential damages.

## RT — Retention and termination (IT07, IT10 §5.3.4)

**RT-01 Return or destruction at termination.** Basis: IT10 §5.1.3(f) and §5.3.4; IT07 §3.2.
- G: Return or certified destruction of Signatry data within a defined period, using methods that preserve confidentiality.
- Y: Destruction "per vendor retention policy" with no certificate, or a long default period.
- R: No return or destruction obligation, or the vendor keeps data indefinitely.

**RT-02 Retention period.** Basis: IT07 §3.1 (default 7 years; vendor and subcontractor personal data for the length of the contract).
- G: Retention is limited to the life of the contract, plus any period legally required and stated.
- Y: Retention up to 7 years under a professional-standards requirement, with confidentiality continuing to apply.
- R: Indefinite retention, or retention beyond 7 years with no legal basis.

**RT-03 Access termination.** Basis: IT10 §5.3.4; IT11 §4.1.
- G: The vendor ends all access to Signatry systems and accounts at termination.
- N/A: The vendor has no access to Signatry systems.

**RT-04 Survival.** Basis: IT11 §4.1.
- G: Confidentiality and security obligations survive for as long as the vendor holds any Signatry data.
- Y: Survival for a fixed period that's shorter than retention.
- R: No survival clause.

## AI — Artificial intelligence and technology (IT14)

**AI-01 No training on Signatry data.** Basis: IT14 Policy 3; Tier 3 definition.
- G: Expressly prohibits training, fine-tuning, or improving models with Signatry data, prompts, or outputs, and requires opting out of the AI provider's training.
- Y: Silent, and the vendor is known or likely to use AI.
- R: The vendor reserves a right to use data or "usage data" to train or improve models.

**AI-02 AI and technology tool disclosure.** Basis: IT14 Policy 5; IT10 §4.2.
- G: The vendor discloses on request the AI and third-party tools that touch Signatry data, and uses no consumer or personal-account AI tools.
- Y: The contract mentions third-party software without disclosure.
- R: "You acknowledge vendors may access your data," with no controls.

**AI-03 Human review and accountability.** Basis: IT14 Policies 1, 7, and 8.
- G: The vendor's qualified personnel review AI-assisted work, and the vendor stays fully responsible.
- Y: Silent.
- R: The vendor disclaims responsibility for AI output.

**AI-04 Technology providers treated as subprocessors.** Basis: IT14 Tier 3 definition; IT10.
- G: Any tool or platform that hosts or processes Signatry data is covered by the same security, confidentiality, and incident terms.
- Y: Unclear.
- R: Expressly excluded.

**AI-05 Unilateral changes to terms.** Basis: IT14 Policy 5 and §5.4 (re-review when terms of service change).
- G: Material changes need written agreement or advance notice with a right to terminate.
- Y: Advance notice only.
- R: "We may change these terms at any time," with continued use counting as acceptance.

## LR — Liability (data-related only; route the rest to counsel)

**LR-01 Liability carve-out for a data breach.** Basis: IT10 §5.1.6.
- G: Confidentiality and security breaches are uncapped or super-capped (at least 3× fees, or a fixed amount suited to the data volume).
- Y: The general cap applies but is a reasonable size.
- R: Capped at fees paid, or under a low fixed amount.

**LR-02 Breach costs counted as direct damages.** Basis: Privacy Notice PN-08.
- G: Notification and remediation costs are expressly direct damages.
- Y: Silent.
- R: Expressly excluded.

**LR-03 Claims deadline carve-out.** Basis: IT10 §5.1.6.
- G: Shortened claims deadlines don't apply to confidentiality or security claims.
- Y: A shortened deadline applies, but is at least 2 years from discovery.
- R: A shortened deadline under 2 years applies to security claims.

## NDA — Standalone NDAs

**NDA-01 Mutuality and definitions.**
- G: Mutual, with a definition that covers donor, constituent, and security information.
- Y: One-way in the counterparty's favor.
- R: Excludes oral or unmarked disclosures of donor data.

**NDA-02 Term.**
- G: At least 3 years after disclosure, and indefinite for trade secrets and personal data.
- Y: 1–3 years.
- R: Under 1 year.

**NDA-03 Residuals clause.**
- G: None.
- R: A residuals clause allows use of retained information.

**NDA-04 Return or destruction.** Applies the RT-01 criteria.

## PT — Partner and nonprofit data-sharing

**PT-01 Onward-sharing ban.** Basis: Privacy Notice PN-02 and PN-03.
- G: The partner may not sell, rent, or share donor or constituent data with third parties.
- R: Onward sharing is allowed.

**PT-02 Donor preferences.** Basis: Privacy Notice PN-03, PN-05, and PN-06.
- G: The partner honors donor anonymity, communication preferences, and opt-outs that The Signatry passes on.
- Y: Silent.

**PT-03 Use consistent with the Privacy Notice.**
- G: Uses are limited to those described in the Privacy Notice, or consented to.
- R: Uses not covered by the Notice, and without consent.

**PT-04 Reciprocal security and incident terms.** Applies the DP-03 and IR-01 criteria to the partner.

## UC — Uncatalogued findings (all contract types)

Not a rule. A `UC-nn` finding records a clause that affects data protection, security, vendor risk, incident response, retention, or AI use when no rule above covers it. Number them `UC-01`, `UC-02`, and so on within each report.

When to use it:
- Use it only when no rule's G/Y/R criteria describe the clause. If a rule partly fits, rate the rule and add a UC finding only for what the rule's criteria leave out. Don't stretch a rule's criteria to make a clause fit.
- The clause has to be in the contract. A UC finding needs a verbatim `quote`. Something the contract leaves out is never a UC finding, because rating a missing term against a requirement that isn't in the catalog would mean inventing a requirement.

What to record: `title` (a short label for the issue), `section`, `quote`, `issue`, `recommendation`, and `policy_basis`. `clause_ref` is optional, since the clause library usually has nothing for these. Describe the change you're asking for in plain words instead.

Policy basis:
- Cite a specific section, such as "IT10 §5.1.6," "IT14 Policy 6," or "PN-08." Cite only a section you have read, either a Basis line in this catalog or the source policy on SharePoint.
- If you can't point to a section, write exactly "Basis to confirm." The report then flags the finding for the CIO to check.

Status:
- **Y**: the clause weakens or works against a policy objective, or the basis is "Basis to confirm."
- **R**: only when the clause directly conflicts with the specific section you cite.
- Never G or N/A. Clauses that are fine don't get recorded.
