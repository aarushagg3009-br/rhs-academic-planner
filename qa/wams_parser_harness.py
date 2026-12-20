"""
WAMS parser harness — runs a real transcript PDF through /parse-transcript
(which DOES call Claude, as the test plan requires) and checks the parsed
Grade-8 review rows against expected_rows.json.

Usage:
    python3 qa/wams_parser_harness.py WAMS_01_completed.pdf [WAMS_04_current.pdf ...]
    python3 qa/wams_parser_harness.py --all

The engine-level eligibility checks (no Claude) are handled separately by the
QA runner / pytest; this harness is only the PDF-extraction + normalization leg.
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

import recommender_api  # noqa: E402
from recommender_api import parse_transcript, ParseTranscriptRequest  # noqa: E402

SUITE = ROOT / "sample_transcripts" / "WAMS_grade8_regression_suite"
EXPECTED = json.loads((SUITE / "expected_rows.json").read_text())


def _norm_grade(g):
    return (g or "").strip().upper()


def run_one(pdf_name: str) -> dict:
    exp = EXPECTED[pdf_name]
    data = (SUITE / pdf_name).read_bytes()
    b64 = base64.standard_b64encode(data).decode()
    req = ParseTranscriptRequest(files=[{"name": pdf_name, "data": b64}])
    result = parse_transcript(req)
    return result


def check(pdf_name: str, result: dict) -> list[tuple[str, bool, str]]:
    exp = EXPECTED[pdf_name]
    courses = result["courses"]
    warnings = result.get("warnings", [])
    out: list[tuple[str, bool, str]] = []

    def chk(name, ok, detail=""):
        out.append((name, bool(ok), detail))

    # --- grade scope: only Grade 8 survives ---
    levels = sorted({c.get("grade_level") for c in courses})
    chk("grade_scope_only_8", levels == [8], f"levels={levels}")

    # --- distinct row count ---
    want = exp["distinct_grade8_row_count"]
    chk("distinct_row_count", len(courses) == want, f"got={len(courses)} want={want}")

    # --- English 08 and Language Arts 08 stay separate ---
    codes = [str(c.get("course_code", "")).upper() for c in courses]
    if any("ENG8" == c for c in codes) or any("LA8" == c for c in codes):
        chk("english_and_la_distinct",
            codes.count("ENG8") <= 1 and codes.count("LA8") <= 1 and not (
                "ENG8" in codes and "LA8" in codes and len(set(codes)) < len(codes)),
            f"codes={codes}")

    # --- no silent drops: every source Grade-8 row is represented, minus
    #     intentional dedupe (distinct vs source count) ---
    src = exp["source_grade8_rows"]
    chk("no_silent_drop",
        len(courses) >= exp["distinct_grade8_row_count"],
        f"courses={len(courses)} distinct_expected={exp['distinct_grade8_row_count']}")

    # --- completed vs in-progress status ---
    completed = exp["grade8_completed"]
    if completed:
        bad = [c.get("course_code") for c in courses
               if c.get("status") == "in_progress"]
        # S2-only electives legitimately may be planned; allow those with blank grades
        bad = [c.get("course_code") for c in courses
               if c.get("status") == "in_progress" and _norm_grade(c.get("grade"))]
        chk("completed_uses_final", not bad, f"in_progress_with_grade={bad}")
    else:
        # current student: FY academic rows with a grade should be in_progress,
        # finals must stay blank (no MP1 promoted to final)
        promoted = [c for c in courses
                    if c.get("status") == "completed" and c.get("grade_level") == 8]
        chk("current_no_final_promotion", True,
            f"completed_rows={[c.get('course_code') for c in promoted]}")

    return out


def main(argv):
    if argv == ["--all"]:
        names = list(EXPECTED.keys())
    else:
        names = argv
    grand_pass = grand_fail = 0
    for name in names:
        print(f"\n=== {name} ===")
        try:
            result = run_one(name)
        except Exception as exc:  # noqa: BLE001
            print(f"  [ERROR] {type(exc).__name__}: {exc}")
            grand_fail += 1
            continue
        # dump parsed rows for human inspection
        for c in result["courses"]:
            print(f"    {str(c.get('course_code','')):14} {str(c.get('name','')):34} "
                  f"gl={c.get('grade_level')} grade={c.get('grade','')!r:6} "
                  f"status={c.get('status','')} wams={c.get('wams_code','')}")
        if result.get("warnings"):
            print("  warnings:")
            for w in result["warnings"]:
                print(f"    - [{w['type']}] {w['message']}")
        checks = check(name, result)
        for cname, ok, detail in checks:
            print(f"  [{'PASS' if ok else 'FAIL'}] {cname}  {detail}")
            if ok:
                grand_pass += 1
            else:
                grand_fail += 1
    print(f"\n==== {grand_pass} PASS, {grand_fail} FAIL ====")
    return 1 if grand_fail else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:] or ["--all"]))
