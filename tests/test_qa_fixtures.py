"""
Tests for the QA fixture loader and regression runner — ensures the headless
JSON/CSV regression path stays working.
"""
from pathlib import Path

from qa.transcript_fixtures import load_fixture, load_csv
from qa.qa_regression import run_fixture, check_expect

_FIX = Path(__file__).resolve().parent.parent / "qa" / "fixtures"


def test_load_csv_parses_courses():
    rows = load_csv(
        "# name: demo\ncourse_code,name,grade,grade_level,status,exam_taken,credits\n"
        "120H,Honors Biology,A,9,completed,false,6\n"
    )
    assert len(rows) == 1
    c = rows[0]
    assert c["course_code"] == "120H"
    assert c["grade"] == "A"
    assert c["grade_level"] == 9
    assert c["credits"] == 6.0
    assert c["status"] == "completed"
    assert c["exam_taken"] is False


def test_csv_meta_sets_profile():
    profile, courses, _ = load_fixture(_FIX / "grade9_honors.csv")
    assert profile["student_grade"] == 10
    assert profile["target_tier"] == "top20_30"
    assert "computer_science" in profile["career_tracks"]
    assert len(courses) == 5


def test_json_fixture_assertions_pass():
    # The committed T31 fixture must match the engine exactly.
    profile, courses, expect = load_fixture(_FIX / "t31_grade10_capstone.json")
    result = run_fixture(profile, courses)
    checks = check_expect(result, expect)
    assert checks, "fixture should have assertions"
    failed = [(n, d) for n, ok, d in checks if not ok]
    assert not failed, f"failing checks: {failed}"


def test_midyear_fixture_in_progress():
    profile, courses, expect = load_fixture(_FIX / "t31_midyear_grade10.json")
    result = run_fixture(profile, courses)
    assert result["latest_completed_grade"] == 9
    assert result["planning_start_grade"] == 11
    assert result["credits"]["in_progress"] == 21.0
    assert all(ok for _, ok, _ in check_expect(result, expect))
