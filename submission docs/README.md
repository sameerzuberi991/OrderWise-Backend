# Submission documents (FYP-I)

Built on the official FYP-I templates (SRS, SDS, Final Report). Every template
section is kept; the instruction and example boxes are removed, as the
templates require before submission.

| File | What |
|---|---|
| `FYP-I_SRS_OrderWise_v1.2.docx` | Software Requirements Specification: 38 functional and 19 non-functional requirements, 13 use cases, acceptance criteria, traceability matrix |
| `FYP-I_SDS_OrderWise_v1.2.docx` | Software Design Specification: architecture, deployment, ER diagram and full data dictionary for all 14 tables (from the real schema), class, DFD, sequence, state and activity diagrams, API reference, security design |
| `FYP-I_Final_Report_OrderWise_v1.2.docx` | FYP-I report, including the literature review (Chapter 2) |
| `diagrams/` | Sources of every figure (Graphviz `.dot`, `charts.py`, `er.py`) and their PNGs, plus the screenshot composites. Re-render a `.dot` with `dot -Tpng -Gdpi=200 x.dot -o x.png`; regenerate `er.dot` from the models with `.venv/bin/python "submission docs/diagrams/er.py"` from the backend root |

## Status: version 1.2, 4 Dec 2026

Version 1.0 (29 Nov, Sameer) followed the team's shared decisions
(`docs/shared-decisions.md`). Version 1.1 (1 Dec, Unaiza) completed the agent and
NLU parts. Version 1.2 (4 Dec) describes the whole built system; each document's
*Document History* table lists what changed. Earlier versions are in the git history.

- **Complete, written from the implemented system:** the shared platform, the
  retailer and distributor web apps, khata, insights and invoice reconciliation
  (Sameer); the chat agent and NLU (Unaiza); the core engine v1 (Faizan: pricing,
  offers and near misses, the price floor and its property tests, reorder
  prediction and 09:00 reminders, template and Groq-worded explanations with the
  grounding check, decision traces and the trace explorer). Test counts are
  840 passed, 2 skipped.
- **Channel change (1 Dec 2026):** Meta's business verification blocked the
  WhatsApp Cloud API, so ordering moved into the app's own chat (REST + WebSocket,
  Redis Pub/Sub). The documents now describe the chat; the change is recorded in
  the SRS open issues, the SDS risks and the report's §6.1 and §7.3.
  **Still to do:** get the supervisor's sign-off on the change (SRS open issue 2).
- **Figures** were redrawn in one style and the screenshots retaken from the
  running app on freshly seeded data.
- **Yellow highlights** mark facts only the team can supply: full project title,
  project code, supervisor and co-supervisor names, surnames and student IDs,
  submission date, acknowledgements, the committee's minimum number of papers,
  monthly cost figures (only if required), OCR accuracy on real invoice photos,
  and the supervisor meeting log. Search for highlighted text before submitting.

## Before submitting

1. Fill every yellow highlight and remove the highlighting.
2. In Word, update all fields (Ctrl+A, then F9) so the tables of contents and page
   numbers are current. Word offers to do this when the file opens.
3. Add a row to each document's *Document History* table for every revision.

Every reference has been checked against its publisher (IEEE, ACL Anthology, ACM,
Springer, NeurIPS) and is cited in the text in IEEE order of first citation.
