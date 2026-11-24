# Contract Type Profiles

Use these to decide which rules to evaluate. **●** means always evaluate. **◐** means evaluate when the condition in the notes is met; otherwise mark N/A with a reason. **–** means skip and leave it out of the scorecard.

| Rule | Vendor MSA/SOW | SaaS terms / order form | DPA | NDA | Partner / nonprofit data-sharing |
|---|---|---|---|---|---|
| VR-01 Confidentiality | ● | ● | ● | ● | ● |
| VR-02 Attestation | ◐ Major | ● | ◐ | – | ◐ |
| VR-03 Audit right | ◐ Major | ● | ● | – | ◐ |
| VR-04 Risk reporting | ◐ Major | ◐ Major | ◐ | – | – |
| VR-05 Security plan | ◐ Major | ● | ● | – | – |
| VR-06 Sanctions | ● | ● | ● | – | ◐ |
| VR-07 SLA | ◐ hosted | ● | – | – | – |
| VR-08 Policy compliance | ● | ● | ● | – | ● |
| VR-09 Security contacts | ● | ● | ● | – | ● |
| VR-10 Term and exit | ● | ● | – | – | ● |
| DP-01 Ownership | ● | ● | ● | ◐ | ● |
| DP-02 Definition and care | ● | ● | ● | ● | ● |
| DP-03 Safeguards | ● | ● | ● | ◐ | ● |
| DP-04 Restricted data | ● | ● | ● | ● | ● |
| DP-05 Purpose limitation | ● | ● | ● | ● | ● |
| DP-06 Secondary use | ● | ● | ● | ◐ | ● |
| DP-07 Secure transmission | ● | ◐ | ● | ◐ | ● |
| DP-08 Subprocessors | ● | ● | ● | ◐ | ● |
| DP-09 Location | ◐ PII | ● | ● | – | ◐ |
| DP-10 Compelled disclosure | ● | ● | ● | ● | ● |
| DP-11 Individual rights | ◐ PII | ◐ PII | ● | – | ◐ PII |
| IR-01 to IR-04 Incident | ● | ● | ● | ◐ IR-01 only | ● |
| RT-01 Return or destroy | ● | ● | ● | ● (as NDA-04) | ● |
| RT-02 Retention | ● | ● | ● | – | ● |
| RT-03 Access termination | ◐ system access | ● | – | – | ◐ |
| RT-04 Survival | ● | ● | ● | ● | ● |
| AI-01 to AI-04 | ● | ● | ● | ◐ AI-01 | ● |
| AI-05 Unilateral changes | ◐ | ● | ● | – | – |
| LR-01 to LR-03 | ● | ● | ◐ | – | ◐ |
| NDA-01 to NDA-03 | – | – | – | ● | – |
| PT-01 to PT-04 | – | – | – | – | ● |
| UC sweep (step 4b) | ● | ● | ● | ● | ● |

## Profile notes

- **Vendor MSA/SOW.** Read the MSA and every SOW you're given together. If a SOW isn't provided, rate topics that usually live there (SLA, security requirements per IT10 §5.1.4) as Yellow, with the issue "Confirm in SOW."
- **SaaS terms / order form.** Click-through terms often include unilateral-change clauses (AI-05), "usage data" or "aggregate data" rights (DP-06, AI-01), and liability capped at 12 months of fees (LR-01). Look for these first. Check whether a separate DPA or security addendum is linked, and ask the user for it.
- **DPA.** Review it as a standalone document, but say in the report that it governs alongside the main agreement, and flag any conflict-of-terms clause that lets the main agreement prevail on data protection.
- **NDA.** The Signatry has a technology MNDA template, ITM05. If the counterparty's paper falls short on several NDA rules, recommend using ITM05.
- **Partner / nonprofit data-sharing.** The Privacy Notice is the main benchmark. Donor data passed to a partner must stay within the uses the Notice describes, or the donor must consent.
- **Major System or Major Service.** If yes, VR-02 through VR-05 move from ◐ to ●, and you should remind the user to update ITR01, ITR05, or the IT10 appendix after signing.
