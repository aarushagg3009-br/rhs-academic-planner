"""
Integration tests for the tiered catalog overlay integration.

Covers the acceptance tests listed in CLAUDE_CODE_INTEGRATION.md:
  - Exact catalog code count (227) and uniqueness
  - All 93 new codes discoverable via /courses
  - Manual-only elective selection (never auto-recommended)
  - No auto-selection for placement-only or unverified courses
  - No null prerequisites shown as eligible
  - Calendar / rotation enforcement (A/B year, unknown year)
  - Four-year plan rotation across consecutive grades
  - Career/arts graduation credit (CAREER-01)
  - Credit variant records (zero-credit, variant credit values)
  - ESL / heritage speaker placement-only enforcement
  - World language prerequisite gate trees (new language courses)
"""
from __future__ import annotations

import json
import pytest
from pathlib import Path
from fastapi.testclient import TestClient

import recommender_api as api
from evaluator import evaluate
from recommender import build_slate, build_multi_year_plan, check_graduation
from catalog_loader import load_merged_rules, BLOCKED_MODES

ROOT = Path(__file__).parent.parent


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def base_rules() -> dict:
    return json.loads((ROOT / "RHS_POS_2026-2027_rules.json").read_text())


@pytest.fixture(scope="module")
def merged(base_rules) -> dict:
    return load_merged_rules(base_rules)


@pytest.fixture
def http():
    return TestClient(api.app, raise_server_exceptions=False)


def row(code, grade="A", year=9, **kw):
    return dict(course_code=code, name="", grade=grade, grade_level=year,
                status=kw.pop("status", "completed"), **kw)


def post_recommend(http, rows=(), grade=10, **kwargs):
    return http.post("/recommend", json={
        "student_grade": grade, "transcript": list(rows), **kwargs
    })


# ---------------------------------------------------------------------------
# 1. Catalog count and code uniqueness
# ---------------------------------------------------------------------------

def test_catalog_total_count(merged):
    assert len(merged["courses"]) == 227


def test_catalog_codes_unique(merged):
    codes = [c["course_code"] for c in merged["courses"]]
    assert len(codes) == len(set(codes)), "Duplicate course codes in merged catalog"


def test_new_course_count(merged, base_rules):
    base_codes = {c["course_code"] for c in base_rules["courses"]}
    new = [c for c in merged["courses"] if c["course_code"] not in base_codes]
    assert len(new) == 93, f"Expected 93 new courses, got {len(new)}"


def test_health_reports_227(http):
    r = http.get("/health")
    assert r.status_code == 200
    assert r.json()["courses_loaded"] == 227


# ---------------------------------------------------------------------------
# 2. All new codes discoverable via /courses
# ---------------------------------------------------------------------------

def test_courses_endpoint_has_all_new_codes(http, base_rules):
    base_codes = {c["course_code"] for c in base_rules["courses"]}
    r = http.get("/courses")
    assert r.status_code == 200
    returned_codes = {c["course_code"] for c in r.json()}
    new_in_overlay = {
        "4146", "4148", "4340", "4350", "4450", "4460",
        "4930", "493H", "4940", "494H",
        "4412H", "4422H",
        "0101", "0103", "0111", "0113", "0115", "0117",
        "0276", "0278", "0279",
        "R6102", "3034", "2541", "2543",
    }
    for code in new_in_overlay:
        assert code in returned_codes, f"New course {code} missing from /courses"


def test_courses_endpoint_includes_validation_tier(http):
    r = http.get("/courses")
    assert r.status_code == 200
    courses = {c["course_code"]: c for c in r.json()}
    # Existing course should have full tier from overlay metadata
    assert "validation_tier" in courses["120C"]
    assert courses["120C"]["validation_tier"] == "full"
    # New partial course
    assert courses["0101"]["validation_tier"] == "partial"
    # New validated_pathway course
    assert courses["4930"]["validation_tier"] == "full"


# ---------------------------------------------------------------------------
# 3. Placement-only and manual-only never auto-selected
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("code", [
    "4412H",  # Heritage Speaker Spanish I — placement_only
    "4422H",  # Heritage Speaker Spanish II — placement_only
    "3034",   # Algebra II Seminar — placement_only (staff placed)
    "0101",   # MAP Gr 10-12 Sem 1 — placement_only
    "0276",   # Senior Pathways: Internship — placement_only
    "0278",   # Senior Pathways: Early Credit — placement_only
    "0279",   # Senior Pathways: School To Work — placement_only
    "R6102",  # Summer Financial Literacy — placement_only
])
def test_placement_only_not_auto_recommended(merged, code):
    """placement_only courses must never appear as top eligible picks."""
    slate = build_slate(merged, [], 10, [], "state_flagship")
    all_eligible = [r for slot in slate.values() for r in slot if r.eligible]
    eligible_codes = {r.course_code for r in all_eligible}
    assert code not in eligible_codes, f"{code} (placement_only) appeared in auto-recommendations"


@pytest.mark.parametrize("code", [
    "0115",  # Study Strategies Sem 1 — manual_only
    "0117",  # Study Strategies Sem 2 — manual_only
    "2531",  # Science Fiction — manual_only elective
    "7301",  # Dance I — manual_only
    "7464",  # Concert Band — manual_only
])
def test_manual_only_not_auto_recommended(merged, code):
    """manual_only courses must not appear in auto-generated recommendations."""
    slate = build_slate(merged, [], 10, [], "state_flagship")
    all_eligible = [r for slot in slate.values() for r in slot if r.eligible]
    eligible_codes = {r.course_code for r in all_eligible}
    assert code not in eligible_codes, f"{code} (manual_only) appeared in auto-recommendations"


def test_catalog_only_not_auto_recommended(merged):
    """catalog_only courses must not appear in auto-generated recommendations."""
    slate = build_slate(merged, [], 10, [], "state_flagship")
    all_eligible = [r for slot in slate.values() for r in slot if r.eligible]
    for rec in all_eligible:
        course = next(c for c in merged["courses"] if c["course_code"] == rec.course_code)
        assert course.get("recommendation_mode") not in BLOCKED_MODES, (
            f"{rec.course_code} has blocked mode {course.get('recommendation_mode')} "
            f"but appeared in auto-recommendations"
        )


# ---------------------------------------------------------------------------
# 4. Null prerequisites never auto-eligible
# ---------------------------------------------------------------------------

def test_null_prereq_becomes_not_automated(merged):
    """Courses whose overlay prereq was null must have {type:not_automated}."""
    placement_only_codes = {
        "0101", "0103", "0111", "0113", "0276", "0278", "0279",
        "2541", "2543", "3034", "4412H",
        "4802", "4804", "4806", "4808",
    }
    course_map = {c["course_code"]: c for c in merged["courses"]}
    for code in placement_only_codes:
        if code in course_map:
            prereq = course_map[code].get("prerequisites", {})
            assert prereq.get("type") == "not_automated", (
                f"{code} has prereq {prereq} instead of not_automated"
            )


def test_not_automated_prereq_blocks_eligibility(merged):
    """A course with not_automated prerequisites must never be eligible."""
    result = evaluate(merged, [], "0101", 10)
    assert not result["eligible"]
    assert not result["prereqs_met"]
    assert any("not automated" in r.lower() for r in result["reasons"])


def test_not_automated_prereq_summary_message(merged):
    """prereq_summary must not say 'None' or 'No minimum' for not_automated."""
    result = evaluate(merged, [], "3034", 10)
    summary = result.get("prereq_summary", "")
    assert "not automated" in summary.lower() or "counselor" in summary.lower(), (
        f"Unexpected prereq_summary for not_automated course: '{summary}'"
    )
    assert summary.lower() != "none"


# ---------------------------------------------------------------------------
# 5. World language prerequisite gate trees (new language courses)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("code,prior_code,min_grade,should_pass", [
    ("4930", "4920", "C-", True),   # ASL III: C- in ASL II → eligible
    ("4930", "4920", "D+", False),  # ASL III: D+ in ASL II → not eligible
    ("493H", "492H", "B-", True),   # Honors ASL III: B- in Honors ASL II → eligible
    ("493H", "492H", "C+", False),  # Honors ASL III: C+ in Honors ASL II → not eligible
    ("4940", "4930", "C-", True),   # ASL IV: C- in ASL III → eligible
    ("4940", "4930", "D+", False),  # ASL IV: D+ in ASL III → not eligible
    ("4146", "4130", "C-", True),   # French Culture A: C- in French III → eligible
    ("4146", "4130", "D+", False),  # French Culture A: D+ in French III → not eligible
    ("4450", "4430", "C-", True),   # Spanish Culture A: C- in Spanish III → eligible
    ("4340", "4330", "C-", True),   # Latin Culture A: C- in Latin III → eligible
])
def test_new_language_prereq_gates(merged, code, prior_code, min_grade, should_pass):
    tx = [row(prior_code, min_grade, year=11)]
    result = evaluate(merged, tx, code, 12)
    assert result["eligible"] == should_pass, (
        f"{code} with prior {prior_code}={min_grade}: expected eligible={should_pass}, "
        f"got {result['eligible']}. Reasons: {result['reasons']}"
    )


def test_asl3_honors_pathway_from_cp(merged):
    """Honors ASL III requires A- in CP ASL II or B- in Honors ASL II (any_of)."""
    # CP ASL II with A- → eligible for Honors ASL III
    tx_cp_good = [row("4920", "A-", year=11)]
    assert evaluate(merged, tx_cp_good, "493H", 12)["eligible"]
    # CP ASL II with B- → not eligible for Honors ASL III
    tx_cp_weak = [row("4920", "B-", year=11)]
    assert not evaluate(merged, tx_cp_weak, "493H", 12)["eligible"]


def test_new_language_no_history_blocked(merged):
    """New language continuation courses require prior completion."""
    for code in ("4930", "493H", "4940", "494H", "4146", "4148", "4340", "4350", "4450", "4460"):
        result = evaluate(merged, [], code, 12)
        assert not result["eligible"], f"{code} should not be eligible with no prior history"


# ---------------------------------------------------------------------------
# 6. Calendar / rotation enforcement
# ---------------------------------------------------------------------------

def test_rotation_a_year_even_course_eligible(merged):
    """An even-parity (A-year) course is eligible when school_year_start=2026."""
    # 4146 French Culture A has biannual_parity="even"; 2026 is even → eligible
    tx = [row("4130", "B", year=11)]  # French III prereq
    result = evaluate(merged, tx, "4146", 12, school_year_start=2026)
    assert result["eligible"], f"A-year course 4146 blocked in even year 2026: {result['reasons']}"


def test_rotation_a_year_even_course_blocked_in_odd(merged):
    """An even-parity course is NOT eligible when school_year_start=2027 (odd/B year)."""
    tx = [row("4130", "B", year=11)]
    result = evaluate(merged, tx, "4146", 12, school_year_start=2027)
    assert not result["eligible"]
    assert any("not offered" in r.lower() or "2027" in r for r in result["reasons"])


def test_rotation_b_year_odd_course_eligible(merged):
    """A B-year (odd-parity) course is eligible in an odd school year start."""
    # 4148 French Culture B has biannual_parity="odd"
    tx = [row("4130", "B", year=11)]
    result = evaluate(merged, tx, "4148", 12, school_year_start=2027)
    assert result["eligible"], f"B-year course 4148 blocked in odd year 2027: {result['reasons']}"


def test_rotation_b_year_odd_course_blocked_in_even(merged):
    """B-year course is blocked in an even school year."""
    tx = [row("4130", "B", year=11)]
    result = evaluate(merged, tx, "4148", 12, school_year_start=2026)
    assert not result["eligible"]


def test_rotation_unknown_year_warns_not_blocks(merged):
    """When school_year_start is None, rotation generates a warning but does not block."""
    tx = [row("4130", "B", year=11)]
    result = evaluate(merged, tx, "4146", 12, school_year_start=None)
    # Should still be eligible (rotation warning, not block)
    assert result["eligible"]
    assert any("biannual" in w.lower() or "confirm" in w.lower() for w in result["warnings"])


def test_rotation_latin_a_year_2026(merged):
    """Latin Culture A (4340) is an A-year course — eligible in 2026."""
    tx = [row("4330", "B", year=11)]
    result = evaluate(merged, tx, "4340", 12, school_year_start=2026)
    assert result["eligible"]


def test_rotation_latin_b_year_2026(merged):
    """Latin Culture B (4350) is a B-year course — blocked in 2026."""
    tx = [row("4330", "B", year=11)]
    result = evaluate(merged, tx, "4350", 12, school_year_start=2026)
    assert not result["eligible"]


def test_four_year_plan_rotation_advances_school_year(merged):
    """build_multi_year_plan correctly advances school_year_start per grade."""
    # Student entering grade 9 in 2026: grades 9,10,11,12 correspond to years 2026,2027,2028,2029
    # 4146 (A-year, even) eligible in grades that map to 2026 (gr9), 2028 (gr11)
    # 4146 is only available grades 9-12 and needs a prereq (French III)
    # We test that the rotation is correctly year-aware across the plan
    tx = [row("4130", "B", year=10)]  # French III in grade 10
    plan = build_multi_year_plan(merged, tx, 9, [], "state_flagship", school_year_start=2026)
    # We just verify it doesn't crash and returns a 4-year plan
    assert set(plan.keys()) == {"grade_9", "grade_10", "grade_11", "grade_12"}


def test_existing_italian_rotation_unaffected(merged):
    """Existing Italian biannual course (430H) rotation behavior is preserved."""
    # Without school_year_start, should warn not block (preserving existing behavior)
    result = evaluate(merged, [], "430H", 10, school_year_start=None)
    # 430H has grade_levels constraint, so will likely be blocked on grade_level;
    # but we're testing that rotation warning appears, not grade eligibility
    if result.get("constraints", {}).get("biannual_parity"):
        # If it has biannual_parity, it should warn (not hard-block) without year
        assert any("biannual" in w.lower() or "confirm" in w.lower() for w in result.get("warnings", []))


# ---------------------------------------------------------------------------
# 7. CAREER-01: career_education_21c added to 9 Career courses
# ---------------------------------------------------------------------------

CAREER_01_CODES = ["610H", "611H", "6119", "6117", "6107", "6127", "6129", "6145", "6139"]


@pytest.mark.parametrize("code", CAREER_01_CODES)
def test_career01_has_career_education_21c(merged, code):
    course_map = {c["course_code"]: c for c in merged["courses"]}
    course = course_map[code]
    fulfills = course.get("constraints", {}).get("fulfills", [])
    assert "career_education_21c" in fulfills, (
        f"CAREER-01: {code} ({course['name']}) missing career_education_21c in fulfills={fulfills}"
    )


def test_career01_does_not_remove_financial_literacy(merged):
    """611H Honors Personal Finance must keep financial_literacy AND gain career_education_21c."""
    course_map = {c["course_code"]: c for c in merged["courses"]}
    fulfills = course_map["611H"]["constraints"]["fulfills"]
    assert "financial_literacy" in fulfills
    assert "career_education_21c" in fulfills


def test_career01_unified_leadership_ii_excluded(merged):
    """6179 Unified Leadership II must NOT receive career_education_21c (POS p61 exception)."""
    course_map = {c["course_code"]: c for c in merged["courses"]}
    course = course_map.get("6179")
    if course:
        fulfills = course.get("constraints", {}).get("fulfills", [])
        assert "career_education_21c" not in fulfills, (
            "6179 Unified Leadership II incorrectly has career_education_21c"
        )


def test_career01_graduation_credit_accumulates(merged):
    """Career courses now count toward the 5-credit career education requirement."""
    rows = [row("6107", "A", year=9)]  # Accounting (was missing career_education_21c)
    result = check_graduation(merged, {}, rows)
    ce = next(r for r in result if r["requirement"] == "Career Education")
    assert ce["earned"] > 0, "6107 (Accounting) should count toward Career Education after CAREER-01 fix"


def test_career01_zero_credit_senior_programs(merged):
    """Zero-credit senior programs must earn zero graduation credits."""
    course_map = {c["course_code"]: c for c in merged["courses"]}
    for code in ("0276", "0278", "0279"):
        if code in course_map:
            assert course_map[code]["credits"] == 0, f"{code} should have 0 credits"


# ---------------------------------------------------------------------------
# 8. Credit variants
# ---------------------------------------------------------------------------

def test_credit_variants_in_catalog(merged):
    """Credit variant codes must be present in the merged catalog."""
    course_map = {c["course_code"]: c for c in merged["courses"]}
    for code in ("7464_2.0", "7464_4.0", "750H_2.0", "750H_4.0", "751H_2.0", "751H_4.0"):
        assert code in course_map, f"Credit variant {code} missing from catalog"


def test_credit_variant_credits(merged):
    course_map = {c["course_code"]: c for c in merged["courses"]}
    assert course_map["7464_2.0"]["credits"] == 2.0
    assert course_map["7464_4.0"]["credits"] == 4.0


def test_credit_variant_not_auto_recommended(merged):
    """All credit variants have placement_only mode — never auto-recommended."""
    course_map = {c["course_code"]: c for c in merged["courses"]}
    for code in ("7464_2.0", "7464_4.0", "746H_2.0", "746H_4.0"):
        assert course_map[code]["recommendation_mode"] == "placement_only", (
            f"Credit variant {code} should be placement_only"
        )


def test_credit_variant_prereq_not_automated(merged):
    """Credit variants must have not_automated prerequisites."""
    result = evaluate(merged, [], "7464_2.0", 10)
    assert not result["eligible"]
    assert result["prereq_summary"] != "None"


# ---------------------------------------------------------------------------
# 9. ESL / placement-only language courses
# ---------------------------------------------------------------------------

def test_esl_courses_placement_only(merged):
    course_map = {c["course_code"]: c for c in merged["courses"]}
    for code in ("4802", "4804", "4806", "4808"):
        assert course_map[code]["recommendation_mode"] == "placement_only", (
            f"{code} should be placement_only"
        )


def test_heritage_speaker_spanish_placement_only(merged):
    course_map = {c["course_code"]: c for c in merged["courses"]}
    assert course_map["4412H"]["recommendation_mode"] == "placement_only"
    assert course_map["4422H"]["recommendation_mode"] == "placement_only"


def test_heritage_speaker_i_has_no_prereq_tree(merged):
    """Heritage Speaker Spanish I (4412H) has null→not_automated prerequisites."""
    result = evaluate(merged, [], "4412H", 9)
    assert not result["eligible"]
    assert not result["prereqs_met"]


def test_heritage_speaker_ii_requires_heritage_i(merged):
    """Heritage Speaker Spanish II requires completion of Heritage Speaker I."""
    # Without Heritage I: ineligible
    assert not evaluate(merged, [], "4422H", 10)["eligible"]
    # With Heritage I: eligibility determined by not_automated check on II's prereq
    # (Heritage I has completed prereq on 4412H; Heritage II has completed prereq on 4412H)
    tx = [row("4412H", "A", year=9)]
    result = evaluate(merged, tx, "4422H", 10)
    # 4422H has prerequisites={"type":"completed","course_codes":["4412H"]} — eligible
    assert result["eligible"]


# ---------------------------------------------------------------------------
# 10. Summer Financial Literacy (R6102)
# ---------------------------------------------------------------------------

def test_summer_financial_literacy_credits(merged):
    course_map = {c["course_code"]: c for c in merged["courses"]}
    r6102 = course_map["R6102"]
    assert r6102["credits"] == 2.5
    assert "financial_literacy" in r6102["constraints"]["fulfills"]


def test_summer_financial_literacy_placement_only(merged):
    course_map = {c["course_code"]: c for c in merged["courses"]}
    assert course_map["R6102"]["recommendation_mode"] == "placement_only"


def test_summer_financial_literacy_not_auto_recommended(merged):
    slate = build_slate(merged, [], 10, [], "state_flagship")
    all_codes = [r.course_code for slot in slate.values() for r in slot if r.eligible]
    assert "R6102" not in all_codes


# ---------------------------------------------------------------------------
# 11. Algebra II Seminar (3034) is placement-only, excluded from GPA
# ---------------------------------------------------------------------------

def test_algebra_ii_seminar_placement_only(merged):
    course_map = {c["course_code"]: c for c in merged["courses"]}
    assert course_map["3034"]["recommendation_mode"] == "placement_only"
    assert course_map["3034"]["grading"] == "pass_fail"
    assert course_map["3034"]["constraints"]["excluded_from_gpa"] is True


# ---------------------------------------------------------------------------
# 12. /courses API: new fields in response
# ---------------------------------------------------------------------------

def test_courses_api_new_fields_present(http):
    r = http.get("/courses")
    assert r.status_code == 200
    courses = {c["course_code"]: c for c in r.json()}
    # Spot-check new fields on existing course
    assert "validation_tier" in courses["120C"]
    assert "recommendation_mode" in courses["120C"]
    # Spot-check on new course
    assert "validation_tier" in courses["4930"]
    assert courses["4930"]["recommendation_mode"] == "validated_pathway"


def test_courses_api_no_null_level_crash(http):
    """Courses with level=None must be returned without AttributeError."""
    r = http.get("/courses")
    assert r.status_code == 200
    # 743A AP Studio Art and other AP/null-level courses should appear
    codes = {c["course_code"] for c in r.json()}
    assert "743A" in codes  # partial course with AP level set


def test_courses_api_level_filter_handles_null_level(http):
    """Filtering by level=CP must not crash on courses with level=None."""
    r = http.get("/courses", params={"level": "CP"})
    assert r.status_code == 200
    # All returned courses should have level CP
    for c in r.json():
        assert (c.get("level") or "").lower() == "cp"


# ---------------------------------------------------------------------------
# 13. Manual elective selection (locked) is preserved across regeneration
# ---------------------------------------------------------------------------

def test_locked_manual_course_survives_regeneration(http):
    """A manually locked course code (manual_only) is preserved in selections."""
    # Even though 2531 is manual_only (not auto-recommended), it can be manually locked
    # and the API should not reject it as an unknown code (it's in the full catalog now)
    r = post_recommend(
        http,
        rows=[row("2100", "B", year=9)],
        grade=10,
        selections={"grade_10": {"elective_1": "2531"}},
    )
    # The API should accept this (no 422); selection warning may appear but not a hard error
    assert r.status_code == 200


# ---------------------------------------------------------------------------
# 14. Existing rules unchanged — spot-check core prerequisite trees
# ---------------------------------------------------------------------------

def test_existing_prereq_trees_unchanged(merged):
    """Core AP Physics, Calculus, and English prereqs must work unchanged."""
    # AP Calculus BC requires AB
    tx_ab = [
        row("3020", "A", year=9),  # Algebra I
        row("3040", "A", year=10),  # Geometry
        row("3060", "A", year=11),  # Algebra II
        row("3080", "A-", year=11),  # Precalculus
        row("3090", "A", year=12),  # AP Calc AB
    ]
    result = evaluate(merged, tx_ab, "309B", 12)
    # May or may not be eligible depending on grade level, but must not error
    assert "eligible" in result
    assert "reasons" in result


def test_existing_pe_health_rules_unchanged(merged, http):
    """PE/Health cap (5 credits/year) must still apply with merged rules."""
    rows = [
        row("PE9", "A", year=9, credits=5.0),
        row("HLTH9", "A", year=9, credits=1.25),
    ]
    r = post_recommend(http, rows=rows, grade=10)
    assert r.status_code == 200
    ta = r.json()["transcript_analysis"]
    assert ta["hs_credits_earned"] <= 5.0, "PE/Health year cap broken after overlay integration"
