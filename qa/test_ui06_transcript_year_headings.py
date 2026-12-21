"""
Regression test for UI-06: transcript year heading uses wrong academic year
when QA fixture sets student_grade after populateTranscript renders.

Scenario: Grade 9 transcript, planning year 2026-2027, entering grade 10.
  Correct:  Grade 9 (2025–26)
  Buggy:    Grade 9 (2026–27)   ← heading rendered before student-grade updated
"""
import sys
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8099/?qa=1"

FIXTURE = {
    "student_grade": 10,
    "target_tier": "top20_30",
    "courses": [
        {"course_code": "210H", "name": "Honors English 9",        "grade": "A-", "grade_level": 9, "credits": 5, "status": "completed"},
        {"course_code": "304H", "name": "Honors Geometry",          "grade": "A",  "grade_level": 9, "credits": 5, "status": "completed"},
        {"course_code": "120H", "name": "Honors Biology",           "grade": "A",  "grade_level": 9, "credits": 6, "status": "completed"},
        {"course_code": "510H", "name": "Honors Global History 2",  "grade": "B+", "grade_level": 9, "credits": 5, "status": "completed"},
        {"course_code": "442H", "name": "Honors Spanish II",        "grade": "A",  "grade_level": 9, "credits": 5, "status": "completed"},
    ],
}

results = []
def chk(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    status = "PASS" if ok else "FAIL"
    print(f"  [{status}] {name}  {'' if ok else detail}")


def main():
    import json
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        # ── UI-06-A: QA load with student_grade=10, planning year 2026 ─────────
        page.goto(BASE, wait_until="networkidle")
        page.wait_for_function("typeof qaLoad === 'function'")
        # Navigate to transcript view so dropdowns become visible, then set planning year
        page.evaluate("() => navTo('transcript')")
        page.wait_for_selector("#school-year", state="visible")
        page.select_option("#school-year", "2026")
        # Load fixture: Grade 9 transcript, entering Grade 10
        page.evaluate("([j]) => qaLoad(JSON.stringify(j))", [FIXTURE])
        page.wait_for_timeout(300)

        # The Grade 9 group heading should show 2025–26, not 2026–27
        yr_text = page.text_content("#yr-9 .yr-count")
        chk("UI-06-A: Grade 9 heading shows (2025–26)", "2025" in (yr_text or ""), yr_text or "<not found>")
        chk("UI-06-A: Grade 9 heading does not show (2026–27)", "2026–27" not in (yr_text or ""), yr_text or "<not found>")

        # ── UI-06-B: changing entering-grade dropdown refreshes headings ────────
        page.select_option("#student-grade", "11")
        page.wait_for_timeout(100)
        yr_text_11 = page.text_content("#yr-9 .yr-count")
        # Entering Grade 11 in 2026-27: Grade 9 was 2 years earlier → 2024–25
        chk("UI-06-B: Grade 9 heading updates after entering-grade change to 11", "2024" in (yr_text_11 or ""), yr_text_11 or "<not found>")

        # ── UI-06-C: changing planning-year dropdown refreshes headings ─────────
        page.select_option("#student-grade", "10")
        page.select_option("#school-year", "2027")
        page.wait_for_timeout(100)
        yr_text_2027 = page.text_content("#yr-9 .yr-count")
        # Entering Grade 10 in 2027-28: Grade 9 was previous year → 2026–27
        chk("UI-06-C: Grade 9 heading updates after planning-year change to 2027", "2026" in (yr_text_2027 or ""), yr_text_2027 or "<not found>")

        # ── Sanity: no JS errors ────────────────────────────────────────────────
        chk("No JS page errors", not errors, "; ".join(errors))

        browser.close()

    npass = sum(1 for _, ok, _ in results if ok)
    print(f"\n==== {npass}/{len(results)} PASS ====")
    return 0 if npass == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
