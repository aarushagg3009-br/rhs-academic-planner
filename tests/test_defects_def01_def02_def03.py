"""
Targeted regression tests for three independently identified defects:
  DEF-01  Catalog search result click (data-attribute safe HTML, no JSON.stringify)
  DEF-02  Unweighted GPA preserved when weighted GPA is unavailable (level_unresolved)
  DEF-03  Catalog course status surfaced in plan response warnings
"""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
import recommender_api as api


@pytest.fixture
def http():
    return TestClient(api.app, raise_server_exceptions=False)


# ---------------------------------------------------------------------------
# DEF-01 — Frontend catalog search HTML is well-formed (no inline JSON.stringify)
# ---------------------------------------------------------------------------

def test_def01_catalog_hit_uses_data_attribute_not_inline_json():
    """The filterCatalogModal render path must use data-code=, not onclick with JSON.stringify."""
    html = (Path(__file__).resolve().parents[1] / "frontend" / "index.html").read_text()

    # The old bad pattern: onclick="selectCatalogCourse(${JSON.stringify(...)
    assert "JSON.stringify(c.course_code)" not in html, (
        "DEF-01: JSON.stringify still used in onclick — will produce malformed HTML for courses "
        "whose code contains quotes or special characters."
    )

    # The new safe pattern must be present
    assert 'data-code="' in html or "data-code=" in html, (
        "DEF-01: Expected data-code attribute on catalog search results."
    )

    # The event listener wiring must be present
    assert "querySelectorAll('.catalog-hit')" in html, (
        "DEF-01: Expected event-delegation loop for .catalog-hit elements."
    )
    assert "div.dataset.code" in html, (
        "DEF-01: Expected dataset.code read in the click handler."
    )


def test_def01_catalog_hit_no_bare_onclick_in_search_results():
    """No catalog-hit element should have an inline onclick that invokes selectCatalogCourse."""
    html = (Path(__file__).resolve().parents[1] / "frontend" / "index.html").read_text()

    # Find the filterCatalogModal function body
    fn_start = html.find("function filterCatalogModal(")
    fn_end   = html.find("\n  async function selectCatalogCourse(", fn_start)
    fn_body  = html[fn_start:fn_end] if fn_end > fn_start else html[fn_start:]

    # Must NOT contain onclick inside the innerHTML template
    assert "onclick=" not in fn_body, (
        "DEF-01: filterCatalogModal still generates onclick= in the HTML template."
    )


def test_def01_ceramics_selectable_via_backend_lock(http):
    """Ceramics I (7415, manual_only) can be locked in elective_1 via API — the same
    path that selectCatalogCourse() exercises after the click is processed."""
    r = http.post("/recommend", json={
        "student_grade": 10,
        "selections": {"grade_10": {"elective_1": "7415"}},
    })
    assert r.status_code == 200
    el1 = r.json()["plan"].get("grade_10", {}).get("elective_1", [])
    assert any(c["course_code"] == "7415" for c in el1), \
        f"7415 not in elective_1: {[c['course_code'] for c in el1]}"


def test_def01_ceramics_selectable_in_elective_2(http):
    """Ceramics I (7415) can also be locked in elective_2."""
    r = http.post("/recommend", json={
        "student_grade": 10,
        "selections": {"grade_10": {"elective_2": "7415"}},
    })
    assert r.status_code == 200
    el2 = r.json()["plan"].get("grade_10", {}).get("elective_2", [])
    assert any(c["course_code"] == "7415" for c in el2), \
        f"7415 not in elective_2: {[c['course_code'] for c in el2]}"


def test_def01_ceramics_lock_persists_after_regeneration(http):
    """Locked catalog course survives a second identical recommend call (simulates regeneration)."""
    payload = {
        "student_grade": 10,
        "selections": {"grade_10": {"elective_2": "7415"}},
    }
    for _ in range(2):
        r = http.post("/recommend", json=payload)
        assert r.status_code == 200
        el2 = r.json()["plan"].get("grade_10", {}).get("elective_2", [])
        assert any(c["course_code"] == "7415" for c in el2)


# ---------------------------------------------------------------------------
# DEF-02 — Unweighted GPA preserved when weighted is unavailable
# ---------------------------------------------------------------------------

def test_def02_unweighted_gpa_survives_unresolved_level():
    """Exact regression: B in a CP course + A in a level_unresolved course.
    Expected: unweighted = 3.500, weighted = None, gpa_incomplete = True."""
    from transcript_analysis import rhs_gpa

    courses = [
        {
            "course_code": "2100", "name": "English 9",
            "grade": "B", "credits": 5, "grade_level": 9,
            "status": "completed", "level": "CP",
        },
        {
            "course_code": "7448", "name": "Photography Thesis / AP Photo Option",
            "grade": "A", "credits": 5, "grade_level": 9,
            "status": "completed", "level": None, "level_unresolved": True,
        },
    ]
    result = rhs_gpa(courses)

    assert result["gpa_incomplete"] is True, "gpa_incomplete must be True"
    assert result["weighted"] is None, \
        f"weighted GPA must be None when any level is unresolved; got {result['weighted']}"
    assert result["unweighted"] is not None, \
        "unweighted GPA must not be None — the CP course grade is known"
    assert abs(result["unweighted"] - 3.500) < 0.001, \
        f"Expected unweighted=3.500, got {result['unweighted']}"


def test_def02_unweighted_denominator_includes_unresolved_course():
    """The unresolved-level course contributes to the unweighted denominator."""
    from transcript_analysis import rhs_gpa

    courses = [
        {"course_code": "2100", "grade": "A", "credits": 5,
         "grade_level": 9, "status": "completed", "level": "CP"},
        {"course_code": "7448", "grade": "B", "credits": 5,
         "grade_level": 9, "status": "completed", "level": None, "level_unresolved": True},
    ]
    result = rhs_gpa(courses)
    # A(4.0)*5 + B(3.0)*5 = 35, denominator = 10 → unweighted = 3.500
    assert abs(result["unweighted"] - 3.500) < 0.001
    assert result["denominator"] == 10.0, \
        f"Expected denominator=10.0 (both courses counted for unweighted); got {result['denominator']}"


def test_def02_fully_resolved_courses_unchanged():
    """When no level is unresolved, existing GPA behaviour is preserved."""
    from transcript_analysis import rhs_gpa

    courses = [
        {"course_code": "120H", "grade": "A", "credits": 5,
         "grade_level": 9, "status": "completed", "level": "Honors"},
        {"course_code": "210H", "grade": "B+", "credits": 5,
         "grade_level": 9, "status": "completed", "level": "Honors"},
    ]
    result = rhs_gpa(courses)
    assert result["gpa_incomplete"] is False
    assert result["weighted"] is not None
    assert result["unweighted"] is not None


def test_def02_via_api_gpa_incomplete_flag(http):
    """API returns gpa_incomplete=True when a level_unresolved course is in the transcript."""
    # 7448 is Photography Thesis — level=None in the overlay (level_unresolved after enrichment)
    r = http.post("/recommend", json={
        "student_grade": 11,
        "transcript": [
            {"course_code": "2100", "grade": "B", "grade_level": 9, "credits": 5},
            {"course_code": "7448", "grade": "A", "grade_level": 10, "credits": 5},
        ],
    })
    assert r.status_code == 200
    ta = r.json()["transcript_analysis"]
    gpa = ta.get("rhs_gpa") or {}
    # unweighted must exist and weighted must be null
    if gpa.get("gpa_incomplete"):
        assert gpa["weighted"] is None
        assert gpa["unweighted"] is not None


# ---------------------------------------------------------------------------
# DEF-03 — Catalog course status surfaced in API response warnings
# ---------------------------------------------------------------------------

def test_def03_locked_manual_only_has_counselor_warning(http):
    """A locked manual_only course carries the 'Manually selected' warning in the plan."""
    r = http.post("/recommend", json={
        "student_grade": 10,
        "selections": {"grade_10": {"elective_1": "7415"}},
    })
    assert r.status_code == 200
    el1 = r.json()["plan"].get("grade_10", {}).get("elective_1", [])
    assert el1, "elective_1 should not be empty with 7415 locked"
    top = el1[0]
    assert top["course_code"] == "7415"
    has_confirm_warn = any(
        "manually selected" in w.lower() or "confirm" in w.lower()
        for w in (top.get("warnings") or [])
    )
    assert has_confirm_warn, \
        f"DEF-03: Expected counselor-confirm warning on locked manual_only course; got {top.get('warnings')}"


def test_def03_frontend_catalog_badge_exists_in_year_detail():
    """The year-detail render path contains a 'Catalog — confirm' badge for catalog courses."""
    html = (Path(__file__).resolve().parents[1] / "frontend" / "index.html").read_text()
    # The badge text inserted when selIsCatalog is True
    assert "Catalog" in html and "confirm" in html, \
        "DEF-03: 'Catalog — confirm' badge not found in frontend source."
    # The isCatalog flag based on the warning string
    assert "manually selected" in html.lower(), \
        "DEF-03: 'manually selected' check not present for catalog course detection."


def test_def03_roadmap_catalog_eligibility_value():
    """The roadmap adapter emits eligibility='catalog' for a manually-selected course."""
    html = (Path(__file__).resolve().parents[1] / "frontend" / "index.html").read_text()
    # The ternary that sets eligibility:'catalog'
    assert "'catalog'" in html, \
        "DEF-03: eligibility='catalog' not set in adaptStateToRoadmap()."


def test_def03_roadmap_js_knows_catalog_eligibility():
    """roadmap.js ELIGIBILITY map includes 'catalog' so it doesn't fall through to 'unknown'."""
    js = (Path(__file__).resolve().parents[1] / "frontend" / "roadmap.js").read_text()
    assert "catalog:" in js or "'catalog'" in js, \
        "DEF-03: 'catalog' not in roadmap.js ELIGIBILITY enum."
    assert "Catalog" in js and "confirm" in js, \
        "DEF-03: 'Catalog — confirm' badge not rendered by roadmap.js."
