# RHS Academic Planner: Tiered catalog integration

**Source:** RHS Program of Studies 2026–2027 (72-page supplied PDF), previous RHS_catalog_gap_candidates.csv, and rhs-academic-planner-review(6).
**Goal:** Complete the published coded-course inventory without attempting to automate every elective prerequisite.

## Start here (small context)

Use Claude Code Sonnet in standard context. Start a fresh session. Extract this package at project root (or into a catalog_patch directory) and ask Claude to read this Markdown guide and run the validator. **Do not ask it to read the POS PDF or the entire JSON in the conversation.** Use Python to inspect summary and individual records by code.

```bash
python catalog_patch/validate_catalog_overlay.py .
python -c 'import json; d=json.load(open("catalog_patch/RHS_catalog_classification_2026-2027.json")); print(json.dumps(d["summary"],indent=2))'
```

The JSON is a **data overlay**, not a drop-in replacement for RHS_POS_2026-2027_rules.json. The legacy schema and evaluator do not understand null prereqs, unverified grade ranges, new record types or recommendation modes. Implement handling first. Do not append the unprocessed JSON to the live rules file. Do not alter WAMS, change core prerequisites wholesale, or reread the Program of Studies.

### Inventory reconciliation

- 134 existing planner records: 130 official description codes plus 4 synthetic annual PE/Health course records.
- 75 new primary/semester/program records and 18 published ensemble credit-option records.
- 227 records total; 223 official coded records (including section and credit-option codes), not 223 distinct course titles.
- Prior gap audit: 66 candidates; nine Italian codes already present, remaining 57 still absent and now included; 18 additional primary/semester/program codes not in that candidate audit and 18 variants.
- Target classification: 109 full, 64 partial, 54 catalog-only. A tier is the target automation scope, **not a certification of existing rules**. Preserve every existing executable rule unchanged in this integration.
- 16 existing records have targeted review flags. Some are informational (e.g. school placement or grade-8 completion), not necessarily defects.

## Merge contract

Read the overlay with standard Python JSON. Merge by exact string code (preserve leading zeros). Fail on duplicate codes, conflicting new records or unexpected baseline changes; verify target baseline code set, preserve subsequent P0 code fixes and all existing rule trees. The baseline file SHA-256 is provided for traceability; do not overwrite newly changed rules. Do not modify source files in place without backup.

1. For existing_course_updates, attach its metadata fields to the corresponding existing course. Keep the course's existing prerequisites, level, credits, grade_levels, duration, and constraints unchanged. The source evidence and review_flags are for traceability. Existing courses use preserve_existing mode unless marked placement_only (support classes); any change to their current selection behavior must be reviewed separately.
2. Add new_courses and credit_variants to the **same** master catalog by code. For variants construct display name from the existing/new parent name and course_name_suffix. Retain the parent relationship and all metadata.
3. Complete schema adaptation: permit documented grade_levels=null, prerequisites=null, level=null (specifically CP/AP unresolved), credit values 0/1.5/2/2.5/3/4/5/6/7 as needed; summer duration; Student Support department; pass_fail grading; overlay metadata and variants. Keep strict validation for user inputs and unrecognized codes. Do not loosen arbitrary credit override limits. A verified catalog credit value is the authority.
4. Keep unknown distinct from none. The current evaluator defaults missing nodes to none and can accidentally grant eligibility. A null prerequisite tree means not automated; do not feed it to the legacy evaluator unchecked. Explicit {"type":"none"} means the source says no prerequisite; only verified normal-course records may use that interpretation. Unknown grade ranges must not masquerade as officially unrestricted. Unknown CP/AP mode requires selection/counselor confirmation before projecting GPA/AP load; do not assume AP.
5. Preserve the existing /courses contract and extend it with validation_tier, recommendation_mode, source details and eligibility status. Manual transcript search must include *all* recognized codes, not just core recommendations. Because current /courses emits only a subset of attributes, update this serializer. Use exact course codes first for PDF parsing; do not force fuzzy matches to special/variant codes. Keep privacy and no API calls in automated tests.
6. Update the recommendation and lock validators. **Do not auto-fill catalog-only, partial unverified or placement-only courses.** Existing preserve_existing behavior should remain stable; do not accidentally empty existing elective slots. New electives can occupy either elective slot, regardless of department. Existing core courses retain their slot behavior; new world-language pathways may use the world_language slot. Support, senior programs and summer offerings must not be squeezed into ordinary elective slots. Placement-only can be found in transcript entry and course-information search but cannot be newly auto-selected or picked as ordinary electives.
7. For elective plans, use the existing lock shape where possible, validate grade range if known and known prerequisites; retain review-required locks across regeneration. Counts are provisional until confirmation; never let review-required projections turn a graduation requirement green as if completed. Already earned transcript credits for valid recognized courses must remain correct regardless of prerequisite automation.
8. Frontend eligibility status: eligible (modeled rules passed), conditional (current/in-progress dependency), not eligible (known blocker), review required (known rules passed but more review/metadata pending), catalog course (not assessed). Show published prerequisite summary, source page, and “Prerequisite grade not verified” when appropriate. Do not display “No minimum prerequisite grade” for missing rule metadata.

## Core priorities (small targeted rule work)

10 new world-language grade-gate trees are supplied: 4146/4148, 4340/4350, 4450/4460, 4930/493H, 4940/494H. A/B culture classes rotate; 2026–27 is A-year per PDF p38 (including Latin A/B visually verified in pathway chart). CP/Honors crossovers into next CP level follow the chart; text in description can mention only the level name. Placement test/approval is separate. For new language sequences, if grade level is not explicitly given, general grades 9–12 can be used as an **inferred** evaluation/planning range, with prerequisite gating; do not claim official grade availability. Confirm exact actual schedule with counselor. Current evaluator only warns about rotation parity: implement school-year-aware availability for new/old rotating courses before recommending. Use actual plan's school-year start (not student's grade or machine calendar year), and if unknown flag availability for review. 2026 A, 2027 B. Honor same-language consecutive-year graduation check.

Heritage Speaker Spanish I/II (4412H, 4422H) is placement-only: supervisor approval and placement assessment, plus follow-on placement assessment at the end of II. Do not infer ordinary Spanish placement after Heritage II. Algebra II Seminar 3034 is staff-placed pass/fail support, excluded GPA; do not put in core math slot. Summer R6102 is a 2.5-credit RHS financial literacy offering for grades 10–12; require separate summer treatment. 0276/0278/0279 are no-credit, pass/fail senior pathways and special placement. Study Strategies 0115/0117 is student-selectable depending on seats. ESL 4802/4804/4808 can substitute for English once/year or additional ESL can serve WL subject to school confirmation; no automatic double requirement credit. 4806 is pass/fail support. MAP is pass/fail; 2541/2543 are support courses not core English/math. Do not create codes for individualized IEP services or PE marking period offerings not coded in POS.

## Credit integrity / targeted changes

POS p7: all Visual/Performing Arts courses qualify for the arts category (special repeat limitations still apply); Career Department generally qualifies for 21st Century credits, with Unified Leadership II 6179 explicitly excluded (p61). Nine existing Career Department records lack the career_education_21c flag; see targeted_review_candidates CAREER-01. Confirm/apply this narrow correction in its own commit, adding the category without removing other categories (especially financial_literacy), and test earned/projected credit. Do not overwrite existing categories during metadata merge. Also test that no-credit senior programs earn zero credits, and GPA excludes pass/fail courses. Dance III can be repeated but only satisfies the arts graduation requirement once. Check official credit variants against base credits: e.g. 7464_2.0 and 7464_4.0 are restricted AP Science options, not extra simultaneous credits. 750H/751H are only explicitly coded as options in the supplied PDF; do not fabricate base code aliases. Honors/CP variants and repeats require separate tests. 7448 CP/AP choice must be confirmed before computing weighting. Subjects are not automatically graduation categories.

## Acceptance tests (after app integration)

- Run all pre-existing pytest and seven QA transcript fixtures; changes should preserve already-tested core placement/credit rules and P0 fixes.
- Run validate_catalog_overlay.py: checks configuration integrity and executes 88 evaluator boundary assertions for the ten new language gate trees in a temporary rules copy. It does not test live integrated behavior, grade-range assumptions or calendar rotation enforcement.
- Add integration tests for exact catalog code count 227, unique codes, all 93 new codes discoverable in transcript entry, manual-only elective selection, no auto-selection for placement-only or unverified courses, and no null prerequisites shown as eligible.
- Finish calendar tests: A and B offerings, unknown year, four-year plan, Latin and Italian existing rotation. Test grade level known vs unknown, prerequisite grade boundaries, placement and provisional marking.
- Test earning credits on existing and newly recognized electives and GPA, zero-credit experience, 1.5/2/3/4 options, invalid overrides, same-year variant duplicate, no automatic ESL double qualification, career/arts exceptions, summer Financial Literacy.
- Test Grade 8–11 end-to-end desktop and mobile flow with manual grades; no Claude transcript API in regression.
- Include real PDF parsing in a separate, explicitly budgeted test later; do not confuse mocked and real API.

## Verified evidence and limitations

The package identifies all coded course-description headings found by extraction plus the manually reconciled inline ASL IV, Heritage Speaker, program, summer, semester and credit-option codes. Source PDF pages count the cover. All 130 coded baseline entries matched published credit values. The four annual PE bundles are synthetic app records, not POS codes. The PDF does not explicitly list grade ranges in every description, so unknown values remain null. This is a catalog classification and targeted language-rule audit, not a line-by-line recertification of all existing core prerequisite ASTs, live timetable or counselor-placement eligibility. The old rules schema is already behind the current implementation in some respects; adapt it narrowly and test the full app.

The package intentionally preserves existing rules rather than replacing them with guessed values. The CSV is for human review; the JSON is the implementation source. The validator is independent from the live app and makes no provider calls.

## Copy/paste Claude Code prompt

Implement the tiered course catalog integration using the supplied overlay and this guide. Use standard-context Sonnet. Do not read the POS PDF or rebuild the core rules. Inspect JSON programmatically, not by placing the entire file in context. First run the validator and compare baseline code set. Add the minimal metadata-aware catalog lookup, evaluator safeguards, selection modes and frontend labels. Merge by course code, preserving all existing business rules. Add the ten new language prerequisite trees and implement year-aware rotation; use manual/placement-only modes for incomplete rows. Retain all existing regression behavior and P0 fixes. Integrate the targeted career credit correction in a separate commit after regression tests. Follow the acceptance tests. Report counts, files changed, actual tests and any unresolved rule uncertainty.
