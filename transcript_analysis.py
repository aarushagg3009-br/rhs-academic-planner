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
import re as _re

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


def is_in_progress(course: dict) -> bool:
    """True if the course is currently being taken (interim grade, no credit yet)."""
    return str(course.get("status", "completed")).lower() == "in_progress"


# Validated synthetic PE/Health recognizer — shared with recommender.py so both
# the transcript-analysis and graduation-check use the same strict rule (QA-023).
_SYNTH_PE_RE = _re.compile(r"^(PE(9|1[0-2])(-[1-4])?|HLTH(9|1[0-2])?|MS-PE)$")
# Period/semester sub-year codes (capped at 1.25 credits each):
_SYNTH_PE_PERIOD_RE = _re.compile(r"^(PE(9|1[0-2])-[1-4]|HLTH(9|1[0-2])?)$")

def is_synthetic_pe_health(code: str) -> bool:
    """True only for validated synthetic PE/Health codes (strict format, not just prefix)."""
    return bool(_SYNTH_PE_RE.match(str(code or "").strip().upper()))


_EARNING_PASS = {"P", "PASS"}

def earns_hs_credit(course: dict) -> bool:
    """
    True when a COMPLETED course earns HS credit toward credits/GPA/graduation:
    it must carry a valid, non-failing final grade (a recognized letter grade or
    an explicit Pass). A blank or unrecognized final grade earns nothing.
    Callers handle in-progress status separately (credit pending, not yet earned).
    Shared by hs_credits() and the graduation check so the rule stays consistent.
    """
    grade = str(course.get("grade", "")).strip().upper()
    return (grade in _CP_POINTS and grade not in _FAILING) or grade in _EARNING_PASS


def hs_credits(courses: list[dict]) -> dict:
    """
    Return HS credit totals, distinguishing completed from in-progress work.
      attempted   — all HS course credits (completed + in-progress)
      earned      — credits from COMPLETED, passing courses only
      in_progress — credits currently being attempted (not yet earned)
    A failing grade (E/F) earns no credit. Grade-8 courses are excluded.
    """
    attempted = 0.0
    earned = 0.0
    in_prog = 0.0
    for c in _hs_courses(courses):
        cr = float(c.get("credits") or 0)
        attempted += cr
        if is_in_progress(c):
            in_prog += cr
            continue  # in-progress credits are not yet earned
        # A completed course earns credit only with a valid, non-failing final
        # grade (a recognized letter grade or an explicit Pass). A blank or
        # unrecognized final grade earns nothing (QA-006).
        if earns_hs_credit(c):
            earned += cr
    return {
        "attempted": round(attempted, 2),
        "earned": round(earned, 2),
        "in_progress": round(in_prog, 2),
    }


def rhs_gpa(courses: list[dict], include_in_progress: bool = False) -> dict:
    """
    Compute RHS weighted and unweighted GPA over HS, GPA-eligible courses.

    By default only COMPLETED courses count (the official-style estimate).
    With include_in_progress=True, interim grades of in-progress courses are
    folded in to produce a provisional projection.

    Returns dict:
      weighted, unweighted          — rounded to 3 decimals (None if no credits)
      denominator                   — attempted GPA-eligible credits
      weighted_quality_points
      unweighted_quality_points
    """
    # Separate denominators: unweighted includes all GPA-eligible courses;
    # weighted excludes any course whose CP/AP level is unresolved.
    u_denom = 0.0   # unweighted denominator (all eligible courses)
    w_denom = 0.0   # weighted denominator (only courses with resolved levels)
    w_qp = 0.0
    u_qp = 0.0
    has_unresolved_level = False
    for c in _hs_courses(courses):
        if _is_pe(c) or _is_pass_fail(c):
            continue
        if is_in_progress(c) and not include_in_progress:
            continue  # exclude in-progress from the official estimate
        grade = str(c.get("grade", "")).strip().upper()
        if grade not in _CP_POINTS:
            continue  # unrecognised grade — skip (validated elsewhere)
        cr = float(c.get("credits") or 0)
        if cr <= 0:
            continue
        unweighted_pts = 0.0 if grade in _FAILING else _CP_POINTS[grade]
        # Unweighted GPA uses CP table for every course — level doesn't matter.
        u_denom += cr
        u_qp += unweighted_pts * cr
        # Weighted GPA requires a resolved level.  Courses with an unresolved
        # CP/AP classification are excluded from weighted accumulation and flag
        # gpa_incomplete so the caller knows the weighted figure is unavailable.
        if c.get("level_unresolved"):
            has_unresolved_level = True
            continue
        level = course_level(c)
        table = _LEVEL_TABLE.get(level, _CP_POINTS)
        weighted_pts = 0.0 if grade in _FAILING else table[grade]
        w_denom += cr
        w_qp += weighted_pts * cr

    if u_denom == 0:
        return {
            "weighted": None, "unweighted": None, "denominator": 0.0,
            "weighted_quality_points": 0.0, "unweighted_quality_points": 0.0,
            "gpa_incomplete": has_unresolved_level,
        }
    result = {
        # Weighted GPA is null when any course level is unresolved.
        "weighted": None if has_unresolved_level else (round(w_qp / w_denom, 3) if w_denom else None),
        "unweighted": round(u_qp / u_denom, 3),
        "denominator": round(u_denom, 2),
        "weighted_quality_points": round(w_qp, 2),
        "unweighted_quality_points": round(u_qp, 2),
        "gpa_incomplete": has_unresolved_level,
    }
    return result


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


def _grade_levels(courses: list[dict], completed_only: bool) -> list[int]:
    out = []
    for c in courses:
        if completed_only and is_in_progress(c):
            continue
        try:
            gl = int(c.get("grade_level") or 0)
        except (TypeError, ValueError):
            gl = 0
        if gl >= 9:
            out.append(gl)
    return out


def latest_completed_grade(courses: list[dict]) -> int:
    """Highest grade_level among COMPLETED HS courses (8 if none)."""
    return max(_grade_levels(courses, completed_only=True), default=8)


def current_grade_level(courses: list[dict]) -> int:
    """Highest grade_level including in-progress work — the grade the student
    is currently finishing (8 if no HS courses)."""
    return max(_grade_levels(courses, completed_only=False), default=8)


def planning_start_grade(courses: list[dict]) -> int:
    """The grade to plan for next: one above the grade currently in progress /
    most recently completed, capped at 12."""
    return min(current_grade_level(courses) + 1, 12)


def classify_courses(courses: list[dict]) -> dict:
    """Group HS courses by status for display: completed / in_progress."""
    completed, in_prog = [], []
    for c in _hs_courses(courses):
        (in_prog if is_in_progress(c) else completed).append(c.get("course_code", ""))
    return {"completed": completed, "in_progress": in_prog}


def remaining_credits(courses: list[dict], total_required: float = 120.0) -> float:
    """Minimum remaining HS credits = total required minus HS earned."""
    earned = hs_credits(courses)["earned"]
    return round(max(total_required - earned, 0.0), 2)
