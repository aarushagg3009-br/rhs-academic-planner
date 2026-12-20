# RHS Academic Planner — Four-Year Roadmap
## Implementation brief for Claude Code

### Objective
Add a default "My four-year plan" screen under **My Plan**. Show the student's entire Grade 9–12 academic journey in one desktop view, including actual history, in-progress work and future courses. Preserve the existing year-by-year detail screen and all eligibility, pathway, GPA, credit, and graduation logic. This is a presentation enhancement, not a replacement planning engine.

### Design reference
Use the included preview PNG as the layout target. Reuse the app's existing shell, navigation, Inter typography (400/500/600/700/800, system fallbacks), Arial button typography, white cards on #f8fafc, dark green #064e3b, pale green CP badges, blue Honors badges, purple AP badges and amber conditional/warning states. Do not duplicate the sidebar or header in production. Keep text readable at 100% browser zoom, without forced page scaling.

### Functional requirements and acceptance criteria

| ID | Priority | Requirement | Acceptance criterion |
|---|---|---|---|
| FR-01 | P1 | Default roadmap after plan generation and when opening My Plan | Four columns Grade 9, 10, 11, 12 always present, in chronological order; no Grade 6–8 columns. Existing yearly view remains accessible. |
| FR-02 | P1 | Display the entire transcript and plan | For each grade, include every relevant actual course (completed/current) and every future selected course. Include multiple electives, semesters, support classes, and custom/unmapped subjects rather than truncating at eight rows. |
| FR-03 | P1 | Align equivalent subject categories | English, Math, Science, Social Studies, World Language, Electives and PE/Health align across years. Preserve unique slot IDs and category mapping from engine. Dynamically add rows for extra slots; allow multiple cards in a cell. Blank means no course data, not failure or not required. |
| FR-04 | P1 | Distinguish historical from future state | Historical completed cards show actual final grades; in-progress show current grade/marking period if known; planned/projected show target grade, not actual grade. Never convert projected results into completed transcript records. |
| FR-05 | P1 | Display official eligibility and rigor | Use existing course title/code/CP/Honors/AP/other and existing eligibility status. Conditional/ineligible/unknown are visibly distinct. Never infer eligibility from color, target grade, academic year or course title. |
| FR-06 | P1 | Click a course to open its details | Route to the existing course-details UI with correct grade, course ID and slot ID. Use existing Change course interaction on editable future slots; completed/current courses open actual transcript details without changing the record. Show threshold from engine including compound prerequisites; if unknown show not available, not "No minimum prerequisite grade." |
| FR-07 | P1 | Recalculate after edits | On successful existing change-course save, use existing plan-update mechanism and redraw all four years, metrics and warnings atomically. Preserve selected pathway and locked selections; affected downstream courses must be revalidated by engine. Cancel does not change plan. |
| FR-08 | P1 | Existing metrics and graduation warnings | Show earned/required credits, pending credits, weighted GPA and unweighted GPA from backend/current app state; missing GPA is N/A or —, zero stays zero. Review requirements opens existing Progress screen. Distinguish projected from earned credit; do not show green graduation-complete message without explicit engine result. |
| FR-09 | P1 | Handle every entering grade | For Grade 8 / entering 9: all four HS years planned, no invented actual grades/GPA/credits. For Grades 9–12: earlier completed history, current mixed actual/in-progress, future plans. Grade 8 courses remain prerequisites only and not part of HS matrix. |
| FR-10 | P1 | Responsive | Desktop >=1280px: all four grade columns visible at once within normal app chrome, with readable course names and no horizontal scroll on a normal populated plan. If courses are numerous, allow vertical scrolling; never clip/truncate. At narrow widths use grade tabs and horizontal scroll for comparison, not tiny fonts. |
| FR-11 | P2 | Export | Reuse existing export/PDF mechanism. Export all 4 years, not selected tab only; include completed/in-progress/projected labels, current warnings and assumptions; print legibly in landscape. |
| FR-12 | P1 | No backend duplication or AI calls | Rendering, switching tabs, printing and opening details must not call Claude or parse transcript, and must not require new persistent storage. Only invoke existing application callbacks for saves and recalculations. |
| FR-13 | P1 | Accessibility and safe rendering | Semantic table header/row associations, focusable course buttons and grade tabs, keyboard navigation, focus-visible styling, non-color state labels, escaped user/catalog text, no inline HTML from transcript, no console errors. |
| FR-14 | P1 | Loading/error lifecycle | While generating, existing loading behavior remains; after failure preserve prior plan and show actual error. When resetting/new transcript, destroy component or clear stale data. Avoid attaching duplicate listeners. |

### Current code handoff
- `roadmap.js`: vanilla JavaScript, UMD/classic script, no runtime dependencies; model normalization, safe table/card rendering, selected year view, event delegation, callbacks, update and destroy.
- `roadmap.css`: component-scoped styles; no framework; existing app CSS stays intact.
- `demo.html` + `demo-data.js`: working standalone demo using the observed built-in plan. Extract all files into one directory and open demo.html. Demo data is illustrative, never import it into production.
- `test-roadmap.cjs`: Node tests (no third-party modules) for normalization/rendering/callback behavior; run `node test-roadmap.cjs` from the extracted folder.

### Integration data contract (proposed adapter, not the app's actual API)
Inspect the existing frontend and rules-engine response before writing the adapter. Create **one** translator from the existing state/response to the component model. Do not change backend schema unless necessary and approved. Use stable IDs not course names as identity, and keep grade in key because IDs may repeat across years.

```js
const model = {
  title: "My four-year plan",
  subtitle: "Balanced pathway · Entering Grade 10 · Target grade B+",
  summary: {
    earnedCredits: 26, requiredCredits: 120, pendingCredits: 0,
    weightedGpa: 4.476, unweightedGpa: 3.808
  }, // all numbers or null; values above are demo only
  warnings: ["Financial Literacy"], // use engine warning messages; [] if none reported
  assumptions: "Future courses assume target grade B+.",
  // optional ordered row definitions. Unknown row IDs are appended without dropping courses.
  rows: [{id:"math", label:"Mathematics"}],
  years: [{
    grade: 9, academicYear: "2024–25", label: "Completed",
    plannedCredits: null, // existing year-level statistic or null; no calculation here
    courses: [{
      id: "stable-slot-or-record-id", rowId: "math", rowLabel: "Mathematics",
      name: "Honors Geometry", code: "304H", level: "Honors",
      status: "completed", // completed | in_progress | planned | projected | unknown
      eligibility: "unknown", // eligible | conditional | ineligible | unknown
      actualGrade: "A", gradeKind: "final", // MP1/MP2/etc for current records
      targetGrade: "", credits: 5, threshold: "", term: "",
      canChange: false
    }]
  }]
};
```
- All 9–12 columns rendered even if absent. Input may include Grade 8 but component ignores it. **Adapter must supply** complete transcript AND plan, including earlier years missing from plan-generation response.
- Use unique stable row/slot IDs. Same course code may legitimately appear in different terms/years or repeated classes. Each distinct enrollment must have a separate record ID. Never deduplicate by subject name or code.
- Distinct records in the same row/year appear stacked. Do not assign prerequisite Grade 8 records to Grade 9.
- Merge by actual enrollment/slot identity: for a current or historical slot, prefer actual transcript evidence over a matching generated plan entry. Preserve unfilled future slots where both actual and planned classes coexist. Do not overlay planned course grade on actual enrollment. For unresolved matching, display explicit unmatched record(s) and warning rather than guessing.
- Levels and status strings must be mapped explicitly. Unknown levels -> Other. In-progress grades cannot be final; future target grades cannot become actual. Use numbers/null for credits/GPA; preserve code strings with leading zeros.
- Do not parse course names or infer graduation completeness or minimum grade with UI heuristics; engine owns them. `threshold` is display text from engine, not an eligibility calculation.
- Summary values should be based on the same source as existing results, consistent across yearly/roadmap views. Handle engine errors and loading separately.

### Wiring example (pseudocode; replace placeholder functions with real repository symbols)
```html
<link rel="stylesheet" href=".../roadmap.css">
<div id="four-year-roadmap"></div>
<script src=".../roadmap.js"></script>
```
```js
// Call once when the initial plan is returned; do not create duplicate mounts.
let roadmap;
function refreshRoadmap(existingPlanState) {
  const model = adaptExistingStateToRoadmap(existingPlanState);
  if (roadmap) { roadmap.update(model); return; }
  roadmap = RHSRoadmap.mount(
    document.getElementById("four-year-roadmap"), model, {
      onCourse(course) {
        // Course ID is a stable enrollment/slot key; resolve original engine IDs in adapter.
        openExistingCourseDetails(course.grade, course.id);
      },
      onRequirements() { navigateToExistingProgress(); },
      onExport(model) { exportExistingCompletePlan(model); }
    }
  );
}
// After existing successful change-course or pathway switch, refreshRoadmap(newState).
// When switching to another student/resetting, destroy component and clear reference.
```
The demo details modal is intentionally read-only. In production wire the existing details/Change course modal and actual PDF exporter; no mock edits. The supplied "All 4 years"/year toggles are local display filters, not academic pathway controls. Existing Balanced / Honors Track / AP Accelerated controls remain outside the component and continue using existing logic.

### Regression tests to execute
| ID | Scenario | Expected |
|---|---|---|
| RD-01 | Built-in sample (entering 10) | All 29 present courses displayed, Grade 9 actual grades, Grade 10–12 future courses; 3 blank historical slots represent absent sample data. |
| RD-02 | WAMS completed Grade 8 with Grade 6–8 transcript | No grades 6–8 in matrix; Grade 9–12 generated; no artificial high-school credits or GPA. |
| RD-03 | Current Grade 8 midyear | Grade 9 eligibility conditional where rules require future result; Grade 8 grade remains placement input only. |
| RD-04 | Current Grade 10/11 with MP1 grade | Completed and in-progress shown distinctly, later years projected. No target shown as achieved. |
| RD-05 | Senior with 3 completed years | All 4 years visible; completed years read-only; only permitted future slots editable. |
| RD-06 | Multiple electives, semester courses, unmatched course | Every distinct enrollment displayed; dynamic row or stacked cards, no silent losses. |
| RD-07 | Honors course with explicit threshold | Existing detail UI opens correct course and displays exact threshold / compound prerequisite; unknown does not falsely say none. |
| RD-08 | Change math course in Grade 10 | Saved selection, Grade 11/12 dependencies, credits and warnings update together; cancel unchanged. |
| RD-09 | Toggle Balanced/Honors/AP pathway | Roadmap updates and locked selections preserved according to existing behavior. |
| RD-10 | Open requirements | Progress screen uses same engine warnings/metrics; no extra parsing call. |
| RD-11 | Empty GPA, zero credits, ineligible / conditional | Correct zero versus N/A, visible badges, no false completion. |
| RD-12 | 1366×768, 1440×900, 1920×1080 desktop | Four columns visible at normal zoom; no horizontal page overflow; vertical scroll only when needed. |
| RD-13 | 390px mobile and keyboard-only | Grade tabs work, comparison scrolls within matrix; all button focus and course details work. |
| RD-14 | Export all years after selecting Grade 11 | Complete 4-year plan in export; no sidebar/nav clipping, readable landscape output. |
| RD-15 | Reset, repeat generation and re-open plan | No duplicate rows/listeners, no stale transcript or GPA. |
| RD-16 | Existing QA fixture suite | All previous tests pass; no Claude API calls for QA/manual/roadmap interactions. |

### Definition of done
Run existing headless regression suite and frontend tests. Validate production in-app on desktop and mobile; add screenshot(s) to PR. Report modified files, mapping and callback choices, test results and remaining limitations. Do not deploy until all P1 tests pass. Do not modify unrelated application features.
