"""
End-to-end validation of the four-year roadmap in the real app (no Claude).
Drives the existing QA mode (qaLoad) to generate plans, exercises the RD
regression scenarios, checks responsive layouts, and captures screenshots.

Usage: python3 qa/roadmap_e2e.py
Requires the server running on http://127.0.0.1:8099.
"""
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8099/"
OUT = Path(__file__).resolve().parent.parent / "roadmap_screenshots"
OUT.mkdir(exist_ok=True)

G9 = [
    {"course_code": "210H", "name": "Honors English 9", "grade": "A-", "grade_level": 9, "credits": 5},
    {"course_code": "304H", "name": "Honors Geometry", "grade": "A", "grade_level": 9, "credits": 5},
    {"course_code": "120H", "name": "Honors Biology", "grade": "A", "grade_level": 9, "credits": 6},
    {"course_code": "510H", "name": "Honors Global History 2", "grade": "B+", "grade_level": 9, "credits": 5},
    {"course_code": "442H", "name": "Honors Spanish II", "grade": "A", "grade_level": 9, "credits": 5},
]
SCEN_A = {"student_grade": 10, "target_tier": "honors", "career_tracks": ["computer_science"],
          "preferred_language": "spanish", "courses": G9}
SCEN_B = {"student_grade": 9, "target_tier": "honors", "preferred_language": "spanish", "courses": [
    {"course_code": "480", "name": "English 08", "grade": "A", "grade_level": 8},
    {"course_code": "581", "name": "Algebra I - 08", "grade": "A", "grade_level": 8},
    {"course_code": "780", "name": "Science 08", "grade": "B+", "grade_level": 8},
    {"course_code": "880", "name": "Social Studies 08", "grade": "A", "grade_level": 8},
    {"course_code": "084", "name": "Spanish 08", "grade": "A", "grade_level": 8},
]}
SCEN_C = {"student_grade": 11, "target_tier": "honors", "courses": G9 + [
    {"course_code": "220H", "name": "Honors English 10", "grade": "B", "grade_level": 10, "status": "in_progress"},
    {"course_code": "306H", "name": "Honors Algebra II", "grade": "B-", "grade_level": 10, "status": "in_progress"},
    {"course_code": "130H", "name": "Honors Chemistry", "grade": "B-", "grade_level": 10, "status": "in_progress"},
]}

results = []
def chk(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}  {'' if ok else detail}")


def generate(page, scenario):
    page.goto(BASE, wait_until="networkidle")
    page.wait_for_function("typeof qaLoad === 'function' && typeof RHSRoadmap === 'object'")
    page.evaluate("([j]) => qaLoad(JSON.stringify(j), true)", [scenario])
    page.wait_for_selector("#four-year-roadmap .rr-table", timeout=30000)
    page.wait_for_timeout(400)


def shot(page, name):
    # Scroll the roadmap into view so the capture frames the component.
    page.evaluate("() => document.getElementById('four-year-roadmap').scrollIntoView({block:'start'})")
    page.wait_for_timeout(250)
    page.screenshot(path=str(OUT / name), full_page=False)


def main():
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        page = ctx.new_page()
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))

        # ── Scenario A: entering Grade 10 ───────────────────────────────────
        generate(page, SCEN_A)
        heads = page.eval_on_selector_all("#four-year-roadmap thead th", "els => els.map(e => e.textContent)")
        chk("RD-01 four grade columns", sum("Grade" in h for h in heads) == 4, str(heads))
        chk("RD-01 no Grade 8 column", not any("Grade 8" in h for h in heads), str(heads))
        g9col = page.evaluate("""() => {
            const idx = [...document.querySelectorAll('#four-year-roadmap thead th')].findIndex(t=>t.textContent.includes('Grade 9'));
            return [...document.querySelectorAll('#four-year-roadmap tbody tr')].map(r => r.children[idx]?.textContent||'').join(' ');
        }""")
        chk("RD-04 Grade 9 shows actual grades", "A-" in g9col and "✓" in g9col, g9col[:80])
        subtitle = page.text_content("#four-year-roadmap .rr-header p")
        chk("subtitle pathway/entering", "Balanced pathway" in (subtitle or "") and "Grade 10" in (subtitle or ""), subtitle)
        shot(page, "roadmap-desktop-1440x900.png")

        # responsive: no horizontal page overflow at required desktop widths
        for w, h in [(1366, 768), (1920, 1080)]:
            page.set_viewport_size({"width": w, "height": h})
            page.wait_for_timeout(300)
            overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
            chk(f"RD-12 no horizontal overflow @{w}x{h}", overflow <= 1, f"overflow={overflow}px")
            cols_visible = page.evaluate("""() => {
                const t = document.querySelector('#four-year-roadmap .rr-table');
                const r = t.getBoundingClientRect();
                return r.right <= window.innerWidth + 2;
            }""")
            chk(f"RD-12 four columns within viewport @{w}x{h}", cols_visible, "")
            shot(page, f"roadmap-desktop-{w}x{h}.png")

        # ── RD-07/RD-08: click a FUTURE course → Change-course modal (Save shown)
        page.set_viewport_size({"width": 1440, "height": 900})
        page.wait_for_timeout(200)
        page.evaluate("""() => {
            const btn = [...document.querySelectorAll('#four-year-roadmap .rr-course')]
              .find(b => b.getAttribute('aria-label').includes('Grade 10'));
            btn && btn.click();
        }""")
        page.wait_for_selector("#course-modal.open", timeout=5000)
        save_future = page.evaluate("() => getComputedStyle(document.getElementById('cm-save')).display")
        chk("RD-08 future course opens Change-course (Save visible)", save_future != "none", save_future)
        page.evaluate("() => closeCourseDetail()")

        # ── RD-05/FR-06: click a COMPLETED course → read-only (Save hidden)
        page.evaluate("""() => {
            const btn = [...document.querySelectorAll('#four-year-roadmap .rr-course')]
              .find(b => b.getAttribute('aria-label').includes('Grade 9'));
            btn && btn.click();
        }""")
        page.wait_for_selector("#course-modal.open", timeout=5000)
        save_hist = page.evaluate("() => getComputedStyle(document.getElementById('cm-save')).display")
        body_hist = page.text_content("#cm-body")
        chk("FR-06 completed course read-only (Save hidden)", save_hist == "none" and "Historical record" in (body_hist or ""), save_hist)
        page.evaluate("() => closeCourseDetail()")

        # ── RD-09: pathway switch refreshes roadmap, preserves roadmap view
        page.evaluate("() => switchPathway('accelerated')")
        page.wait_for_timeout(400)
        sub2 = page.text_content("#four-year-roadmap .rr-header p")
        chk("RD-09 pathway switch updates roadmap", "AP / Accelerated" in (sub2 or ""), sub2)
        page.evaluate("() => switchPathway('balanced')")
        page.wait_for_timeout(300)

        # ── RD-13: mobile 390px — grade tabs + scroll
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(300)
        shot(page, "roadmap-mobile-390.png")
        page.evaluate("""() => {
            const g11 = [...document.querySelectorAll('#four-year-roadmap [data-action=view]')].find(b=>b.textContent==='Grade 11');
            g11 && g11.click();
        }""")
        page.wait_for_timeout(300)
        single = page.evaluate("() => !!document.querySelector('#four-year-roadmap .rr-table.rr-single')")
        chk("RD-13 mobile grade tab switches to single-year view", single, "")
        shot(page, "roadmap-mobile-390-grade11.png")
        page.evaluate("""() => { const a=[...document.querySelectorAll('#four-year-roadmap [data-action=view]')].find(b=>b.textContent.includes('All 4')); a&&a.click(); }""")

        # ── RD-15: reset + regenerate → no duplicate rows / stale data
        page.set_viewport_size({"width": 1440, "height": 900})
        generate(page, SCEN_A)
        tbl_count = page.eval_on_selector_all("#four-year-roadmap .rr-table", "els => els.length")
        chk("RD-15 single roadmap table after regenerate", tbl_count == 1, f"tables={tbl_count}")

        # ── RD-02: WAMS Grade 8 entering 9 — no Grade 8 in matrix, no HS credits
        generate(page, SCEN_B)
        heads_b = page.eval_on_selector_all("#four-year-roadmap thead th", "els => els.map(e=>e.textContent)")
        chk("RD-02 no Grade 8 column (WAMS)", not any("Grade 8" in h for h in heads_b), str(heads_b))
        earned_b = page.evaluate("""() => document.querySelector('#four-year-roadmap .rr-metric .rr-metric-value').textContent""")
        chk("RD-02 no HS credits from Grade 8", earned_b.strip().startswith("0") or earned_b.strip().startswith("—"), earned_b)
        shot(page, "roadmap-wams-entering9-1440.png")

        # ── RD-04: current Grade 10 midyear — in-progress distinct, later projected
        generate(page, SCEN_C)
        labels = page.eval_on_selector_all("#four-year-roadmap thead th small", "els => els.map(e=>e.textContent)")
        joined = " ".join(labels)
        chk("RD-04 in-progress + projected labels present", "In progress" in joined and "Projected" in joined, joined)
        shot(page, "roadmap-current-grade10-1440.png")

        # ── FR-13: no console errors across the whole run
        chk("FR-13 no console/page errors", not errors, "; ".join(errors[:3]))

        browser.close()

    npass = sum(1 for _, ok, _ in results if ok)
    print(f"\n==== {npass}/{len(results)} PASS ====")
    print(f"Screenshots in {OUT}")
    return 0 if npass == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
