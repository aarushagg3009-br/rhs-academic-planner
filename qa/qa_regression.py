#!/usr/bin/env python3
"""
qa_regression.py
Headless regression runner for the Academic Planner — no AI / PDF parsing.

Loads JSON/CSV transcript fixtures, runs them through the rules engine, and
checks the computed GPA, credits, course eligibility and graduation status
against each fixture's optional `expect` block.

Usage
-----
    python qa/qa_regression.py qa/fixtures/              # run every fixture
    python qa/qa_regression.py qa/fixtures/t31.json      # run one
    python qa/qa_regression.py qa/fixtures/ --show       # print computed plan
                                                         # (to author exp.values)
Exit code is non-zero if any assertion fails (CI-friendly).
"""
from __future__ import annotations

import sys
from pathlib import Path

# Make the project root importable when run from anywhere.
_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from evaluator import _load, evaluate                      # noqa: E402
from recommender import build_multi_year_plan, check_graduation  # noqa: E402
from transcript_analysis import (                           # noqa: E402
    rhs_gpa, hs_credits, latest_completed_grade, planning_start_grade,
)
from qa.transcript_fixtures import load_fixture             # noqa: E402

_RULES = _load(str(_ROOT / "RHS_POS_2026-2027_rules.json"))


def run_fixture(profile: dict, courses: list[dict]) -> dict:
    """Run a transcript through the engine; return the computed artefacts."""
    plan = build_multi_year_plan(
        _RULES, courses, profile["student_grade"],
        profile.get("career_tracks") or [], profile.get("target_tier", "state_flagship"),
        preferred_language=profile.get("preferred_language"),
        selections=profile.get("selections"),
    )
    filtered = {
        year: {slot: [c for c in cs if c["eligible"]][:3] for slot, cs in slots.items()}
        for year, slots in plan.items()
    }
    gpa = rhs_gpa(courses)
    gpa_ip = rhs_gpa(courses, include_in_progress=True)
    return {
        "plan": filtered,
        "credits": hs_credits(courses),
        "gpa": gpa,
        "gpa_provisional": gpa_ip,
        "latest_completed_grade": latest_completed_grade(courses),
        "planning_start_grade": planning_start_grade(courses),
        "graduation": check_graduation(_RULES, filtered, courses),
    }


def _top(plan: dict, year: str, slot: str) -> str | None:
    cs = plan.get(year, {}).get(slot, [])
    return cs[0]["course_code"] if cs else None


def _eligible_codes(plan: dict, year: str, slot: str) -> set[str]:
    return {c["course_code"] for c in plan.get(year, {}).get(slot, [])}


def check_expect(result: dict, expect: dict) -> list[tuple[str, bool, str]]:
    """Return a list of (check_name, passed, detail)."""
    out: list[tuple[str, bool, str]] = []

    def cmp(name, actual, want, tol=0.0015):
        if isinstance(want, (int, float)) and isinstance(actual, (int, float)):
            ok = abs(actual - want) <= tol
        else:
            ok = actual == want
        out.append((name, ok, f"actual={actual} expected={want}"))

    if "hs_credits_earned" in expect:
        cmp("hs_credits_earned", result["credits"]["earned"], expect["hs_credits_earned"], 0.01)
    if "hs_credits_attempted" in expect:
        cmp("hs_credits_attempted", result["credits"]["attempted"], expect["hs_credits_attempted"], 0.01)
    if "hs_credits_in_progress" in expect:
        cmp("hs_credits_in_progress", result["credits"]["in_progress"], expect["hs_credits_in_progress"], 0.01)
    if "rhs_gpa_weighted" in expect:
        cmp("rhs_gpa_weighted", result["gpa"]["weighted"], expect["rhs_gpa_weighted"])
    if "rhs_gpa_unweighted" in expect:
        cmp("rhs_gpa_unweighted", result["gpa"]["unweighted"], expect["rhs_gpa_unweighted"])
    if "latest_completed_grade" in expect:
        cmp("latest_completed_grade", result["latest_completed_grade"], expect["latest_completed_grade"])
    if "planning_start_grade" in expect:
        cmp("planning_start_grade", result["planning_start_grade"], expect["planning_start_grade"])

    for year, slots in (expect.get("eligible") or {}).items():
        for slot, code in slots.items():
            cmp(f"top[{year}/{slot}]", _top(result["plan"], year, slot), code)

    for year, slots in (expect.get("not_eligible") or {}).items():
        for slot, codes in slots.items():
            present = _eligible_codes(result["plan"], year, slot)
            for code in (codes if isinstance(codes, list) else [codes]):
                ok = code not in present
                out.append((f"not_eligible[{year}/{slot}/{code}]", ok,
                            f"{'absent' if ok else 'PRESENT'} in {sorted(present)}"))

    grad_map = {r["requirement"]: r["status"] for r in result["graduation"]}
    for req, status in (expect.get("graduation") or {}).items():
        cmp(f"graduation[{req}]", grad_map.get(req), status)

    return out


def main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith("--")]
    show = "--show" in argv
    target = Path(args[0]) if args else (_ROOT / "qa" / "fixtures")

    files: list[Path] = []
    if target.is_dir():
        files = sorted(list(target.glob("*.json")) + list(target.glob("*.csv")))
        files = [f for f in files if not f.name.endswith(".meta.json")]
    elif target.exists():
        files = [target]
    else:
        print(f"No fixtures found at {target}")
        return 2

    total_pass = total_fail = 0
    for f in files:
        profile, courses, expect = load_fixture(f)
        result = run_fixture(profile, courses)
        print(f"\n=== {profile.get('name', f.stem)}  ({f.name}, entering grade {profile['student_grade']}) ===")
        if show:
            print(f"  earned={result['credits']['earned']} attempted={result['credits']['attempted']} "
                  f"in_progress={result['credits']['in_progress']}")
            print(f"  GPA weighted={result['gpa']['weighted']} unweighted={result['gpa']['unweighted']}")
            for y, slots in result["plan"].items():
                picks = {s: (cs[0]["course_code"] if cs else "—") for s, cs in slots.items()}
                print(f"  {y}: {picks}")
            print("  graduation:", {r["requirement"]: r["status"] for r in result["graduation"]})
        checks = check_expect(result, expect)
        if not checks:
            print("  (no assertions — informational run)")
        for name, ok, detail in checks:
            print(f"  [{'PASS' if ok else 'FAIL'}] {name}  {('' if ok else '-> '+detail)}")
            total_pass += ok
            total_fail += (not ok)

    print(f"\n==== {total_pass} PASS, {total_fail} FAIL across {len(files)} fixture(s) ====")
    return 1 if total_fail else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
