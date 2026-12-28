# FDR Verification Process (Portal Workflow)

The FDR verification workflow runs these steps in order:
1. Load FDR and verification context
2. Retrieve and integrity-check document
3. Extract document fields (OCR)
4. Validate declarations and extracted fields
5. Detect declaration and evidence discrepancies
6. Query configured demo-bank gateway
7. Evaluate deterministic verification policy
8. Persist verification evidence and history
9. Route case for correction or official review

Outcomes:
- Correction required: the institution must upload a corrected FDR document.
- AICTE Official review: an AICTE official reviews the case before a decision.
- Readiness for renewal: after acceptance, the FDR stays active and is monitored for its maturity date.
