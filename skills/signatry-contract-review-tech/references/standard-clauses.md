# Standard Clause Library

Starting-point language for each rule. Reports cite these by ID only. The reviewer adapts the wording to the contract's defined terms and numbering. Bracketed text is a variable or option. "Vendor" stands for the counterparty's defined name, and "Client" for the Signatry entity.

Status: **DRAFT v0.1. Requires Legal review before external use.** None of this language has been approved by counsel yet. Update the status line once Legal signs off.

---

## Vendor risk

**SC-VR-02 Security attestation**
> Before the effective date and every year after, Vendor will provide Client with its most recent SOC 2 Type 2 report (or ISO/IEC 27001 certificate and Statement of Applicability) covering the systems used to perform the services. If Vendor has no such report, Vendor will complete Client's vendor security questionnaire and provide the supporting evidence Client reasonably requests. Vendor will promptly tell Client of any qualified opinion, material exception, or lapse in certification.

**SC-VR-03 Audit and inspection**
> Once a year, and after any Security Incident, Client or its independent auditor may, on [30] days' written notice, review Vendor's security policies, recent penetration test and vulnerability scan summaries, independent audit reports, and business continuity and disaster recovery plans relevant to the services. Vendor will reasonably cooperate, and Client will keep the materials confidential.

**SC-VR-04 Risk reporting**
> Vendor will report to Client [quarterly] on any unauthorized access to systems, compromise or loss of integrity of Client data, inability to transmit or process Client data, and material exceptions to its security controls affecting the services, together with the corrective actions taken.

**SC-VR-05 Security program**
> Vendor maintains, and will maintain for the term, a written information security program describing its administrative, technical, and physical controls. That program is summarized in [Exhibit X / Vendor's most recent SOC 2 report] and is incorporated by reference. Vendor will not materially reduce those controls during the term.

**SC-VR-06 Security remedies**
> Vendor's failure to comply with [Security Section] is a material breach. Client may terminate the affected SOW or this Agreement on written notice without penalty, and is entitled to a pro-rata refund of prepaid fees, in addition to any other remedy.

**SC-VR-07 Service levels**
> Vendor will make the services available at least 99.5% of the time during Client's business hours (Monday–Friday, 8:00 a.m.–5:00 p.m. Central). Vendor will acknowledge, update, and resolve reported defects according to the severity table in Exhibit [X], which follows Client's P0–P4 scale. Every month, Vendor will provide an SLA compliance report and the supporting ticket detail.

**SC-VR-08 Policy compliance**
> In performing the services, Vendor will comply with the security requirements in this Agreement and with Client's information security requirements provided to Vendor in writing, to the extent they apply to Vendor's access to Client systems or data.

**SC-VR-09 Security contacts**
> Security-related notices to Client must go to tech@thesignatry.com and to Client's notice address. Vendor's security contact is [name / role / email], and Vendor will keep this information current.

**SC-VR-10 Security exit right**
> If Vendor fails Client's annual vendor security review and doesn't fix the identified deficiencies within [60] days of written notice, Client may terminate this Agreement or the affected SOW without penalty.

## Data protection

**SC-DP-01 Data ownership**
> As between the parties, Client owns all data, information, and materials provided by or on behalf of Client, or derived from them ("Client Data"). Vendor gets no rights in Client Data other than a limited, non-exclusive right to use it solely to perform the services. Vendor's working papers may contain Client Data, and that Client Data stays subject to this Agreement for as long as Vendor keeps it.

**SC-DP-02 Confidential Information definition and care**
> "Client Confidential Information" includes, without limitation, personally identifiable information, donor and grant data, giving history, fund and account information, nonpublic personal financial information, and Client's business, financial, and security information. Vendor will protect Client Confidential Information with at least the degree of care it uses for its own similar information, and never less than reasonable care.

**SC-DP-03 Technical safeguards**
> Vendor will maintain administrative, technical, and physical safeguards consistent with recognized industry standards. At a minimum, these include encryption of Client Data in transit and at rest; access limited to personnel with a need to know; multi-factor authentication for access to systems holding Client Data; timely security patching; current anti-malware protection; and security logging retained for at least one year.

**SC-DP-04 Restricted data**
> Client will not provide, and Vendor will not request, Social Security numbers, government-issued identifiers, payment card data, bank or investment account numbers, health information, or privileged communications unless the applicable SOW requires them for the services. Any such data will be transferred only through the secure channel in section [X], limited to the minimum necessary, accessed only by named Vendor personnel, and, for payment card data, processed only in PCI-DSS-compliant systems.

**SC-DP-05 Purpose limitation**
> Vendor will process Client Data only to perform the services and on Client's documented instructions, and for no other purpose.

**SC-DP-06 No secondary use**
> Vendor will not use Client Data for benchmarking, analytics, product improvement, marketing, or any purpose other than performing the services, and will not sell, rent, or license Client Data. [Optional: With Client's separate written opt-in consent, Vendor may include Client Data in aggregate statistics only if (a) the data is anonymized so that neither Client, its donors, nor any individual or nonprofit can reasonably be re-identified, including in combination with other data; (b) Vendor does not attempt re-identification; and (c) Client may withdraw consent at any time.]

**SC-DP-07 Secure transmission**
> The parties will exchange Client Confidential Information only through encrypted, access-controlled channels that Vendor provides or Client designates (for example, Vendor's secure client portal or Client's secure file sharing site), and not by fax or unencrypted email. Vendor's portal and any application Vendor uses to receive Client Data are subject to [Security Section]. Client is not required to redact information that the services reasonably require.

**SC-DP-08 Subprocessors**
> Vendor will bind each subcontractor, affiliate, and third-party service or software provider that hosts, processes, or can access Client Data ("Subprocessor") to written obligations at least as protective as this Agreement. Vendor remains fully liable for each Subprocessor. Vendor will provide its current Subprocessor list on request, and will notify Client at least [30] days before adding a Subprocessor that will process Client Confidential Information. Client may object on reasonable security grounds.

**SC-DP-09 Data location**
> Vendor will store and process Client Data only in the United States unless Client gives prior written consent.

**SC-DP-10 Compelled disclosure**
> If Vendor receives a subpoena, court order, or other legal demand for Client Data, Vendor will, where legally permitted, notify Client promptly and before disclosing, cooperate with Client's efforts to obtain a protective order, and disclose only the portion legally required.

**SC-DP-11 Individual rights**
> Vendor will help Client respond to requests from individuals to access, correct, delete, or obtain a copy of their personal information, within [10] business days of Client's request.

## Incident response

**SC-IR-01 Incident notice**
> Vendor will notify Client at tech@thesignatry.com without undue delay, and in any event within 72 hours, after becoming aware of any actual or reasonably suspected Security Incident. "Security Incident" means unauthorized access to, or acquisition, use, disclosure, alteration, loss, or destruction of, Client Data; malicious code affecting Client Data or materials provided to Client; or an event that materially impairs Vendor's ability to process Client Data. It includes incidents at any Subprocessor or technology provider.

**SC-IR-03 Investigation and root-cause analysis**
> Vendor will promptly investigate, contain, and fix each Security Incident; cooperate with Client's reasonable requests; keep Client informed of material developments; and, within [30] days of containment, deliver a written root-cause analysis describing the cause, the data affected, and the corrective actions.

**SC-IR-04 Incident costs**
> To the extent a Security Incident is caused by Vendor or its Subprocessors, Vendor will reimburse Client's reasonable costs of investigation, legally required or reasonably appropriate notification, credit monitoring, call-center support, and remediation, and any resulting regulatory fines or penalties. These costs are direct damages.

## Retention and termination

**SC-RT-01 Return or destruction**
> Within [30] days after termination or Client's earlier request, Vendor will return Client Data in a commonly used format and then securely destroy all remaining copies, using methods consistent with NIST SP 800-88, and will certify the destruction in writing. If law or professional standards require Vendor to keep certain records, Vendor will tell Client what it is keeping and the retention period. Those records remain subject to this Agreement until they are destroyed, which must happen promptly when the required period ends.

**SC-RT-03 Access termination**
> When this Agreement or a SOW ends, Vendor will immediately stop all access to Client's systems and return any credentials, devices, or tokens Client issued.

**SC-RT-04 Survival**
> The confidentiality, security, incident, and data return and destruction obligations survive termination for as long as Vendor or any Subprocessor holds any Client Data.

## AI and technology

**SC-AI-01 No model training**
> Vendor will not use, or allow any third party to use, Client Data, or any prompt, input, or output derived from it, to train, fine-tune, or otherwise improve any artificial intelligence or machine learning model. Vendor will disable or contractually opt out of any such use by its AI tool providers, and will limit their retention of Client Data to what is needed to generate the output.

**SC-AI-02 Tool disclosure**
> Vendor will keep a current list of the AI tools and third-party technology providers that host, process, or can access Client Confidential Information, with the categories of data each handles, and will give it to Client within [10] business days of a written request. Vendor will not use consumer or personal-account AI tools with Client Data.

**SC-AI-03 Accountability for AI output**
> Vendor is fully responsible for its use of AI tools and their output. Qualified Vendor personnel will review and approve all AI-assisted work before it is delivered to Client or relied on in the services. Vendor's obligations, professional standards, and liability apply to AI-assisted work as if Vendor personnel had done it without AI assistance.

**SC-AI-04 Technology providers as subprocessors**
> Any technology provider, including any AI tool, that hosts, processes, or can access Client Confidential Information is a Subprocessor under section [DP-08 equivalent] and is covered by [Security Section] and [Incident Section]. Client's acknowledgment that such providers may access Client Data does not authorize any use or disclosure beyond what is necessary to perform the services.

**SC-AI-05 Changes to terms**
> Vendor may not change these terms in any way that reduces the protection of Client Data without Client's written agreement. For other changes, Vendor will give at least [30] days' written notice, and Client may terminate without penalty before the change takes effect.

## Liability (data-related)

**SC-LR-01 Breach carve-out from the cap**
> The limitations of liability in section [X] do not apply to a party's breach of its confidentiality, data protection, or security obligations, including breaches by Vendor's Subprocessors. [Alternative super-cap: Vendor's liability for those breaches will not exceed the greater of [3]× the fees paid or payable in the 12 months before the claim and $[amount].]

**SC-LR-02 Breach costs counted as direct damages**
> The costs described in [SC-IR-04 equivalent] are direct damages and are not excluded as indirect or consequential damages.

**SC-LR-03 Claims deadline carve-out**
> Any contractual shortening of the time to bring a claim does not apply to claims arising from breach of confidentiality, data protection, or security obligations.

## NDA and partner

**SC-NDA-01 Use ITM05.** Recommend replacing the counterparty's paper with The Signatry's Technology MNDA template (ITM05) when three or more NDA rules are Yellow or Red.

**SC-NDA-03 No residuals**
> Nothing in this Agreement grants either party any right to use Confidential Information retained in the unaided memory of its personnel.

**SC-PT-01 No onward sharing**
> Partner will not sell, rent, license, or disclose donor or constituent information received from The Signatry to any third party, and will use it only for [purpose].

**SC-PT-02 Donor preferences**
> Partner will honor donor anonymity requests, communication preferences, and opt-outs that The Signatry passes on, and will not contact donors identified as anonymous.
