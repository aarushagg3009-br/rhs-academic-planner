"""
recommender.py
Course recommendation engine for RHS academic planning.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from catalog_loader import BLOCKED_MODES
from evaluator import evaluate, _load, resolve_course_ref, Transcript, _enrich_transcript
from transcript_analysis import earns_hs_credit, is_in_progress, is_synthetic_pe_health

# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

CONFIG_PATH = os.environ.get(
    "RHS_RECOMMENDER_CONFIG",
    str(Path(__file__).parent / "recommender_config.json"),
)


def _load_config() -> dict:
    try:
        return json.loads(Path(CONFIG_PATH).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


_CONFIG = _load_config()

# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class CourseRecommendation:
    course_code: str
    name: str
    level: str
    credits: float
    department: str
    slot: str
    score: float
    reason: str
    eligible: bool
    conditional: bool = False
    blocking_reasons: list[str] = field(default_factory=list)
    corequisites: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    constraints: dict = field(default_factory=dict)
    prereq_summary: str = ""

    def to_dict(self) -> dict:
        return {
            "course_code": self.course_code,
            "name": self.name,
            "level": self.level,
            "credits": self.credits,
            "department": self.department,
            "slot": self.slot,
            "score": round(self.score, 2),
            "reason": self.reason,
            "eligible": self.eligible,
            "conditional": self.conditional,
            "blocking_reasons": self.blocking_reasons,
            "corequisites": self.corequisites,
            "warnings": self.warnings,
            "constraints": self.constraints,
            "prereq_summary": self.prereq_summary,
        }


# ---------------------------------------------------------------------------
# Slot / department mapping
# ---------------------------------------------------------------------------

SLOTS = [
    "english",
    "math",
    "science",
    "social_studies",
    "world_language",
    "elective_1",
    "elective_2",
    "pe_health",
]

# fulfills value → slot (used for courses that satisfy a graduation requirement)
_FULFILLS_TO_SLOT: dict[str, str] = {
    "english":                  "english",
    "math":                     "math",
    "biology_requirement":      "science",
    "chemistry_requirement":    "science",
    "physics_requirement":      "science",
    "social_studies_global":    "social_studies",
    "social_studies_us_history":"social_studies",
    "social_studies_gov":       "social_studies",
    "world_language":           "world_language",
    "visual_performing_arts":   "elective_1",
    "career_education_21c":     "elective_2",
    "financial_literacy":       "elective_2",
    "pe_health":                "pe_health",
}

# Fallback by department for courses with no graduation-requirement fulfills.
# ELA/Math electives (AP Seminar, AP CS A, etc.) go to elective slots.
# Advanced Science/SS still occupy that year's subject slot.
_NO_FULFILLS_DEPT_SLOT: dict[str, str] = {
    "English Language Arts": "elective_1",
    "Mathematics":           "elective_2",
    "Science":               "science",
    "Social Studies":        "social_studies",
    "Career Education":      "elective_2",
    "Visual Arts":           "elective_1",
    "Performing Arts":       "elective_1",
    "World Languages":       "world_language",
    "Student Support":       "elective_2",
}


def _slot_for_course(course: dict) -> str:
    """Return the schedule slot for a course using fulfills first, then department."""
    for f in course.get("constraints", {}).get("fulfills", []):
        slot = _FULFILLS_TO_SLOT.get(f)
        if slot:
            return slot
    return _NO_FULFILLS_DEPT_SLOT.get(course.get("department", ""), "elective_1")


# ---------------------------------------------------------------------------
# Sequencing helpers
# ---------------------------------------------------------------------------

_LEVEL_RANK: dict[str, int] = {"AP": 4, "Honors": 3, "Enriched": 2, "CP": 1}

# Only LATERAL fulfills categories are deduplicated by level (pick one from
# the group).  Sequential categories (math, english, world_language) span the
# full course progression and must NOT be skipped by this mechanism.
_LATERAL_FULFILLS: frozenset[str] = frozenset({
    "biology_requirement",
    "chemistry_requirement",
    "physics_requirement",
    "social_studies_global",
    "social_studies_us_history",
    "social_studies_gov",
    "visual_performing_arts",
    "career_education_21c",
    "financial_literacy",
    "pe_health",
    # Math stage tags — block lower-level variants at the same step (e.g. CP Algebra II
    # after completing Enriched Algebra II).
    "algebra_1", "geometry", "algebra_2", "precalculus", "calculus", "statistics",
})

# EXCLUSIVE categories are satisfied by a SINGLE course at any level — once the
# student has one, no other course in the category should be recommended
# (even a higher-rigor variant). e.g. after CP Biology, do not recommend
# Enriched Biology just to increase rigor. Contrast with accumulating categories
# like visual_performing_arts where multiple same-level courses are allowed.
_EXCLUSIVE_FULFILLS: frozenset[str] = frozenset({
    "biology_requirement",
    "chemistry_requirement",
    "physics_requirement",
    "financial_literacy",
    "algebra_1", "geometry", "algebra_2", "precalculus", "calculus", "statistics",
})


def _fulfilled_categories(rules: dict, completed_codes: set[str]) -> dict[str, int]:
    """
    Return {fulfills_category: max_level_rank} for every LATERAL graduation-
    requirement category the student has already satisfied.  Used to skip
    lower-level variants (e.g. CP Biology when Honors Biology is done).
    Sequential categories (math/english/world_language) are excluded.
    """
    course_map = {c["course_code"]: c for c in rules.get("courses", [])}
    result: dict[str, int] = {}
    for code in completed_codes:
        course = course_map.get(code, {})
        rank = _LEVEL_RANK.get(course.get("level", "CP"), 1)
        for f in course.get("constraints", {}).get("fulfills", []):
            if f in _LATERAL_FULFILLS and rank > result.get(f, 0):
                result[f] = rank
    return result


def _implicit_completions(rules: dict, completed_codes: set[str]) -> set[str]:
    """
    Walk prerequisite trees of completed courses and return codes of courses
    the student must have already passed.

    Handles:
    - Direct completed / min_grade nodes  (e.g. Latin II → infers Latin I)
    - completed_group / min_grade_group   (e.g. Algebra II requires
      geometry_or_higher → infers CP Geometry → infers Algebra I)
    - all_of chains recursively
    - any_of is skipped (can't know which branch was satisfied)

    Multiple passes resolve transitive chains.
    """
    course_map    = {c["course_code"]: c for c in rules.get("courses", [])}
    course_groups = rules.get("course_groups", {})
    implied: set[str] = set()

    current_known = set(completed_codes)
    for _ in range(4):
        new_implied: set[str] = set()
        for code in current_known:
            course = course_map.get(code)
            if course:
                _collect_prereq_codes(
                    course.get("prerequisites", {}),
                    new_implied,
                    course_map,
                    course_groups,
                )
        added = new_implied - current_known
        if not added:
            break
        implied       |= added
        current_known |= added

    return implied


def _collect_prereq_codes(
    node: dict,
    result: set[str],
    course_map: dict,
    course_groups: dict,
) -> None:
    t = node.get("type", "none")

    if t in ("completed", "min_grade"):
        result.update(node.get("course_codes", []))

    elif t in ("completed_group", "min_grade_group"):
        group_codes = course_groups.get(node.get("group", ""), [])
        if group_codes:
            # Take the lowest-level course in the group as a conservative proxy.
            # e.g. "geometry_or_higher" → CP Geometry → its prereq Algebra I
            min_code = min(
                group_codes,
                key=lambda c: _LEVEL_RANK.get(course_map.get(c, {}).get("level", "CP"), 1),
            )
            result.add(min_code)
            min_course = course_map.get(min_code, {})
            if min_course:
                _collect_prereq_codes(
                    min_course.get("prerequisites", {}),
                    result,
                    course_map,
                    course_groups,
                )

    elif t == "all_of":
        for child in node.get("conditions", []):
            _collect_prereq_codes(child, result, course_map, course_groups)


# ---------------------------------------------------------------------------
# Language continuity
# ---------------------------------------------------------------------------

# Maps the first two digits of a world-language course code to a family tag.
_LANG_PREFIX: dict[str, str] = {
    "41": "french",
    "43": "latin",
    "44": "spanish",
    "46": "italian",
    "49": "asl",
}


def _build_ms_lang_maps(rules: dict) -> tuple[dict[str, str], dict[str, str]]:
    """
    Derive two lookup maps from the rules JSON by reading ms_equivalent* fields
    on RHS courses (supports ms_equivalent, ms_equivalent_alt, ms_equivalent_alt2).

    Returns:
        ms_to_family  — {ms_code: language_family}  (world-language courses only)
        ms_to_equiv   — {ms_code: rhs_course_code}  (all subjects)
    """
    ms_to_family: dict[str, str] = {}
    ms_to_equiv: dict[str, str] = {}
    for course in rules.get("courses", []):
        constraints = course.get("constraints", {})
        rhs_code = course["course_code"]
        digits = "".join(c for c in rhs_code if c.isdigit())
        family = _LANG_PREFIX.get(digits[:2]) if len(digits) >= 2 else None
        for field in ("ms_equivalent", "ms_equivalent_alt", "ms_equivalent_alt2", "ms_equivalent_alt3"):
            ms_code = constraints.get(field, "")
            if not ms_code:
                continue
            ms_to_equiv[ms_code.upper()] = rhs_code
            if family:
                ms_to_family[ms_code.upper()] = family
    return ms_to_family, ms_to_equiv


def _language_family(course_code: str) -> str | None:
    """Return the language family for a world-language course code, or None."""
    code = course_code.upper()
    digits = "".join(c for c in code if c.isdigit())
    return _LANG_PREFIX.get(digits[:2]) if len(digits) >= 2 else None


def _has_concurrent_req(node: dict) -> bool:
    """Return True if a prerequisite tree contains any concurrent requirement."""
    t = node.get("type", "none")
    if t in ("concurrent", "concurrent_group"):
        return True
    if t in ("all_of", "any_of"):
        return any(_has_concurrent_req(child) for child in node.get("conditions", []))
    return False


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

LEVEL_BASE: dict[str, float] = {
    "AP": 100.0,
    "Honors": 80.0,
    "Enriched": 60.0,
    "CP": 40.0,
}

TIER_GRADE_TARGET: dict[str, str] = {
    "ivy_top10":        "A",
    "top20_30":         "A-",
    "top50_regionals":  "B+",
    "state_flagship":   "B+",
    "liberal_arts":     "B+",
    "community_college":"B",
}


def _career_bonus(course_code: str, course: dict, career_tracks: list[str]) -> float:
    bonuses: dict = _CONFIG.get("career_track_bonuses", {})
    total = 0.0
    for track in career_tracks:
        track_map = bonuses.get(track, {})
        total += track_map.get(course_code, 0.0)
        dept_key = f"_dept_{course.get('department', '')}"
        total += track_map.get(dept_key, 0.0)
    return total


def _tier_multiplier(level: str, target_tier: str) -> float:
    multipliers: dict = _CONFIG.get("tier_ap_multiplier", {})
    base = multipliers.get(target_tier, 1.0)
    if level in ("AP", "Honors"):
        return base
    return 1.0


def _score_course(course: dict, career_tracks: list[str], target_tier: str) -> float:
    base = LEVEL_BASE.get(course.get("level", "CP"), 40.0)
    career_b = _career_bonus(course["course_code"], course, career_tracks)
    mult = _tier_multiplier(course.get("level", "CP"), target_tier)
    return (base + career_b) * mult


# ---------------------------------------------------------------------------
# Human-readable rationale
# ---------------------------------------------------------------------------

def _build_reason(
    course: dict,
    career_tracks: list[str],
    eval_result: dict,
) -> str:
    bonuses: dict = _CONFIG.get("career_track_bonuses", {})
    code = course["course_code"]
    matched = [t for t in career_tracks if code in bonuses.get(t, {})]

    parts: list[str] = []
    if matched:
        track_labels = [t.replace("_", " ").title() for t in matched]
        parts.append(f"Directly supports your {', '.join(track_labels)} goals")
    level = course.get("level", "CP")
    if level == "AP":
        parts.append("AP rigor signals readiness for college-level work")
    elif level == "Honors":
        parts.append("Honors level strengthens your academic profile")

    dept = course.get("department", "")
    if not parts:
        parts.append(f"Required {dept} course for graduation or academic progression")

    if eval_result.get("constraints", {}).get("dual_enrollment"):
        inst = eval_result["constraints"]["dual_enrollment"]
        parts.append(f"Dual enrollment credit available ({inst})")

    return ". ".join(parts) + "."


# ---------------------------------------------------------------------------
# AP limit enforcement
# ---------------------------------------------------------------------------

def _ap_count_in_schedule(schedule: list[CourseRecommendation]) -> int:
    return sum(1 for r in schedule if r.level == "AP")


def _study_hall_needed(schedule: list[CourseRecommendation], rules: dict) -> bool:
    triggers = set(rules.get("scheduling_rules", {}).get("study_hall_triggers", []))
    return any(r.course_code in triggers for r in schedule)


# ---------------------------------------------------------------------------
# Core recommendation functions
# ---------------------------------------------------------------------------

def build_slate(
    rules: dict,
    transcript: list[dict],
    student_grade: int,
    career_tracks: list[str],
    target_tier: str,
    current_schedule: list[str] | None = None,
    preferred_language: str | None = None,
    locked: dict | None = None,
    school_year_start: int | None = None,
) -> dict[str, list[CourseRecommendation]]:
    """
    Build a prioritised course slate for *student_grade*.

    Returns {slot: [CourseRecommendation, ...]} sorted by score descending.
    Each slot contains BOTH eligible and ineligible courses so the caller
    can show alternatives. Filter by .eligible == True for the top picks.
    """
    if current_schedule is None:
        current_schedule = []

    # Enrich the transcript with synthetic RHS-equivalent entries for any MS course
    # codes that have an ms_equivalent* field in the rules (e.g. ALGEBRA_I_8 → 3020,
    # SPAN_8 → 4410, grade-gated MS-ALG-REG → 3020). Shared with the evaluator so
    # placement/eligibility stay consistent.
    ms_to_family, ms_to_equiv = _build_ms_lang_maps(rules)
    enriched_transcript = _enrich_transcript(rules, transcript)

    tx = Transcript(enriched_transcript)
    results: dict[str, list[CourseRecommendation]] = {s: [] for s in SLOTS}

    # Reverse lookup: course_code → slot the student explicitly locked it into.
    # Used to honour elective-slot overrides (e.g. Ceramics I locked into elective_2).
    locked_slot_by_code: dict[str, str] = {v: k for k, v in (locked or {}).items()}

    ap_limit = rules.get("scheduling_rules", {}).get("ap_limits_by_grade", {})
    grade_ap_cap = ap_limit.get(str(student_grade))  # None means no cap

    # Pre-compute sequencing helpers once, not per-course
    completed = tx.completed_codes()
    implied   = _implicit_completions(rules, completed)
    fulfilled = _fulfilled_categories(rules, completed)
    all_done  = completed | implied

    # Detect which language families the student has already started.
    # Include MS language codes via the rules-derived ms_to_family map.
    started_languages: set[str] = set()
    for code in all_done:
        fam = ms_to_family.get(code.upper()) or _language_family(code)
        if fam:
            started_languages.add(fam)

    for course in rules.get("courses", []):
        code = course["course_code"]

        # Skip already-completed or implicitly completed (e.g. Latin I when Latin II is done)
        if code in all_done:
            continue

        # Skip courses not available at this grade level
        if student_grade not in course.get("grade_levels", [9, 10, 11, 12]):
            continue

        # Skip blocked modes for auto-recommendations.
        # placement_only: blocked even when explicitly locked (requires separate placement flow).
        # manual_only / catalog_only: blocked for auto-recommendation but allowed when the
        # student has explicitly locked this course into a slot (manual elective selection).
        recommendation_mode = course.get("recommendation_mode", "preserve_existing")
        is_locked = code in (locked or {}).values()
        if recommendation_mode in BLOCKED_MODES:
            if recommendation_mode == "placement_only" or not is_locked:
                continue

        # Skip courses whose graduation category is already satisfied.
        #  - Exclusive categories (science requirements, math stages): ANY prior
        #    completion blocks all other courses in the category, even higher-rigor
        #    variants (e.g. no Enriched Biology after CP Biology).
        #  - Accumulating categories (arts, career ed): only strictly lower-level
        #    variants are blocked, so multiple same-level courses remain available.
        course_fulfills = course.get("constraints", {}).get("fulfills", [])
        course_rank = _LEVEL_RANK.get(course.get("level", "CP"), 1)
        blocked = False
        for f in course_fulfills:
            if f not in fulfilled:
                continue
            if f in _EXCLUSIVE_FULFILLS or fulfilled[f] > course_rank:
                blocked = True
                break
        if blocked:
            continue

        eval_result = evaluate(rules, enriched_transcript, code, student_grade,
                               school_year_start=school_year_start)

        # Locked manual_only / catalog_only: student explicitly chose this course —
        # mark eligible so it surfaces in the filtered plan with a review warning.
        if is_locked and recommendation_mode in ("manual_only", "catalog_only"):
            eval_result = {
                **eval_result,
                "eligible": True,
                "reasons": [],
                "warnings": list(eval_result.get("warnings", [])) + [
                    "Manually selected course — confirm eligibility with counselor before finalizing"
                ],
            }

        slot = _slot_for_course(course)
        # When a student explicitly locks an elective course into the other elective
        # slot (e.g. Ceramics I → elective_2 instead of its natural elective_1),
        # honour that choice so the course lands in the requested slot.
        if code in locked_slot_by_code:
            locked_in = locked_slot_by_code[code]
            if locked_in.startswith("elective") and slot.startswith("elective"):
                slot = locked_in
        score = _score_course(course, career_tracks, target_tier)

        # Language continuity bonus — strongly prefer continuing a started language
        # over starting a new one (50 pts sits between CP=40 and Honors=80 bases)
        fam = _language_family(code)
        if fam and started_languages and fam in started_languages:
            score += 50
        elif fam and started_languages and fam not in started_languages:
            score -= 20

        # Explicit student language preference (from the UI prompt). Boosts the
        # chosen language so a student with no prior record isn't defaulted to
        # whichever language happens to sort first (e.g. Latin).
        if fam and preferred_language:
            if fam == preferred_language.lower():
                score += 60
            else:
                score -= 15

        # For struggling students (cumulative GPA below B-), downrank above-CP courses
        # so the recommender doesn't push Enriched/Honors/AP on a C-average student.
        cum_gpa = tx.cumulative_weighted_gpa()
        if cum_gpa < 2.7 and course.get("level") in ("Enriched", "Honors", "AP"):
            score *= 0.5

        # Downrank ineligible courses
        if not eval_result["eligible"]:
            score *= 0.1

        rec = CourseRecommendation(
            course_code=code,
            name=course.get("name", code),
            level=course.get("level", "CP"),
            credits=course.get("credits", 5),
            department=course.get("department", ""),
            slot=slot,
            score=score,
            reason=_build_reason(course, career_tracks, eval_result),
            eligible=eval_result["eligible"],
            conditional=eval_result.get("conditional", False),
            blocking_reasons=eval_result["reasons"],
            corequisites=eval_result["corequisites"],
            warnings=eval_result["warnings"],
            constraints=eval_result["constraints"],
            prereq_summary=eval_result.get("prereq_summary", ""),
        )
        results[slot].append(rec)

    # Sort each slot descending by score
    for slot in results:
        results[slot].sort(key=lambda r: r.score, reverse=True)

    # --- Second pass: enforce concurrent requirements ---
    # The "planned schedule" is the top eligible course in each slot this year.
    # Apply the student's locked course choices: move the chosen course to the
    # front of its slot so it becomes the selected one for schedule purposes.
    locked = locked or {}
    for slot, code in locked.items():
        recs = results.get(slot)
        if not recs:
            continue
        idx = next((i for i, r in enumerate(recs) if r.course_code == code), None)
        if idx is not None and idx > 0:
            recs.insert(0, recs.pop(idx))

    # Re-evaluate any course whose prereqs include a concurrent node against the
    # planned schedule, so e.g. AP Physics 1 is only eligible when Precalculus-
    # or-higher is in the same year's math slot. The schedule reflects the
    # student's locked choices, so changing the math course revalidates Physics.
    planned_schedule: list[str] = []
    for slot in SLOTS:
        if slot in locked and any(r.course_code == locked[slot] for r in results[slot]):
            planned_schedule.append(locked[slot])
            continue
        for rec in results[slot]:
            if rec.eligible:
                planned_schedule.append(rec.course_code)
                break

    for slot in results:
        for rec in results[slot]:
            course = next((c for c in rules.get("courses", []) if c["course_code"] == rec.course_code), None)
            if not course or not _has_concurrent_req(course.get("prerequisites", {})):
                continue
            re_eval = evaluate(rules, enriched_transcript, rec.course_code, student_grade, planned_schedule,
                               school_year_start=school_year_start)
            if rec.eligible and not re_eval["eligible"]:
                rec.eligible = False
                rec.blocking_reasons = re_eval["reasons"]
                rec.score *= 0.1
        # Keep a locked (still-eligible) course pinned to the front after re-sort
        pinned = locked.get(slot)
        results[slot].sort(key=lambda r: (r.course_code != pinned, -r.score))

    # Enforce per-grade AP cap across slots (core slots get priority)
    if grade_ap_cap is not None:
        ap_used = 0
        for slot in SLOTS:
            for rec in results[slot]:
                if not rec.eligible or rec.level != "AP":
                    continue
                if ap_used < grade_ap_cap:
                    ap_used += 1
                else:
                    rec.eligible = False
                    rec.blocking_reasons = [
                        f"Grade {student_grade} AP course limit of {grade_ap_cap} already reached"
                    ] + rec.blocking_reasons

    return results


def build_multi_year_plan(
    rules: dict,
    transcript: list[dict],
    student_grade: int,
    career_tracks: list[str],
    target_tier: str,
    preferred_language: str | None = None,
    selections: dict | None = None,
    school_year_start: int | None = None,
) -> dict:
    """
    Return recommended slates for every grade from *student_grade* through 12.

    Grade N+1 onwards is simulated by assuming the student took the chosen
    course per slot each year and achieved the tier target grade.

    *selections* = {"grade_11": {"math": "3070"}, ...} locks a specific course
    into a slot. The plan is rebuilt with that choice, which revalidates
    concurrent prerequisites and recalculates every downstream year — so a
    changed Grade 11 math course re-checks AP Physics and reshapes Grade 12.
    """
    target_grade = TIER_GRADE_TARGET.get(target_tier, "B+")
    selections = selections or {}
    result: dict[str, dict] = {}

    # In-progress courses (currently enrolled, no final grade) are assumed to be
    # completed at their interim grade, or the tier target when blank, so the
    # next year's eligibility reflects expected completion. Status stays
    # "in_progress" so courses that depend on them are flagged CONDITIONAL.
    simulated: list[dict] = []
    for e in transcript:
        if str(e.get("status", "")).lower() == "in_progress":
            projected = e.get("grade") or target_grade
            simulated.append({**e, "grade": projected})
        else:
            simulated.append(e)

    for grade in range(student_grade, 13):
        locked = selections.get(f"grade_{grade}") or {}
        # Advance school year by one for each grade above the entering grade
        grade_school_year = (
            school_year_start + (grade - student_grade) if school_year_start is not None else None
        )
        slate = build_slate(rules, simulated, grade, career_tracks, target_tier,
                            preferred_language=preferred_language, locked=locked,
                            school_year_start=grade_school_year)

        # Annotate rank-1 eligible course per slot with suggested_grade
        year_dicts: dict[str, list[dict]] = {}
        for slot, recs in slate.items():
            eligible = [r for r in recs if r.eligible]
            annotated: list[dict] = []
            for r in recs:
                d = r.to_dict()
                if r.eligible and eligible and r is eligible[0]:
                    d["suggested_grade"] = target_grade
                annotated.append(d)
            year_dicts[slot] = annotated

        result[f"grade_{grade}"] = year_dicts

        # Simulate this year's chosen courses as completed so the next year can
        # unlock courses that require them as prerequisites.
        if grade < 12:
            for slot in SLOTS:
                eligible = [r for r in slate.get(slot, []) if r.eligible]
                if eligible:
                    top = eligible[0]
                    simulated.append({
                        "course_code": top.course_code,
                        "name": top.name,
                        "grade": target_grade,
                        "grade_level": grade,
                    })

    return result


def build_two_year_plan(
    rules: dict,
    transcript: list[dict],
    student_grade: int,
    career_tracks: list[str],
    target_tier: str,
) -> dict:
    """Kept for backward compatibility — delegates to build_multi_year_plan."""
    return build_multi_year_plan(rules, transcript, student_grade, career_tracks, target_tier)


# ---------------------------------------------------------------------------
# Graduation requirement tracker
# ---------------------------------------------------------------------------

_GPA_PTS_REC: dict[str, float] = {
    "A+": 4.0, "A": 4.0, "A-": 3.7,
    "B+": 3.3, "B": 3.0, "B-": 2.7,
    "C+": 2.3, "C": 2.0, "C-": 1.7,
    "D+": 1.3, "D": 1.0, "D-": 0.7, "F": 0.0,
}


def check_graduation(rules: dict, plan: dict, transcript: list[dict] | None = None) -> list[dict]:
    """
    Compare completed + in-progress coursework (from the transcript) AND the
    projected plan against the graduation requirements in the rules JSON.
    Returns a list of requirement check results, each with:
        requirement, status ('met'|'partial'|'not_met'), earned, required, note

    *transcript* supplies the student's historical HS courses (grades 9–11),
    which the multi-year plan no longer re-generates once they are completed.
    """
    grad = rules.get("graduation_requirements", {})
    if not grad:
        return []

    course_map = {c["course_code"]: c for c in rules.get("courses", [])}
    course_groups = rules.get("course_groups", {})
    _FAIL = {"E", "F"}

    # Build the set of courses that count toward graduation:
    #  (1) the student's completed/in-progress HS transcript courses, and
    #  (2) the top eligible course per slot per projected plan year.
    # Grade-8 / middle-school entries never count (ALL-02).
    top_courses: list[dict] = []

    # Aggregates (initialised up front — transcript loop writes pe_health directly)
    # credits_by_cat/dept: transcript-only earned credits (what the student has actually done).
    # combined_by_cat/dept: transcript + projected plan (for status/met checks).
    credits_by_cat: dict[str, float] = {}
    credits_by_dept: dict[str, float] = {}
    _plan_courses: list[dict] = []          # plan courses collected separately
    codes_planned: set[str] = set()

    # Track which grades (9–12) have a PE/Health course for annual compliance.
    pe_years: set[int] = set()

    def _is_pe_or_health(code: str, name: str) -> bool:
        # Use the strict validated recognizer for synthetic codes so an arbitrary
        # code named "Health" or starting with "PE" is not mistakenly credited.
        if is_synthetic_pe_health(code):
            return True
        c, n = code.upper(), name.lower()
        return (
            "physical education" in n
            or "project adventure" in n or "fitness" in n
            or "driver education" in n
        )

    for entry in (transcript or []):
        try:
            gl = int(entry.get("grade_level") or 0)
        except (TypeError, ValueError):
            gl = 0
        if gl < 9:
            continue
        grade = str(entry.get("grade", "")).strip().upper()
        if grade in _FAIL:
            continue  # failed course earns no credit toward requirements
        # A COMPLETED course with a blank or invalid final grade earns nothing
        # toward graduation (QA-010) — same rule as credit/GPA accounting.
        # In-progress courses still count as projected fulfillment.
        if not is_in_progress(entry) and not earns_hs_credit(entry):
            continue
        code = str(entry.get("course_code", "")).upper()
        name = entry.get("name", "") or ""
        cr = entry.get("credits")
        if cr is None:
            # Use catalog credits for recognized courses; 0 for unrecognized ones
            # so unknown codes never inflate totals (QA-018/019).
            cr = course_map.get(code, {}).get("credits", 0.0 if code not in course_map else 5.0)
        # Synthetic PE/Health transcript codes aren't in the catalog — attribute
        # them to the pe_health category directly so completed PE counts.
        if code not in course_map and _is_pe_or_health(code, name):
            credits_by_cat["pe_health"] = credits_by_cat.get("pe_health", 0) + float(cr or 0)
            pe_years.add(gl)
            codes_planned.add(code)
            continue
        if _is_pe_or_health(code, name) or "pe_health" in course_map.get(code, {}).get("constraints", {}).get("fulfills", []):
            pe_years.add(gl)
        top_courses.append({"course_code": code, "credits": cr, "name": name})

    for year_key, slots in plan.items():
        grade_num = int(year_key.replace("grade_", "")) if year_key.startswith("grade_") else 9
        if grade_num < 9:
            continue
        for courses in slots.values():
            eligible = [c for c in courses if c.get("eligible", False)]
            if eligible:
                top_courses.append(eligible[0])
                _plan_courses.append(eligible[0])

    # Aggregate credits by fulfills category and by department.
    # transcript courses -> credits_by_cat/dept (what the student has EARNED).
    # plan courses       -> combined_by_cat/dept (earned + projected, for status).
    combined_by_cat: dict[str, float] = {}
    combined_by_dept: dict[str, float] = {}
    _plan_code_set = {str(c["course_code"]).upper() for c in _plan_courses}
    for course in top_courses:
        code = str(course["course_code"]).upper()
        codes_planned.add(code)
        cat_course = course_map.get(code, {})
        cr = float(course.get("credits") if course.get("credits") is not None else cat_course.get("credits", 5.0))
        dept = cat_course.get("department", "")
        is_plan_only = code in _plan_code_set
        if not is_plan_only:
            credits_by_dept[dept] = credits_by_dept.get(dept, 0) + cr
        combined_by_dept[dept] = combined_by_dept.get(dept, 0) + cr
        for f in cat_course.get("constraints", {}).get("fulfills", []):
            if not is_plan_only:
                credits_by_cat[f] = credits_by_cat.get(f, 0) + cr
            combined_by_cat[f] = combined_by_cat.get(f, 0) + cr

    def _status(earned: float, required: float) -> str:
        if earned >= required:
            return "met"
        return "partial" if earned > 0 else "not_met"

    results: list[dict] = []

    # English — 20 credits
    eng_req = float(grad.get("english", {}).get("credits", 20))
    eng_earned = credits_by_cat.get("english", 0)
    eng_projected = combined_by_cat.get("english", 0)
    results.append({
        "requirement": "English",
        "status": _status(eng_projected, eng_req),
        "earned": eng_earned, "required": eng_req,
        "note": f"{eng_projected:.0f} / {eng_req:.0f} credits (completed + projected)",
    })

    # Mathematics — 15 credits min; math_elective courses (CS in Math dept) also count.
    math_req = float(grad.get("math", {}).get("min_credits", 15))
    math_earned = credits_by_cat.get("math", 0) + credits_by_cat.get("math_elective", 0)
    math_projected = combined_by_cat.get("math", 0) + combined_by_cat.get("math_elective", 0)
    results.append({
        "requirement": "Mathematics",
        "status": _status(math_projected, math_req),
        "earned": math_earned, "required": math_req,
        "note": f"{math_projected:.0f} / {math_req:.0f} credits (completed + projected)",
    })

    # Science — 15 credits + Biology + Chemistry + Physics
    sci_req_cr = float(grad.get("science", {}).get("min_credits", 15))
    sci_earned = credits_by_dept.get("Science", 0)
    sci_projected = combined_by_dept.get("Science", 0)
    bio_met   = bool(codes_planned & set(course_groups.get("biology", [])))
    chem_met  = bool(codes_planned & set(course_groups.get("chemistry", [])))
    phys_met  = bool(codes_planned & set(course_groups.get("any_physics", [])))
    missing = [s for s, ok in [("Biology", bio_met), ("Chemistry", chem_met), ("Physics", phys_met)] if not ok]
    sci_ok = sci_projected >= sci_req_cr and not missing
    results.append({
        "requirement": "Science",
        "status": "met" if sci_ok else "partial" if (sci_earned > 0 or bio_met or chem_met) else "not_met",
        "earned": sci_earned, "required": sci_req_cr,
        "note": (
            f"{sci_earned:.0f} / {sci_req_cr:.0f} credits"
            + (f" — missing: {', '.join(missing)}" if missing else " — Bio ✓ Chem ✓ Physics ✓")
        ),
    })

    # Social Studies — 3 required sequences
    ss_met = {
        f for f in ("social_studies_global", "social_studies_us_history", "social_studies_gov")
        if any(f in course_map.get(code, {}).get("constraints", {}).get("fulfills", []) for code in codes_planned)
    }
    ss_labels = {"social_studies_global": "Global History", "social_studies_us_history": "U.S. History",
                 "social_studies_gov": "Gov & Economics"}
    missing_ss = [ss_labels[f] for f in ss_labels if f not in ss_met]
    results.append({
        "requirement": "Social Studies",
        "status": "met" if len(ss_met) == 3 else "partial" if ss_met else "not_met",
        "earned": len(ss_met), "required": 3,
        "note": (
            "All 3 sequences covered" if not missing_ss
            else f"Missing: {', '.join(missing_ss)}"
        ),
    })

    # World Language — 10 credits in the SAME language for 2 CONSECUTIVE years (QA-017).
    wl_req = float(grad.get("world_language", {}).get("min_credits", 10))
    wl_earned = credits_by_cat.get("world_language", 0)
    # Check that transcript courses include at least 2 consecutive years of one language.
    wl_consecutive = False
    if transcript:
        # _language_family is defined in this module (no import needed)
        wl_by_lang: dict[str, list[int]] = {}  # family -> sorted list of grade years
        for entry in transcript:
            code = str(entry.get("course_code", "")).upper()
            fam = _language_family(code)
            if fam:
                try:
                    gl = int(entry.get("grade_level") or 0)
                except (TypeError, ValueError):
                    gl = 0
                if gl >= 9:
                    wl_by_lang.setdefault(fam, []).append(gl)
        for fam, years in wl_by_lang.items():
            years_sorted = sorted(set(years))
            for i in range(len(years_sorted) - 1):
                if years_sorted[i + 1] - years_sorted[i] == 1:
                    wl_consecutive = True
                    break
            if wl_consecutive:
                break
    # Credits met AND consecutive-year rule met (or no transcript history yet — plan covers it).
    wl_projected = combined_by_cat.get("world_language", 0)
    wl_status = _status(wl_projected, wl_req) if (wl_consecutive or not transcript) else (
        "partial" if wl_earned > 0 else "not_met"
    )
    results.append({
        "requirement": "World Language",
        "status": wl_status,
        "earned": wl_earned, "required": wl_req,
        "note": f"{wl_projected:.0f} / {wl_req:.0f} credits (completed + projected)"
        + ("" if wl_consecutive or not transcript else " — requires 2 consecutive years of the same language"),
    })

    # Visual / Performing Arts — 5 credits
    vpa_req = float(grad.get("visual_performing_arts", {}).get("min_credits", 5))
    vpa_earned = credits_by_cat.get("visual_performing_arts", 0)
    vpa_projected = combined_by_cat.get("visual_performing_arts", 0)
    results.append({
        "requirement": "Visual / Performing Arts",
        "status": _status(vpa_projected, vpa_req),
        "earned": vpa_earned, "required": vpa_req,
        "note": f"{vpa_projected:.0f} / {vpa_req:.0f} credits (completed + projected)",
    })

    # Career Education — 5 credits (Financial Literacy tracked separately below)
    ce_req = float(grad.get("career_education_21c", {}).get("min_credits", 5))
    ce_earned = credits_by_cat.get("career_education_21c", 0)
    ce_projected = combined_by_cat.get("career_education_21c", 0)
    results.append({
        "requirement": "Career Education",
        "status": _status(ce_projected, ce_req),
        "earned": ce_earned, "required": ce_req,
        "note": f"{ce_projected:.0f} / {ce_req:.0f} credits (completed + projected)",
    })

    # Financial Literacy — 2.5 credits, shown as its own requirement (IMP-03)
    fl_req = float(grad.get("financial_literacy", {}).get("min_credits", 2.5))
    fl_earned = credits_by_cat.get("financial_literacy", 0)
    fl_projected = combined_by_cat.get("financial_literacy", 0)
    results.append({
        "requirement": "Financial Literacy",
        "status": _status(fl_projected, fl_req),
        "earned": fl_earned, "required": fl_req,
        "note": (
            f"{fl_projected:.1f} / {fl_req:.1f} credits (completed + projected)"
            if fl_earned == 0 else
            f"{fl_projected:.1f} / {fl_req:.1f} credits — requirement met"
        ) if fl_earned >= fl_req else f"{fl_projected:.1f} / {fl_req:.1f} credits — reserve 6101 or Honors Personal Finance",
    })

    # PE / Health — 3.75 credits minimum per year, all 4 years (QA-020).
    pe_per_yr = float(grad.get("pe_health", {}).get("credits_per_year", 3.75))
    pe_req_total = pe_per_yr * 4
    pe_earned = credits_by_cat.get("pe_health", 0)
    # Track per-year PE credits from the transcript to enforce the annual minimum.
    pe_credits_by_year: dict[int, float] = {}
    for entry in (transcript or []):
        try:
            gl = int(entry.get("grade_level") or 0)
        except (TypeError, ValueError):
            gl = 0
        if gl < 9:
            continue
        code = str(entry.get("course_code", "")).upper()
        name = entry.get("name", "") or ""
        if _is_pe_or_health(code, name) or "pe_health" in course_map.get(code, {}).get("constraints", {}).get("fulfills", []):
            cr = float(entry.get("credits") or 0)
            pe_credits_by_year[gl] = pe_credits_by_year.get(gl, 0) + cr
    # Add projected plan years.
    for year_key, slots in plan.items():
        g = int(year_key.replace("grade_", "")) if year_key.startswith("grade_") else 0
        if g < 9:
            continue
        pe_slot = slots.get("pe_health", [])
        if any(c.get("eligible", False) for c in pe_slot):
            pe_years.add(g)
    pe_years_scheduled = len(pe_years)
    # Annual minimum: every grade year that appears in the transcript must have
    # at least 3.75 PE/Health credits; a year with courses but no PE counts as 0 (QA-020).
    _all_tx_years = set()
    for entry in (transcript or []):
        try:
            gl = int(entry.get("grade_level") or 0)
        except (TypeError, ValueError):
            gl = 0
        if 9 <= gl <= 12:
            _all_tx_years.add(gl)
    # Each transcript year must meet the per-year minimum.
    annual_per_year_ok = all(
        pe_credits_by_year.get(yr, 0) >= pe_per_yr
        for yr in _all_tx_years
    )
    # All 4 years must be scheduled (transcript or plan) for the full requirement to be met.
    annual_ok = annual_per_year_ok and pe_years_scheduled >= 4
    results.append({
        "requirement": "PE / Health",
        "status": "met" if (pe_earned >= pe_req_total and annual_ok) else ("partial" if pe_earned > 0 else "not_met"),
        "earned": pe_earned, "required": pe_req_total,
        "note": (
            f"{pe_earned:.0f} scheduled / {pe_req_total:.0f} min earned — "
            f"{pe_years_scheduled}/4 years scheduled"
            + ("" if annual_ok else " (annual PE/Health required every year)")
        ),
    })

    # Total credits: earned = transcript only; projected = transcript + plan.
    total_req = float(grad.get("total_credits", 120))
    total_earned = (
        sum(float(c.get("credits") if c.get("credits") is not None else 0.0)
            for c in top_courses if str(c.get("course_code","")).upper() not in _plan_code_set)
        + credits_by_cat.get("pe_health", 0)
    )
    total_projected = (
        sum(float(c.get("credits") if c.get("credits") is not None else 0.0) for c in top_courses)
        + credits_by_cat.get("pe_health", 0)
    )
    results.append({
        "requirement": "Total Credits",
        "status": _status(total_projected, total_req),
        "earned": total_earned, "required": total_req,
        "note": f"{total_projected:.0f} / {total_req:.0f} credits projected (grades 9–12 top picks)",
    })

    return results


def needs_math_support(transcript: list[dict]) -> bool:
    """
    Return True when the student's math record suggests they would benefit
    from Algebra I Seminar support (F or D- in any math-equivalent course).
    """
    _MATH_MS_CODES = {"ALGEBRA_I_8", "MS-MTH", "MS-ALG-ACC"}
    _WEAK = {"F", "D-"}
    for entry in transcript:
        code  = str(entry.get("course_code", "")).upper()
        grade = str(entry.get("grade", "")).upper()
        if code in _MATH_MS_CODES and grade in _WEAK:
            return True
    return False


def top_picks(
    slate: dict[str, list[CourseRecommendation]],
    n: int = 3,
) -> dict[str, list[dict]]:
    """Return the top *n* eligible courses per slot as plain dicts."""
    return {
        slot: [r.to_dict() for r in recs if r.eligible][:n]
        for slot, recs in slate.items()
    }
