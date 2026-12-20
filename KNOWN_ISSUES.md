# Known defects & limitations

Current as of this revision. No open P1 defects.

## Resolved in this revision (independent QA intake — QA-001…006)
- **QA-001 Accelerated Algebra I (583) placement.** Enriched Geometry (3045) now
  requires only **C** from Accelerated Algebra I; Honors Geometry (304H) requires **B−**.
  Regular Algebra I (581) thresholds are unchanged (CP Geometry C+, Enriched B−, Honors A;
  C or below repeats Algebra I). *(This supersedes the previously-documented "Accelerated
  Algebra I C → Enriched Geometry nuance unmodeled" limitation, which is now fixed.)*
- **QA-002 / QA-003 Geometry 08 (584) progression.** A Geometry-08 student is treated as
  having completed Algebra I, so **Algebra I (3020) is no longer offered as the repeat
  path**. C+ or below → a Geometry **repeat** route (CP Geometry 3040); B− or above →
  **Honors Algebra II (306H)**. Honors Geometry is not auto-granted to every repeater.
- **QA-004 Duplicate records.** `/recommend` collapses exact duplicate transcript rows
  (same course + grade year + grade) so credits/GPA are not double-counted, and rejects
  conflicting duplicates (same course + grade year, different grades) with HTTP 422.
  Distinct enrollments in different grade years (legitimate repeats / credit recovery)
  are preserved.
- **QA-005 Invalid credits.** Negative credits are rejected (422). For a recognized
  course, a credit value above its catalog worth is normalized to the catalog value
  (a 5-credit course cannot earn 500). Values at or below the catalog worth are kept,
  preserving legitimate semester/fractional credits.
- **QA-006 Missing final grades.** A completed course with a blank or unrecognized final
  grade earns no credit. In-progress and Pass/Fail handling are unchanged.

## Transcript parsing (Claude)
- `POST /parse-transcript` requires a real `ANTHROPIC_API_KEY`; it is **not runnable
  offline**. For review, use manual entry / QA mode / the mocked-Claude unit tests.
- PDF extraction accuracy depends on transcript layout and is inherently
  non-deterministic (LLM-based). Parsed rows are always shown for user review/correction;
  unidentified courses are flagged, never silently dropped.

## Four-year roadmap
- RD-03 (current-Grade-8 midyear), RD-05 (senior read-only), RD-06 (multiple/semester/
  unmatched electives), and RD-14 (print *output*) are covered by the component test and
  adapter logic rather than dedicated end-to-end screenshots. Keyboard-only navigation
  relies on the component's built-in focusable controls and `focus-visible` styling.

## Environment / data
- Local analytics use a SQLite file (`planner.db`, auto-created); production uses Postgres
  via `DATABASE_URL`. User tracking is an anonymous random ID with no personally
  identifiable information.
