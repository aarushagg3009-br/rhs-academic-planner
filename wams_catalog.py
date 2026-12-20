"""
wams_catalog.py
Integrates the William Annin Middle School (WAMS) Grade-8 course catalog as the
common reference for transcript normalization, manual entry, and QA fixtures.

Grade-8 WAMS courses are PLACEMENT inputs: they determine Ridge course
eligibility but do NOT count toward the Ridge high-school GPA or earned
graduation credits (per wams_grade8_catalog.json flags and district policy).

Matching uses, in priority order: the printed school course code (leading
zeros preserved), the canonical course name, then the suggested aliases.
Distinct courses are never merged (English 08 ≠ Language Arts 08, Algebra I ≠
Accelerated Algebra I, Spanish 08 ≠ Spanish 1B).
"""
from __future__ import annotations

import json
from pathlib import Path

_PATH = Path(__file__).parent / "wams_grade8_catalog.json"

# WAMS school course code → the planner's existing middle-school placement code.
# These drive Ridge prerequisite checks via the rules' ms_equivalent mechanism.
# Codes with no Ridge placement equivalent are intentionally absent (kept as
# grade-8 history and reported as discrepancies, not silently dropped).
_WAMS_TO_PLANNER: dict[str, str] = {
    "380": "LA8",          # Language Arts 08
    "480": "ENG8",         # English 08
    "580": "MS-MTH",       # Math 08
    "581": "ALGEBRA_I_8",  # Algebra I - 08       (A → Honors Geometry)
    "583": "MS-ALG-ACC",   # Accelerated Algebra I (B- → Honors Geometry)
    "584": "MS-GEO-8",     # Geometry 08          (B- → Honors Algebra II)
    "780": "SCI8",         # Science 08
    "880": "SS8",          # Social Studies 08
    "081": "FR_8",         # French 08
    # "082" Italian 08   → Ridge offers no Italian; kept as history
    "083": "LATIN_8",      # Latin 08
    "084": "SPAN_8",       # Spanish 08
    "084B": "MS-SP8B",     # Spanish 1B
    "685": "MS-PE",        # Physical Education 08
}


def load_wams() -> dict:
    return json.loads(_PATH.read_text(encoding="utf-8"))


_CATALOG = load_wams()
_COURSES = _CATALOG.get("courses", [])


def _norm(s: str) -> str:
    return "".join(ch for ch in str(s).lower() if ch.isalnum())


# Lookup indexes built once.
_BY_CODE: dict[str, dict] = {}
_BY_NAME: dict[str, dict] = {}
for _c in _COURSES:
    code = _c.get("school_course_code")
    if code:
        _BY_CODE[str(code).strip().upper()] = _c
    _BY_NAME[_norm(_c.get("course_name", ""))] = _c
    for _alias in _c.get("suggested_aliases", []):
        _BY_NAME.setdefault(_norm(_alias), _c)


def planner_code(wams_code: str | None) -> str | None:
    """Ridge placement code for a WAMS school course code (None if unmapped)."""
    if not wams_code:
        return None
    return _WAMS_TO_PLANNER.get(str(wams_code).strip().upper())


def match(code: str | None, name: str | None) -> dict | None:
    """
    Resolve a printed Grade-8 record to its WAMS catalog entry using the school
    code first (leading zeros preserved), then the canonical name / aliases.
    Returns the catalog course dict, or None if unidentified.
    """
    if code:
        hit = _BY_CODE.get(str(code).strip().upper())
        if hit:
            return hit
    if name:
        hit = _BY_NAME.get(_norm(name))
        if hit:
            return hit
    return None


def normalize_record(code: str | None, name: str | None) -> dict:
    """
    Normalize a parsed Grade-8 record. Returns:
      { matched, wams_code, canonical_name, planner_code, category, role }
    `planner_code` is the Ridge placement code (or None); `wams_code` preserves
    the school code exactly as catalogued (leading zeros kept).
    """
    entry = match(code, name)
    if entry is None:
        return {
            "matched": False,
            "wams_code": (str(code).strip() if code else ""),
            "canonical_name": (name or "").strip(),
            "planner_code": None,
            "category": None,
            "role": None,
        }
    wc = entry.get("school_course_code")
    return {
        "matched": True,
        "wams_code": (str(wc) if wc else ""),
        "canonical_name": entry.get("course_name", ""),
        "planner_code": planner_code(wc),
        "category": entry.get("category"),
        "role": entry.get("planner_role"),
    }


def grade8_courses() -> list[dict]:
    """Grade-8 WAMS courses for manual-entry suggestions (one row per course)."""
    out = []
    for c in _COURSES:
        wc = c.get("school_course_code")
        out.append({
            "wams_code": (str(wc) if wc else ""),
            "name": c.get("course_name", ""),
            "planner_code": planner_code(wc),
            "category": c.get("category"),
            "role": c.get("planner_role"),
            "aliases": c.get("suggested_aliases", []),
        })
    return out


def is_middle_school_grade(grade_level) -> bool:
    try:
        return int(grade_level) <= 8
    except (TypeError, ValueError):
        return False
