"""
Unit tests for transcript_analysis.py — RHS GPA, HS credits, and the
three-tier course-status model (completed / in-progress / planned).
"""
from transcript_analysis import (
    hs_credits, rhs_gpa, latest_completed_grade, current_grade_level,
    planning_start_grade, classify_courses, is_in_progress,
)

# A junior mid-year: grade 10 completed, grade 11 in progress.
JUNIOR = [
    {"course_code": "220H", "grade": "A",  "grade_level": 10, "credits": 5, "level": "Honors", "status": "completed"},
    {"course_code": "306H", "grade": "A",  "grade_level": 10, "credits": 5, "level": "Honors", "status": "completed"},
    {"course_code": "230A", "grade": "B+", "grade_level": 11, "credits": 5, "level": "AP",     "status": "in_progress"},
    {"course_code": "308H", "grade": "A-", "grade_level": 11, "credits": 5, "level": "Honors", "status": "in_progress"},
]


def test_in_progress_credits_not_earned():
    cr = hs_credits(JUNIOR)
    assert cr["attempted"] == 20.0
    assert cr["earned"] == 10.0          # only completed grade-10 work
    assert cr["in_progress"] == 10.0     # grade-11 pending


def test_failed_course_earns_nothing():
    tx = [{"course_code": "3020", "grade": "E", "grade_level": 9, "credits": 5, "status": "completed"}]
    cr = hs_credits(tx)
    assert cr["attempted"] == 5.0
    assert cr["earned"] == 0.0


def test_official_gpa_excludes_in_progress():
    official = rhs_gpa(JUNIOR)
    provisional = rhs_gpa(JUNIOR, include_in_progress=True)
    assert official["denominator"] == 10.0       # completed only
    assert provisional["denominator"] == 20.0    # includes in-progress


def test_grade_level_helpers():
    assert latest_completed_grade(JUNIOR) == 10   # highest completed
    assert current_grade_level(JUNIOR) == 11      # includes in-progress
    assert planning_start_grade(JUNIOR) == 12     # plan the next year


def test_classify_courses():
    groups = classify_courses(JUNIOR)
    assert set(groups["completed"]) == {"220H", "306H"}
    assert set(groups["in_progress"]) == {"230A", "308H"}


def test_status_defaults_to_completed():
    assert is_in_progress({"course_code": "2100", "grade": "B"}) is False
    assert is_in_progress({"course_code": "2100", "grade": "B", "status": "in_progress"}) is True
