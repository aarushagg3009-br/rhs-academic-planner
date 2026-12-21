"""
catalog_loader.py
Merges the base RHS rules JSON with the tiered catalog overlay to produce the
unified 227-course catalog.  Call load_merged_rules() at application startup.

Merge contract (from CLAUDE_CODE_INTEGRATION.md):
  - Attach overlay metadata to existing courses without changing business rules.
  - Add new_courses and credit_variants by exact code, failing on duplicates.
  - null prerequisites  → {"type": "not_automated"} (never auto-eligible).
  - null grade_levels   → [9,10,11,12] with grade_levels_policy="inferred_general".
  - placement_only / manual_only / catalog_only never auto-selected.
  - CAREER-01 targeted correction applied in a separate pass.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

_BASE_PATH_DEFAULT = Path(__file__).parent / "RHS_POS_2026-2027_rules.json"

# Support both "catalog_patch inside the project" and "sibling catalog_patch directory"
_OVERLAY_CANDIDATES = [
    Path(__file__).parent / "catalog_patch" / "RHS_catalog_classification_2026-2027.json",
    Path(__file__).parent.parent / "catalog_patch" / "RHS_catalog_classification_2026-2027.json",
]

# Recommendation modes that must never appear in auto-generated slates
BLOCKED_MODES = frozenset({"placement_only", "manual_only", "catalog_only"})


def _get_overlay_path() -> Path:
    env = os.environ.get("RHS_OVERLAY_PATH", "")
    if env:
        p = Path(env)
        if p.is_file():
            return p
    for candidate in _OVERLAY_CANDIDATES:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        "Cannot locate catalog overlay JSON. Set RHS_OVERLAY_PATH or place it at "
        f"{_OVERLAY_CANDIDATES[0]}"
    )


def _adapt_new_course(c: dict) -> dict:
    """Normalize a new_courses record for evaluator compatibility."""
    out = dict(c)
    # null grade_levels: use general HS range but mark as inferred
    if out.get("grade_levels") is None:
        out["grade_levels"] = [9, 10, 11, 12]
        out.setdefault("grade_levels_policy", "inferred_general")
    # null prerequisites: not automated — must never be treated as "no prereq"
    if out.get("prerequisites") is None:
        out["prerequisites"] = {"type": "not_automated"}
    return out


def _adapt_credit_variant(v: dict, parent: dict) -> dict:
    """Build a full course record from a credit_variants entry."""
    parent_name = parent.get("name", v["parent_course_code"])
    suffix = v.get("course_name_suffix", f"({v['credits']}-credit option)")
    grade_levels = v.get("grade_levels") or parent.get("grade_levels") or [9, 10, 11, 12]
    return {
        "course_code": v["course_code"],
        "name": f"{parent_name} {suffix}",
        "department": v.get("department") or parent.get("department", ""),
        "level": v.get("level") or parent.get("level"),
        "credits": v["credits"],
        "grade_levels": grade_levels,
        "duration": v.get("duration") or parent.get("duration", "full_year"),
        "grading": v.get("grading") or parent.get("grading", "letter"),
        "prerequisites": {"type": "not_automated"},
        "constraints": copy.deepcopy(v.get("constraints") or parent.get("constraints") or {}),
        "validation_tier": v["validation_tier"],
        "recommendation_mode": v["recommendation_mode"],
        "parent_course_code": v["parent_course_code"],
        "mutually_exclusive_with_parent_in_same_year": v.get(
            "mutually_exclusive_with_parent_in_same_year", False
        ),
        "source": v.get("source", {}),
    }


def _apply_career_correction(course_map: dict, review_candidates: list) -> None:
    """
    CAREER-01: append career_education_21c to verified Career Department courses.

    POS p7: all Career Education courses (except explicitly excluded ones, e.g.
    Unified Leadership II 6179) qualify for the 21st Century credit category.
    Nine existing records lacked this flag; this targeted pass adds it without
    disturbing any other fulfills values (especially financial_literacy on 611H).
    """
    for cand in review_candidates:
        if cand.get("id") != "CAREER-01":
            continue
        for code in cand.get("codes", []):
            course = course_map.get(code)
            if course is None:
                continue
            fulfills: list = course.setdefault("constraints", {}).setdefault("fulfills", [])
            if "career_education_21c" not in fulfills:
                fulfills.append("career_education_21c")
        break


def load_merged_rules(
    base_rules: dict,
    overlay_path: Path | None = None,
    apply_career_correction: bool = True,
) -> dict:
    """
    Apply the catalog overlay to *base_rules* and return the merged catalog dict.

    *base_rules* is NOT modified in place — a deep copy is returned.
    *overlay_path* defaults to the auto-discovered catalog overlay JSON.
    *apply_career_correction* toggles the CAREER-01 targeted change (default on).
    """
    rules = copy.deepcopy(base_rules)

    if overlay_path is None:
        overlay_path = _get_overlay_path()

    overlay = json.loads(overlay_path.read_text(encoding="utf-8"))
    course_map: dict[str, dict] = {c["course_code"]: c for c in rules["courses"]}

    # 1. Attach overlay metadata to existing courses (never touches business rules)
    for update in overlay.get("existing_course_updates", []):
        code = update["course_code"]
        meta = update.get("metadata", {})
        if code not in course_map:
            raise ValueError(f"Overlay existing_course_update references unknown code: {code}")
        for k, v in meta.items():
            course_map[code][k] = v

    # 2. Add new_courses (full records)
    for c in overlay.get("new_courses", []):
        code = c["course_code"]
        if code in course_map:
            raise ValueError(f"Overlay new_course conflicts with existing code: {code}")
        adapted = _adapt_new_course(c)
        rules["courses"].append(adapted)
        course_map[code] = adapted

    # 3. Add credit_variants (derived from parent + variant deltas)
    for v in overlay.get("credit_variants", []):
        code = v["course_code"]
        if code in course_map:
            raise ValueError(f"Overlay credit_variant conflicts with existing code: {code}")
        parent = course_map.get(v["parent_course_code"], {})
        adapted = _adapt_credit_variant(v, parent)
        rules["courses"].append(adapted)
        course_map[code] = adapted

    # 4. CAREER-01 targeted correction (separate pass, testable independently)
    if apply_career_correction:
        _apply_career_correction(course_map, overlay.get("targeted_review_candidates", []))

    return rules
