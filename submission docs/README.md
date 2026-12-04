# Submission documents (FYP-I)

Built on the official FYP-I templates (SRS, SDS, Final Report). Every template
section is kept; the instruction and example boxes are removed, as the
templates require before submission.

| File | What |
|---|---|
| `FYP-I_SRS_OrderWise_v1.1.docx` | Software Requirements Specification: 38 functional and 19 non-functional requirements, 13 use cases, acceptance criteria, traceability matrix |
| `FYP-I_SDS_OrderWise_v1.1.docx` | Software Design Specification: architecture, deployment, ER diagram and full data dictionary for all 13 tables (from the real schema), class, DFD, sequence, state and activity diagrams, API reference, security design |
| `FYP-I_Final_Report_OrderWise_v1.1.docx` | FYP-I report, including the literature review (Chapter 2) |

## Status: draft 1.1, 1 Dec 2026

Version 1.0 (29 Nov, Sameer) was built after the team accepted every proposed
decision (see `docs/shared-decisions.md`). Version 1.1 (1 Dec, Unaiza) completes
the WhatsApp agent and NLU parts from the built system; each document's
*Document History* table lists what changed. Version 1.0 is in the git history.

- **Complete:** everything about the shared platform, the retailer and distributor
  web apps, the khata and invoice reconciliation (Sameer), and the WhatsApp agent
  and NLU (Unaiza: SRS FR-004–FR-012, UC-RET-01 and their statuses; SDS §5.4,
  Figure 8 redrawn as built, components, API, security, traceability; report §6.1,
  §6.2 *Language understanding*, §8.1), written from the implemented system.
- **Drafted from the team plans, to be completed by their owner:** the core engine
  (Faizan: SRS FR-013–FR-018 and FR-035, UC-SYS-01 and UC-DIS-04; SDS §5.4;
  report §6.1 and the highlighted sentence in §8.1).
- **Channel change (1 Dec 2026):** these documents describe ordering over
  WhatsApp. On 1 Dec the channel became the OrderWise app's own chat. Agree the
  change with the supervisor before updating the SRS, SDS and report (title,
  objectives, FR-005/FR-011, UC-RET-01, SDS §5.4 and Figure 8 all name WhatsApp).
- **Still to add (Unaiza):** a screenshot of a WhatsApp conversation or the
  simulator in report §6.1 (highlighted). Figure 5 in the SDS (class diagram)
  shows only the sender for the agent; its modules are in the table beside it.
- **Yellow highlights** mark facts only the team can supply: full project title,
  project code, supervisor and co-supervisor names, surnames and student IDs,
  submission date, the committee's minimum number of papers, and the partner
  progress notes. Search for highlighted text before submitting.

## Before submitting

1. Fill every yellow highlight and remove the highlighting.
2. Update the requirement **Status** column (SRS §9) and the report's §6 as work lands.
3. In Word, update all fields (Ctrl+A, then F9) so the tables of contents and page
   numbers are current. Word offers to do this when the file opens.
4. Add a row to each document's *Document History* table for every revision.

Every reference has been checked against its publisher (IEEE, ACL Anthology, ACM,
Springer, NeurIPS) and is cited in the text in IEEE order of first citation.
