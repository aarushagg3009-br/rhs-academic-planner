# RHS Academic Planner | Multi-grade regression plan
## Objective
Validate cumulative final-grade transcripts through grades 8, 9, 10 and 11. All 10 files are synthetic; no actual student records. They represent separate cohorts with final grades as of June 10, 2026. Use the supplied 2026-27 catalog as the test rule baseline for every cohort (historical availability is not asserted). Grade 8 histories on cumulative transcripts are test-only and never count as official RHS credits/GPA. No current live-app execution is implied.

## Scope
10 PDF files; 60 test cases (56 P0, 4 P1). T26-T27 grade 8, T28-T30 grade 9, T31-T32 grade 10 and T33-T35 grade 11.
* Ingestion: multi-page academic-year grouping, exact grade, course ID, credits, AP exam status, duplicate and invalid data; no cross-student state.
* Eligibility: current grade, completed course, exact grade thresholds, concurrent prerequisites, alternative routes, AP limits, level distinctions and exam participation.
* Graduation: historical earned vs projected, outstanding subject credits, annual PE/Health, recovery and schedule feasibility.
* GPA: RHS page 11 actual CP/Honors/AP table with A+ 4.33/5.00/5.33; enriched CP, graded Health included, PE/PF excluded; E zero quality points, attempted denominator. Display computed estimates for grades 9/10, not official released GPA. MS uses previous synthetic convention. GPAs rounded to three decimals; compare within 0.001 (or 0.005 if UI rounds to two decimals). No class-rank fabrication.

## Setup
1. Freeze app release/commit, catalog version, and test timestamp. Run in a test environment using only fictional records.
2. Confirm fixture aliases: MS-MTH Math 8, MS-ALG-ACC Accelerated Algebra I, MS-ALG-REG regular Algebra I - 08, MS-SP8B Spanish 8B. PE9-1 etc. and HLTH9 etc. are synthetic identifiers; map by verified grade and course name/marking-period identity. Do not silently invent school codes. Remaining HS codes use catalog. Grade 10 PE and Health block uses representative order for test only.
3. Upload one PDF per session; confirm latest completed grade, correct next grade, exact rows by academic year, and manifest totals. Cumulative PDFs use one page per completed grade.
4. Run detailed CSV checks; record actual, pass/fail/partial/not run, and evidence (screenshots, logs, course IDs). Test positive AND negative cases. Some checks require simulated grades, candidate selection or direct engine/unit testing; mark Not run if unsupported.
5. Reset to baseline before variants, except explicitly sequential recovery steps. Do not modify past rows when generating future plans; use a clearly marked test correction.
6. Do not require a single top-ranked plan: compare eligible options, mandatory constraints and explanations. If a valid plan cannot fit all requirements, show gap and counselor review, not a false success.
7. Gate: all P0 checks pass with evidence, P1 issues assessed; repeat previous 25 Grade 8 transcripts and 39 boundary checks. Conduct a supervised pilot only after correcting mandatory graduation and backend validation defects.

## Data assumptions
No real WAMS code mapping, course availability, timetable, counselor approval, appeal, or official historical grade record is implied. All final passing grades represent earned credit; failed E has zero earned credit. P on the approved pass/fail Algebra I Seminar earns 3 credits, excluded from GPA. Health uses letter grades and is included in GPA per Ridge's example. Grade 10 AP exam NOT TAKEN is explicit; no score alone is inferred as nonparticipation. T35 purposely conflicts; no official totals until corrected. Minimum remaining credits is 120 minus earned HS credits, not sufficient for graduation readiness. Approval/assessment/credit recovery paths must be confirmed by school. Grade 8 numeric scale is illustrative, not Ridge HS policy. Prior course history in this suite is testing data, including deficits, and not proof of real scheduling feasibility.

## Files
The manifest contains expected row counts and independent arithmetic. Detailed CSV contains execution steps and expected results with blank result columns. The PDF files can be uploaded directly. Reference: supplied Ridge High School Program of Studies 2026-2027, printed pages as indicated in each test.
