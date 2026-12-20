# QA test mode — regression without AI/PDF parsing

Load **predefined synthetic transcripts as JSON or CSV** to drive the planner
directly, so regression tests run without the Claude PDF parser.

Two entry points share one fixture format:

## 1. Headless regression runner (CI-friendly)

```bash
python qa/qa_regression.py qa/fixtures/            # run every fixture, assert
python qa/qa_regression.py qa/fixtures/t31.json    # run one
python qa/qa_regression.py qa/fixtures/ --show     # print computed values
                                                   # (use this to author expects)
```

Exit code is non-zero if any assertion fails. It imports the rules engine
directly — no server, no network, no AI.

## 2. In-app QA mode

Open the site with `?qa=1` (e.g. `https://…/?qa=1`). A **QA test mode** panel
appears under the upload area where you can paste JSON/CSV or load a fixture
file. For UI automation (Playwright), call the global function:

```js
page.evaluate((f) => qaLoad(JSON.stringify(f), /* autoGenerate */ true), fixture)
```

`qaLoad(text, autoGenerate)` accepts JSON or CSV, populates the grouped
transcript review, applies the profile/selections, and optionally generates.

## Fixture format

**JSON** (full control + assertions):

```json
{
  "name": "T31 midyear",
  "student_grade": 11,
  "target_tier": "ivy_top10",
  "career_tracks": ["computer_science"],
  "preferred_language": "spanish",
  "selections": {"grade_11": {"math": "3070"}},
  "courses": [
    {"course_code":"120H","name":"Honors Biology","grade":"A",
     "grade_level":9,"status":"completed","credits":6,"exam_taken":false}
  ],
  "expect": {
    "hs_credits_earned": 72,
    "rhs_gpa_weighted": 3.968,
    "rhs_gpa_unweighted": 3.329,
    "latest_completed_grade": 10,
    "planning_start_grade": 11,
    "eligible":     {"grade_11": {"english": "230A"}},
    "not_eligible": {"grade_11": {"science": ["130A"]}},
    "graduation":   {"Science": "met", "Financial Literacy": "not_met"}
  }
}
```

Every `expect` key is optional. GPA checks use a 0.0015 tolerance; credit
checks use 0.01.

**CSV** (quick course lists):

```
# name: Grade 9 all-honors
# student_grade: 10
# target_tier: top20_30
# career_tracks: computer_science|engineering
course_code,name,grade,grade_level,status,exam_taken,credits
120H,Honors Biology,A,9,completed,false,6
```

`#key: value` comment lines (or a sidecar `<file>.meta.json`) set profile
fields. `status` is `completed` or `in_progress`; a blank grade on an
in-progress course is allowed. If `student_grade` is omitted it is inferred as
one above the highest grade level present.

## Course status

- `completed` — final grade, earned credit, counts in GPA
- `in_progress` — interim grade, credit pending, excluded from the official GPA;
  next-year courses that depend on it are marked **conditional**
