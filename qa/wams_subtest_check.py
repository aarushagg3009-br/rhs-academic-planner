"""
Per-sub-test verification for the critical WAMS transcripts (01, 04, 06).
Parses each PDF once (real Claude call) and asserts the specific expectations
from WAMS_test_cases.csv, plus the engine-level eligibility / credit / GPA rules.
"""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

from recommender_api import parse_transcript, ParseTranscriptRequest  # noqa: E402
from qa.qa_regression import run_fixture  # noqa: E402

SUITE = ROOT / "sample_transcripts" / "WAMS_grade8_regression_suite"

_results: list[tuple[str, bool, str]] = []


def chk(tid, ok, detail=""):
    _results.append((tid, bool(ok), detail))


def parse(pdf):
    data = base64.standard_b64encode((SUITE / pdf).read_bytes()).decode()
    return parse_transcript(ParseTranscriptRequest(files=[{"name": pdf, "data": data}]))


def row(courses, code):
    return next((c for c in courses if str(c.get("course_code", "")).upper() == code), None)


def by_name(courses, substr):
    return next((c for c in courses if substr.lower() in (c.get("name") or "").lower()), None)


def plan_for(courses, student_grade=9):
    tx = [{"course_code": c["course_code"], "name": c.get("name", ""),
           "grade": c.get("grade", ""), "grade_level": 8,
           "status": c.get("status", "completed"), "credits": 0}
          for c in courses]
    return run_fixture({"student_grade": student_grade, "target_tier": "top20_30"}, tx)


def math_eligible(plan):
    return {r["course_code"] for r in plan["plan"]["grade_9"]["math"] if r["eligible"]}


# ─────────────────────────────── WAMS-01 (completed, Math 08) ───────────────
def wams_01():
    res = parse("WAMS_01_completed.pdf")
    cs = res["courses"]
    w = res.get("warnings", [])

    # 01-01 grade scope + English/LA distinct
    chk("WAMS-01-01", {c["grade_level"] for c in cs} == {8} and len(cs) == 10
        and row(cs, "480") and row(cs, "380"), f"{len(cs)} rows")
    # 01-02 Math 08 code 580 final B
    m = row(cs, "580")
    chk("WAMS-01-02", m and "math 08" in m["name"].lower() and m["grade"] == "B", str(m and (m["course_code"], m["grade"])))
    # 01-04 Spanish 08 code 084 final B+ (leading zero)
    sp = row(cs, "084")
    chk("WAMS-01-04", sp and "spanish" in sp["name"].lower() and sp["grade"] == "B+" and sp["course_code"] == "084",
        str(sp and (sp["course_code"], sp["grade"])))
    # 01-05 no HS credits / no GPA from grade-8
    pl = plan_for(cs)
    chk("WAMS-01-05", pl["credits"]["earned"] == 0.0 and pl["gpa"]["weighted"] in (None, 0, 0.0),
        f"earned={pl['credits']['earned']} gpa={pl['gpa']['weighted']}")
    # 01-07 Algebra I 3020 standard from Math 08; no Geometry solely from Math 08
    elig = math_eligible(pl)
    chk("WAMS-01-07", "3020" in elig and not ({"304H", "3040", "3045"} & elig), f"elig={sorted(elig)}")
    # 01-03 completed → plan starts grade 9
    chk("WAMS-01-03", pl["planning_start_grade"] == 9 and pl["latest_completed_grade"] == 8,
        f"start={pl['planning_start_grade']}")


# ─────────────────────────── WAMS-04 (current, Accelerated Algebra I) ───────
def wams_04():
    res = parse("WAMS_04_current.pdf")
    cs = res["courses"]
    # 04-01 grade scope, 11 rows
    chk("WAMS-04-01", {c["grade_level"] for c in cs} == {8} and len(cs) == 11, f"{len(cs)} rows")
    # 04-02 583 Accelerated Algebra I, MP1 B-, final blank (provisional), in progress
    a = row(cs, "583")
    chk("WAMS-04-02", a and "accelerated algebra" in a["name"].lower()
        and a.get("mp_grades", [""])[0] == "B-" and a.get("provisional_grade") is True
        and a.get("status") == "in_progress",
        str(a and (a["course_code"], a.get("mp_grades"), a.get("status"))))
    # 04-04 Italian 082, MP1 B+, leading zero
    it = row(cs, "082")
    chk("WAMS-04-04", it and "italian" in it["name"].lower() and it["course_code"] == "082"
        and it.get("mp_grades", [""])[0] == "B+", str(it and (it["course_code"], it.get("mp_grades"))))
    # 04-05 no HS credits/GPA
    pl = plan_for(cs)
    chk("WAMS-04-05", pl["credits"]["earned"] == 0.0, f"earned={pl['credits']['earned']}")
    # 04-07 at MP1 B-, Honors Geometry 304H projected & conditional
    m304 = next((r for r in pl["plan"]["grade_9"]["math"] if r["course_code"] == "304H"), None)
    chk("WAMS-04-07", m304 and m304["eligible"] and m304.get("conditional"),
        str(m304 and (m304["eligible"], m304.get("conditional"))))
    # 04-03 in progress → start grade 9, no final promotion
    chk("WAMS-04-03", pl["planning_start_grade"] == 9
        and all(c.get("status") == "in_progress" for c in cs if c.get("grade")),
        f"start={pl['planning_start_grade']}")


# ─────────────────────── WAMS-06 (negative / data quality) ──────────────────
def wams_06():
    res = parse("WAMS_06_current.pdf")
    cs = res["courses"]
    w = res.get("warnings", [])
    wtypes = [x["type"] for x in w]
    # 06-01 / 06-02 Math 08 single row, 580, MP1 B, in progress
    math_rows = [c for c in cs if c["course_code"] == "580"]
    chk("WAMS-06-02", len(math_rows) == 1 and math_rows and math_rows[0].get("mp_grades", [""])[0] == "B"
        and math_rows[0].get("status") == "in_progress",
        str([(c["course_code"], c.get("mp_grades")) for c in math_rows]))
    # 06-07a duplicate Math 08 merged (warning present)
    chk("WAMS-06-07-dup", "exact_duplicate" in wtypes and len(cs) == 11, f"rows={len(cs)} types={set(wtypes)}")
    # 06-07b Spanish 8 (missing code) resolves to 084
    sp = by_name(cs, "spanish")
    chk("WAMS-06-07-spanish", sp and sp["course_code"] == "084", str(sp and sp["course_code"]))
    # 06-07c Technology Lab unresolved, kept
    tech = by_name(cs, "technology lab")
    chk("WAMS-06-07-tech", tech is not None and "unmatched_course" in wtypes, str(tech and tech.get("course_code")))
    # 06-07d Incomplete 'I' flagged, never failing
    chk("WAMS-06-07-incomplete", "incomplete_grade" in wtypes and "f_credits_earned" not in wtypes, str(set(wtypes)))
    # 06-02 math default Algebra I (no placement from Math 08)
    pl = plan_for(cs)
    chk("WAMS-06-math", "3020" in math_eligible(pl), str(sorted(math_eligible(pl))))


def main():
    wams_01(); wams_04(); wams_06()
    npass = sum(1 for _, ok, _ in _results if ok)
    for tid, ok, detail in _results:
        print(f"  [{'PASS' if ok else 'FAIL'}] {tid}  {detail if not ok else ''}")
    print(f"\n==== {npass}/{len(_results)} PASS ====")
    return 0 if npass == len(_results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
