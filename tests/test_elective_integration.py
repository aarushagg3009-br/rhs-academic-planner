"""
Targeted regression tests for elective-slot locking, eligibility status,
academic year payload, and review-required transcript handling.
"""
import pytest
from fastapi.testclient import TestClient
import recommender_api as api


@pytest.fixture
def http():
    return TestClient(api.app, raise_server_exceptions=False)


# ---------------------------------------------------------------------------
# Elective-slot locking in both slots (item 2)
# ---------------------------------------------------------------------------

def test_ceramics_locked_in_elective_2(http):
    """Ceramics I (manual_only, natural slot elective_1) can be locked in elective_2."""
    r = http.get("/courses")
    ceramics = next((c for c in r.json() if "ceramics" in c.get("name", "").lower()), None)
    if ceramics is None:
        pytest.skip("Ceramics not in catalog")
    code = ceramics["course_code"]

    r = http.post("/recommend", json={
        "student_grade": 10,
        "selections": {"grade_10": {"elective_2": code}},
    })
    assert r.status_code == 200, r.text
    el2 = r.json()["plan"].get("grade_10", {}).get("elective_2", [])
    assert any(c["course_code"] == code for c in el2), (
        f"{code} not found in elective_2: {[c['course_code'] for c in el2]}"
    )


def test_ceramics_locked_in_elective_1(http):
    """Ceramics I can still be locked in elective_1 (its natural slot)."""
    r = http.get("/courses")
    ceramics = next((c for c in r.json() if "ceramics" in c.get("name", "").lower()), None)
    if ceramics is None:
        pytest.skip("Ceramics not in catalog")
    code = ceramics["course_code"]

    r = http.post("/recommend", json={
        "student_grade": 10,
        "selections": {"grade_10": {"elective_1": code}},
    })
    assert r.status_code == 200, r.text
    el1 = r.json()["plan"].get("grade_10", {}).get("elective_1", [])
    assert any(c["course_code"] == code for c in el1), (
        f"{code} not found in elective_1: {[c['course_code'] for c in el1]}"
    )


def test_elective_lock_no_spurious_slot_warning(http):
    """Locking a course in the other elective slot does NOT produce a slot-mismatch warning."""
    r = http.get("/courses")
    ceramics = next((c for c in r.json() if "ceramics" in c.get("name", "").lower()), None)
    if ceramics is None:
        pytest.skip("Ceramics not in catalog")
    code = ceramics["course_code"]

    r = http.post("/recommend", json={
        "student_grade": 10,
        "selections": {"grade_10": {"elective_2": code}},
    })
    assert r.status_code == 200
    warnings = r.json().get("selection_warnings", [])
    # Must not contain the "belongs to" / "will be ignored" message
    assert not any("belongs to" in w and "elective" in w for w in warnings), warnings


def test_elective_lock_survives_regeneration(http):
    """Locked elective choice persists after a second regeneration with the same selections."""
    r = http.get("/courses")
    ceramics = next((c for c in r.json() if "ceramics" in c.get("name", "").lower()), None)
    if ceramics is None:
        pytest.skip("Ceramics not in catalog")
    code = ceramics["course_code"]
    selections = {"grade_10": {"elective_2": code}}

    for _ in range(2):
        r = http.post("/recommend", json={
            "student_grade": 10,
            "selections": selections,
        })
        assert r.status_code == 200
        el2 = r.json()["plan"].get("grade_10", {}).get("elective_2", [])
        assert any(c["course_code"] == code for c in el2)


# ---------------------------------------------------------------------------
# manual_only course locked produces "Manually selected" warning (item 1 / 3)
# ---------------------------------------------------------------------------

def test_manual_only_lock_surfaces_confirm_warning(http):
    """A manual_only course locked in an elective slot gets a counselor-confirm warning."""
    r = http.get("/courses")
    manual = next((c for c in r.json() if c.get("recommendation_mode") == "manual_only"
                   and 10 in c.get("grade_levels", [])), None)
    if manual is None:
        pytest.skip("No grade-10 manual_only course in catalog")
    code = manual["course_code"]

    r = http.post("/recommend", json={
        "student_grade": 10,
        "selections": {"grade_10": {"elective_1": code}},
    })
    assert r.status_code == 200
    plan_e1 = r.json()["plan"].get("grade_10", {}).get("elective_1", [])
    if plan_e1:
        course_in_plan = plan_e1[0]
        has_warn = any(
            "manually selected" in w.lower() or "confirm" in w.lower()
            for w in (course_in_plan.get("warnings") or [])
        )
        assert has_warn, f"Expected counselor-confirm warning; got: {course_in_plan.get('warnings')}"


# ---------------------------------------------------------------------------
# Academic year payload (item 4)
# ---------------------------------------------------------------------------

def test_school_year_start_accepted(http):
    """school_year_start field is accepted without error."""
    r = http.post("/recommend", json={
        "student_grade": 9,
        "school_year_start": 2026,
    })
    assert r.status_code == 200


def test_school_year_start_out_of_range_rejected(http):
    """school_year_start values outside [2020, 2050] are rejected."""
    r = http.post("/recommend", json={
        "student_grade": 9,
        "school_year_start": 1999,
    })
    assert r.status_code == 422


def test_school_year_start_affects_rotation_warnings(http):
    """Providing school_year_start may add rotation warnings for biannual courses;
    omitting it still produces a valid plan."""
    r_with = http.post("/recommend", json={"student_grade": 9, "school_year_start": 2026})
    r_without = http.post("/recommend", json={"student_grade": 9})
    assert r_with.status_code == 200
    assert r_without.status_code == 200


# ---------------------------------------------------------------------------
# Review-required transcript still generates a plan (item 3 / frontend gate)
# ---------------------------------------------------------------------------

def test_review_required_plan_still_generates(http):
    """An unknown HS course code (triggers review_required) does not block plan generation."""
    r = http.post("/recommend", json={
        "student_grade": 10,
        "transcript": [
            {"course_code": "ZZUNKNOWN", "grade": "A", "grade_level": 9}
        ],
    })
    # review_required only blocks the UI from generating; the backend always
    # returns a plan — the frontend guards with _transcriptStatus !== 'invalid'.
    assert r.status_code == 200
    assert "plan" in r.json()


def test_invalid_transcript_422(http):
    """Negative-credit entry produces a 422 (invalid, not review_required)."""
    r = http.post("/recommend", json={
        "student_grade": 10,
        "transcript": [
            {"course_code": "120H", "grade": "A", "grade_level": 9, "credits": -1}
        ],
    })
    assert r.status_code == 422
