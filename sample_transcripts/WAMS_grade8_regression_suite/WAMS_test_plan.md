# WAMS Grade 8 multi-year transcript regression suite

## Scope
Six synthetic academic histories; no student personal data, no official layout claim. Each covers grades 6, 7 and 8. WAMS 2026-27 catalog is applied consistently even to synthetic prior school years. The source for math eligibility is Ridge Program of Studies 2026-27, pp. 33-34; WAMS math progression pp. 10-11. Any subsequent official policy update overrides test expectations. Use the live planner only for actual parser tests; manual or QA mode should not call Claude. PDF extraction IS expected to call the parser/Claude. Do not use real student files in a third-party API without appropriate permission and redaction.

## Run order
1. Open a fresh planner session before each transcript. Select Grade 8 if prompted. For completed profiles indicate completion if available.
2. Upload each PDF. Compare the review rows with the Grade 8 page (or expected_rows.json). Confirm exclusion of earlier years, correct grade-level metadata and no dropped rows.
3. Generate the plan, inspect eligibility and displayed prerequisite thresholds. Test as conditional when only interim results exist.
4. Execute manual entry variants and boundary mutations in WAMS_test_cases.csv. Restore grades between variants; test single-field changes.
5. Record Actual Result, Status (Pass/Fail/Blocked), and Defect ID in the CSV. Capture screenshots with no personal data. Any silent drop, incorrect grade, misclassification, or false verified eligibility is a P1 failure.
6. Rerun the earlier Grade 9-11 regression suite. Repeat critical tests on mobile.
7. No P1 open defects before expanding Grade 8 family pilot.

## Interpreting expected rows
expected_rows.json lists source Grade 8 rows (not the existing app's QA fixture schema). In WAMS-06, one exact duplicate should be deduplicated; one unknown course must be visibly unresolved. Blank values mean no grade posted, not a failing grade. Grade 8 second-semester planned elective may be shown separately rather than as in-progress; it must not be graded or silently confused with a completed course. Some schools vary in layout; the PDF format is illustrative, not exact Genesis. All earlier year courses are distractors and excluded even if they are higher grades.

## Primary boundary rules (RHS 2026-27)
- 3020 Algebra I: no prerequisite; standard from Math 08.
- 3040 CP Geometry: regular Grade 8 Algebra I final C+ or higher; C or lower repeats Algebra I.
- 3045 Enriched Geometry: regular Grade 8 Algebra I B- or higher OR Accelerated Algebra I C or higher.
- 304H Honors Geometry: regular Grade 8 Algebra I A or higher OR Accelerated Algebra I B- or higher; grade 9.
- 306H Honors Algebra II: Grade 8 Geometry B- or higher (other independent qualifying routes exist).
- For in-progress profiles these criteria indicate projected eligibility only. Do not convert MP1 into a final grade.
