"""
transcript_analysis.py
RHS GPA and high-school credit accounting for cumulative transcripts.

Implements the Ridge High School Program of Studies (p.11) GPA convention:
  - Weighted quality points by level: CP / Enriched share the base table;
    Honors adds +0.67; AP adds +1.00. A+ = 4.33 (CP), 5.00 (Honors), 5.33 (AP).
  - Unweighted GPA uses the base (CP) table for every course.
  - A failing grade "E" earns 0 quality points AND 0 credit.
  - Physical Education and Pass/Fail courses are EXCLUDED from the GPA
    (neither quality points nor denominator); graded Health IS included.
  - Denominator = attempted credits of GPA-eligible courses.
  - Grade-8 / middle-school courses never count toward HS GPA or HS credits.
"""
from __future__ import annotations

# RHS p.11 quality-point tables. Each level has its own explicit table that
# steps by ~0.33. CP A+ = 4.33, Honors A+ = 5.00, AP A+ = 5.33.
_CP_POINTS: dict[str, float] = {
    "A+": 4.33, "A": 4.00, "A-": 3.67,
    "B+": 3.33, "B": 3.00, "B-": 2.67,
    "C+": 2.33, "C": 2.00, "C-": 1.67,
    "D+": 1.33, "D": 1.00, "D-": 0.67,
    "E": 0.00, "F": 0.00,
}
_HONORS_POINTS: dict[str, float] = {
    "A+": 5.00, "A": 4.67, "A-": 4.33,
    "B+": 4.00, "B": 3.67, "B-": 3.33,
    "C+": 3.00, "C": 2.67, "C-": 2.33,
    "D+": 2.00, "D": 1.67, "D-": 1.33,
    "E": 0.00, "F": 0.00,
}
_AP_POINTS: dict[str, float] = {
    "A+": 5.33, "A": 5.00, "A-": 4.67,
    "B+": 4.33, "B": 4.00, "B-": 3.67,
    "C+": 3.33, "C": 3.00, "C-": 2.67,
    "D+": 2.33, "D": 2.00, "D-": 1.67,
    "E": 0.00, "F": 0.00,
}
# Enriched is weighted on the CP scale per RHS convention.
_LEVEL_TABLE = {
    "CP": _CP_POINTS, "Enriched": _CP_POINTS,
    "Honors": _HONORS_POINTS, "AP": _AP_POINTS,
}

# Kept for the unweighted calculation (CP table for every course).
_BASE_POINTS = _CP_POINTS

_FAILING = {"E", "F"}
_PASS_FAIL_GRADES = {"P", "F/P", "PASS", "FAIL"}


def _is_pe(course: dict) -> bool:
    """PE is excluded from GPA; graded Health is included."""
    dept = (course.get("department") or "").lower()
    name = (course.get("name") or "").lower()
    code = (course.get("course_code") or "").upper()
    if "health" in name:          # Health is graded and included
        return False
    if "physical education" in dept or "physical education" in name:
        return True
    # Synthetic PE marking-period codes (PE9-1, PE10-2, MS-PE, etc.)
    if code.startswith("PE") or code == "MS-PE":
        return True
    if "driver education" in name or "project adventure" in name:
        return True
    if "fitness" in name or ("sport" in name and "sports and entertainment" not in name):
        return True
    return False


def _is_pass_fail(course: dict) -> bool:
    grading = (course.get("grading") or "").lower()
    if grading in ("pass_fail", "p/f", "pass/fail"):
        return True
    return bool(course.get("constraints", {}).get("excluded_from_gpa"))


def _hs_courses(courses: list[dict]) -> list[dict]:
    """Return only high-school courses (grade_level >= 9)."""
    out = []
    for c in courses:
        try:
            gl = int(c.get("grade_level") or 0)
        except (TypeError, ValueError):
            gl = 0
        if gl >= 9:
            out.append(c)
    return out


def hs_credits(courses: list[dict]) -> dict:
    """
    Return HS credit totals.
      attempted — all HS course credits
      earned    — attempted minus failing (E/F) courses
    Grade-8 courses are excluded.
    """
    attempted = 0.0
    earned = 0.0
    for c in _hs_courses(courses):
        cr = float(c.get("credits") or 0)
        attempted += cr
        grade = str(c.get("grade", "")).strip().upper()
        if grade not in _FAILING:
            earned += cr
    return {"attempted": round(attempted, 2), "earned": round(earned, 2)}


def rhs_gpa(courses: list[dict]) -> dict:
    """
    Compute RHS weighted and unweighted GPA over HS, GPA-eligible courses.

    Returns dict:
      weighted, unweighted          — rounded to 3 decimals (None if no credits)
      denominator                   — attempted GPA-eligible credits
      weighted_quality_points
      unweighted_quality_points
    """
    denom = 0.0
    w_qp = 0.0
    u_qp = 0.0
    for c in _hs_courses(courses):
        if _is_pe(c) or _is_pass_fail(c):
            continue
        grade = str(c.get("grade", "")).strip().upper()
        if grade not in _CP_POINTS:
            continue  # unrecognised grade — skip (validated elsewhere)
        cr = float(c.get("credits") or 0)
        if cr <= 0:
            continue
        level = course_level(c)
        table = _LEVEL_TABLE.get(level, _CP_POINTS)
        weighted_pts = 0.0 if grade in _FAILING else table[grade]
        unweighted_pts = 0.0 if grade in _FAILING else _CP_POINTS[grade]
        denom += cr
        w_qp += weighted_pts * cr
        u_qp += unweighted_pts * cr

    if denom == 0:
        return {
            "weighted": None, "unweighted": None, "denominator": 0.0,
            "weighted_quality_points": 0.0, "unweighted_quality_points": 0.0,
        }
    return {
        "weighted": round(w_qp / denom, 3),
        "unweighted": round(u_qp / denom, 3),
        "denominator": round(denom, 2),
        "weighted_quality_points": round(w_qp, 2),
        "unweighted_quality_points": round(u_qp, 2),
    }


def course_level(course: dict) -> str:
    """Infer the weighting level (AP/Honors/Enriched/CP) from code or name."""
    if course.get("level"):
        return course["level"]
    code = (course.get("course_code") or "").upper()
    name = (course.get("name") or "").lower()
    if code.endswith("A") or name.startswith("ap "):
        return "AP"
    if code.endswith("H") or "honors" in name:
        return "Honors"
    if "enriched" in name:
        return "Enriched"
    return "CP"


def latest_completed_grade(courses: list[dict]) -> int:
    """Return the highest grade_level present among HS courses (9 if none)."""
    grades = []
    for c in courses:
        try:
            gl = int(c.get("grade_level") or 0)
        except (TypeError, ValueError):
            gl = 0
        if gl >= 9:
            grades.append(gl)
    return max(grades, default=8)


def remaining_credits(courses: list[dict], total_required: float = 120.0) -> float:
    """Minimum remaining HS credits = total required minus HS earned."""
    earned = hs_credits(courses)["earned"]
    return round(max(total_required - earned, 0.0), 2)
