"""
evaluator.py
Prerequisite evaluation engine for RHS course recommendations.
"""
from __future__ import annotations

import json
from pathlib import Path

import wams_catalog

# ---------------------------------------------------------------------------
# Grade utilities
# ---------------------------------------------------------------------------

GRADE_POINTS: dict[str, float] = {
    "A+": 4.3, "A": 4.0, "A-": 3.7,
    "B+": 3.3, "B": 3.0, "B-": 2.7,
    "C+": 2.3, "C": 2.0, "C-": 1.7,
    "D+": 1.3, "D": 1.0, "D-": 0.7,
    "E": 0.0,   # "E" is the RHS failing grade (zero credit, same as F)
    "F": 0.0,
}

PASSING_GPA = 1.7  # C- or better constitutes "completion"; E/F (0.0) never satisfies a prereq


def gpa(grade_str: str) -> float:
    """Convert letter grade string to GPA points."""
    return GRADE_POINTS.get(grade_str.strip().upper(), 0.0)


def _gpa_to_letter(gpa_val: float) -> str:
    for letter, pts in sorted(GRADE_POINTS.items(), key=lambda x: x[1], reverse=True):
        if gpa_val >= pts - 0.01:
            return letter
    return "F"


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

def _load(path: str | Path) -> dict:
    """Load and return the rules JSON from *path*."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def resolve_course_ref(rules: dict, ref: str) -> list[dict]:
    """Return all courses whose code or name matches *ref* (case-insensitive)."""
    ref_lower = ref.lower()
    return [
        c for c in rules.get("courses", [])
        if c.get("course_code", "").lower() == ref_lower
        or ref_lower in c.get("name", "").lower()
    ]


# ---------------------------------------------------------------------------
# Transcript wrapper
# ---------------------------------------------------------------------------

class Transcript:
    """Wrapper around a list of completed-course dicts."""

    def __init__(self, entries: list[dict]):
        # entries: [{"course_code": str, "name": str, "grade": str, "grade_level": int}, ...]
        self._entries = entries
        self._by_code: dict[str, list[dict]] = {}
        for e in entries:
            self._by_code.setdefault(e["course_code"], []).append(e)

    def completed_codes(self) -> set[str]:
        return set(self._by_code.keys())

    def in_progress_codes(self) -> set[str]:
        """Codes the student is currently taking (interim grade, credit pending)."""
        return {
            e["course_code"] for e in self._entries
            if str(e.get("status", "completed")).lower() == "in_progress"
        }

    def best_grade(self, code: str) -> float:
        """Highest GPA earned for a given course code. 0.0 if not taken."""
        entries = self._by_code.get(code, [])
        return max((gpa(e["grade"]) for e in entries), default=0.0)

    def best_grade_at_year(self, code: str, year: int) -> float:
        """Best GPA for a given course code taken in a specific grade year."""
        return max(
            (gpa(e["grade"]) for e in self._by_code.get(code, [])
             if int(e.get("grade_level") or 0) == year),
            default=0.0,
        )

    def best_grade_in_group_at_year(self, rules: dict, group_name: str, year: int) -> tuple[float, str | None]:
        """Best (gpa, code) for a named group restricted to a specific grade year."""
        group = rules.get("course_groups", {}).get(group_name, [])
        best, best_code = 0.0, None
        for code in group:
            g = self.best_grade_at_year(code, year)
            if g > best:
                best, best_code = g, code
        return best, best_code

    def best_grade_in_group(self, rules: dict, group_name: str) -> tuple[float, str | None]:
        """Best (gpa, course_code) among all courses in a named group. (0.0, None) if none taken."""
        group = rules.get("course_groups", {}).get(group_name, [])
        best, best_code = 0.0, None
        for code in group:
            g = self.best_grade(code)
            if g > best:
                best, best_code = g, code
        return best, best_code

    def took_any_in_group(self, rules: dict, group_name: str) -> bool:
        """True if any course in the group was taken AND passed (grade >= PASSING_GPA).
        A failed course (E/F) does not satisfy a completion requirement."""
        group = rules.get("course_groups", {}).get(group_name, [])
        return any(self.best_grade(c) >= PASSING_GPA for c in group)

    def cumulative_weighted_gpa(self) -> float:
        if not self._entries:
            return 0.0
        return round(sum(gpa(e["grade"]) for e in self._entries) / len(self._entries), 3)

    def exam_taken(self, course_code: str) -> bool:
        for e in self._entries:
            if e.get("course_code") == course_code and e.get("exam_taken"):
                return True
        return False


# ---------------------------------------------------------------------------
# Prerequisite node evaluation (recursive)
# ---------------------------------------------------------------------------

# Friendly names for middle-school / synthetic codes that aren't in the catalog.
_MS_CODE_NAMES = {
    "ALGEBRA_I_8": "8th-grade Algebra I", "MS-ALG-ACC": "Accelerated Algebra I",
    "MS-ALG-REG": "8th-grade Algebra I", "MS-MTH": "Math 8", "MS-GEO-8": "8th-grade Geometry",
    "ITALIAN_8": "8th-grade Italian",
    "SCI8": "8th-grade Science", "ENG8": "8th-grade English", "LA8": "Language Arts 8",
    "SS8": "8th-grade Social Studies", "SPAN_8": "Spanish 8", "FR_8": "French 8",
    "LATIN_8": "Latin 8", "MS-SP8B": "Spanish 8B",
}

def _codes_to_names(codes: list[str], rules: dict) -> list[str]:
    code_map = {c["course_code"]: c.get("name", c["course_code"]) for c in rules.get("courses", [])}
    return [code_map.get(code) or _MS_CODE_NAMES.get(code, code) for code in codes]


def _enrich_transcript(rules: dict, transcript: list[dict]) -> list[dict]:
    """
    Inject synthetic RHS-equivalent entries for MS course codes that have an
    ms_equivalent* field in the rules JSON (e.g. ALGEBRA_I_8 → 3020,
    MS-SP8B → 4410).  Idempotent — skips codes already present.

    An ms_equivalent_min_gpa map on a course gates the mapping: the MS course
    only confers the RHS equivalent when its grade meets the threshold
    (e.g. regular 8th-grade Algebra I must be C+ to advance out of Algebra I).

    Transcript rows may carry WAMS *school* course codes (e.g. "581", "084B"),
    which are what the student sees and what we preserve for display. Those are
    first translated to the planner's MS-equivalent code (581 -> ALGEBRA_I_8)
    so prerequisites that reference planner codes resolve, then the planner code
    is mapped on to the RHS course as usual. Placement is therefore driven by the
    RHS rules, never inferred from the printed code alone.
    """
    ms_to_equiv: dict[str, str] = {}
    ms_min_gpa: dict[str, float] = {}
    for course in rules.get("courses", []):
        rhs = course["course_code"]
        constraints = course.get("constraints", {})
        for field in ("ms_equivalent", "ms_equivalent_alt", "ms_equivalent_alt2", "ms_equivalent_alt3"):
            ms = constraints.get(field, "")
            if ms:
                ms_to_equiv[ms.upper()] = rhs
        for ms_code, min_g in constraints.get("ms_equivalent_min_gpa", {}).items():
            ms_min_gpa[ms_code.upper()] = min_g

    existing = {e.get("course_code", "").upper() for e in transcript}
    enriched = list(transcript)

    # Hop 0: WAMS school code -> planner MS code (e.g. 581 -> ALGEBRA_I_8).
    # The printed WAMS code is kept; a synthetic planner-code row carrying the
    # same grade is appended so planner-code prerequisites can resolve.
    for entry in list(enriched):
        planner = wams_catalog.planner_code(entry.get("course_code", ""))
        if planner and planner.upper() not in existing:
            enriched.append({**entry, "course_code": planner})
            existing.add(planner.upper())

    # Hop 1: planner / RHS-equivalent code -> RHS course (e.g. ALGEBRA_I_8 -> 3020).
    for entry in list(enriched):
        ms = entry.get("course_code", "").upper()
        equiv = ms_to_equiv.get(ms)
        if not equiv or equiv.upper() in existing:
            continue
        # Honor a grade gate on the equivalence (e.g. regular Algebra I needs C+)
        gate = ms_min_gpa.get(ms)
        if gate is not None and gpa(str(entry.get("grade", ""))) < gate:
            continue
        enriched.append({**entry, "course_code": equiv})
        existing.add(equiv.upper())
    return enriched


def _eval_node(
    node: dict,
    transcript: Transcript,
    rules: dict,
    student_grade: int,
    current_schedule: list[str] | None = None,
) -> tuple[bool, list[str]]:
    """
    Recursively evaluate a single prerequisite node.
    Returns (passed: bool, blocking_reasons: list[str]).
    Concurrent/corequisite nodes always pass here — collected separately.
    """
    t = node.get("type", "none")

    if t == "none":
        return True, []

    if t == "not_automated":
        label = node.get("label", "this course")
        return False, [f"Prerequisites for {label} are not automated — confirm eligibility with counselor"]

    if t == "grade_level":
        lo, hi = node.get("min", 9), node.get("max", 12)
        if lo <= student_grade <= hi:
            return True, []
        return False, [f"Course only available grades {lo}–{hi} (student entering grade {student_grade})"]

    if t == "completed":
        codes = node.get("course_codes", [])
        for code in codes:
            if transcript.best_grade(code) >= PASSING_GPA:
                return True, []
        names = _codes_to_names(codes, rules)
        return False, [f"Must complete one of: {', '.join(names)}"]

    if t == "min_grade":
        codes = node.get("course_codes", [])
        min_g = node.get("min_gpa", 0.0)
        label = node.get("label", _gpa_to_letter(min_g))
        for code in codes:
            if transcript.best_grade(code) >= min_g:
                return True, []
        names = _codes_to_names(codes, rules)
        return False, [f"Need {label} or better in: {', '.join(names)}"]

    if t == "completed_group":
        group = node.get("group", "")
        if transcript.took_any_in_group(rules, group):
            return True, []
        label = node.get("group_label", group.replace("_", " "))
        return False, [f"Must complete any {label} course"]

    if t == "min_grade_group_all":
        # Like min_grade_group but ALL taken courses in the group must meet the
        # minimum. Used for science AP prerequisites where every prior
        # Enriched/Honors science must meet the threshold (not just the best).
        group = node.get("group", "")
        min_g = node.get("min_gpa", 0.0)
        label = node.get("label", _gpa_to_letter(min_g))
        group_label = node.get("group_label", group.replace("_", " "))
        group_codes = rules.get("course_groups", {}).get(group, [])
        taken = [(code, transcript.best_grade(code)) for code in group_codes
                 if transcript.best_grade(code) > 0]
        if not taken:
            return False, [f"No {group_label} course found"]
        failing = [code for code, g in taken if g < min_g]
        if failing:
            names = _codes_to_names(failing, rules)
            return False, [f"Need {label} or better in all {group_label} courses; below threshold: {', '.join(names)}"]
        return True, []

    if t == "min_grade_group":
        group = node.get("group", "")
        min_g = node.get("min_gpa", 0.0)
        label = node.get("label", _gpa_to_letter(min_g))
        group_label = node.get("group_label", group.replace("_", " "))
        best_g, _ = transcript.best_grade_in_group(rules, group)
        if best_g >= min_g:
            return True, []
        return False, [f"Need {label} or better in any {group_label} course"]

    if t in ("concurrent", "concurrent_group"):
        # When a current_schedule is provided, enforce concurrent requirements.
        # Without a schedule context (None), soft-pass and collect as corequisite.
        if current_schedule is not None:
            if t == "concurrent":
                codes = node.get("course_codes", [])
                if not any(c in current_schedule for c in codes):
                    names = _codes_to_names(codes, rules)
                    return False, [f"Must take {', '.join(names)} concurrently"]
            else:
                group = node.get("group", "")
                group_label = node.get("group_label", group.replace("_", " "))
                group_codes = set(rules.get("course_groups", {}).get(group, []))
                # Also count courses already in the transcript (placed/completed)
                in_schedule = set(current_schedule) & group_codes
                in_transcript = transcript.completed_codes() & group_codes
                if not (in_schedule | in_transcript):
                    return False, [f"Must be enrolled concurrently in {group_label}"]
        return True, []

    if t == "cumulative_gpa":
        min_g = node.get("min_gpa", 0.0)
        actual = transcript.cumulative_weighted_gpa()
        if actual >= min_g:
            return True, []
        return False, [f"Cumulative GPA {actual:.2f} below required {min_g:.1f}"]

    if t == "exam_taken":
        codes = node.get("course_codes", [])
        for code in codes:
            if transcript.exam_taken(code):
                return True, []
        names = _codes_to_names(codes, rules)
        return False, [f"Must have taken the AP exam for: {', '.join(names)}"]

    if t == "prior_year_min_grade_group":
        # Requires a minimum grade in a named course group taken specifically in
        # the year immediately preceding student_grade (not any prior year).
        group = node.get("group", "")
        min_g = node.get("min_gpa", 0.0)
        label = node.get("label", _gpa_to_letter(min_g))
        gl = node.get("group_label", group.replace("_", " "))
        prior_year = student_grade - 1
        best_g, _ = transcript.best_grade_in_group_at_year(rules, group, prior_year)
        if best_g >= min_g:
            return True, []
        return False, [f"Need {label} or better in {gl} taken in grade {prior_year}"]

    if t == "counselor_verification":
        # An alternative qualification the engine cannot confirm on its own
        # (e.g. a proficiency-assessment score). Never auto-satisfied — it is
        # surfaced in the description as requiring counselor verification.
        label = node.get("label", "counselor verification")
        return False, [f"{label} — requires counselor verification"]

    if t == "all_of":
        all_reasons: list[str] = []
        for child in node.get("conditions", []):
            ok, reasons = _eval_node(child, transcript, rules, student_grade, current_schedule)
            if not ok:
                all_reasons.extend(reasons)
        return len(all_reasons) == 0, all_reasons

    if t == "any_of":
        child_reasons: list[str] = []
        for child in node.get("conditions", []):
            ok, reasons = _eval_node(child, transcript, rules, student_grade, current_schedule)
            if ok:
                return True, []
            child_reasons.extend(reasons)
        return False, [f"Need one of: [{' | '.join(child_reasons)}]"]

    return False, [f"Unknown prerequisite type: '{t}'"]


def _has_concurrent(node: dict) -> bool:
    """Return True if a prerequisite tree contains a concurrent requirement."""
    t = node.get("type", "none")
    if t in ("concurrent", "concurrent_group"):
        return True
    if t in ("all_of", "any_of"):
        return any(_has_concurrent(child) for child in node.get("conditions", []))
    return False


def _prereq_referenced_codes(node: dict, rules: dict) -> set[str]:
    """All course codes referenced anywhere in a prerequisite tree, expanding
    named groups to their member codes."""
    codes: set[str] = set()
    t = node.get("type", "none")
    codes.update(node.get("course_codes", []))
    group = node.get("group")
    if group:
        codes.update(rules.get("course_groups", {}).get(group, []))
    for child in node.get("conditions", []):
        codes |= _prereq_referenced_codes(child, rules)
    return codes


def _prereq_summary(node: dict, rules: dict) -> str:
    """Plain-language description of a prerequisite tree, independent of whether
    the student currently meets it (so it displays even for eligible courses)."""
    t = node.get("type", "none")
    if t == "none":
        return "None"
    if t == "not_automated":
        return "Prerequisite grade not verified — confirm with counselor"
    if t == "grade_level":
        return ""   # grade-availability, not a prerequisite
    if t == "min_grade":
        label = node.get("label", "a passing grade")
        names = _codes_to_names(node.get("course_codes", []), rules)
        return f"{label} or better in {' or '.join(names)}"
    if t in ("min_grade_group", "min_grade_group_all"):
        label = node.get("label", "a passing grade")
        gl = node.get("group_label", node.get("group", "").replace("_", " "))
        return f"{label} or better in {gl}"
    if t == "completed":
        names = _codes_to_names(node.get("course_codes", []), rules)
        return f"Completed {' or '.join(names)}"
    if t == "completed_group":
        gl = node.get("group_label", node.get("group", "").replace("_", " "))
        return f"Completed {gl}"
    if t in ("concurrent", "concurrent_group"):
        gl = node.get("group_label") or ", ".join(_codes_to_names(node.get("course_codes", []), rules)) \
            or node.get("group", "").replace("_", " ")
        return f"Concurrent enrollment in {gl}"
    if t == "cumulative_gpa":
        return f"Cumulative GPA of {node.get('min_gpa', 0):.1f}+"
    if t == "exam_taken":
        names = _codes_to_names(node.get("course_codes", []), rules)
        return f"AP exam taken for {' or '.join(names)}"
    if t == "prior_year_min_grade_group":
        label = node.get("label", "a passing grade")
        gl = node.get("group_label", node.get("group", "").replace("_", " "))
        return f"{label} or better in {gl} in the preceding year"
    if t == "counselor_verification":
        return f"{node.get('label', 'counselor verification')} (requires counselor verification)"
    if t == "all_of":
        parts = [s for s in (_prereq_summary(c, rules) for c in node.get("conditions", [])) if s and s != "None"]
        return " and ".join(parts) if parts else "None"
    if t == "any_of":
        parts = [s for s in (_prereq_summary(c, rules) for c in node.get("conditions", [])) if s and s != "None"]
        return " or ".join(parts) if parts else "None"
    return ""


def _collect_coreqs(node: dict, rules: dict) -> list[str]:
    """Walk prereq tree and return all concurrent-enrollment requirements as strings."""
    result: list[str] = []
    t = node.get("type", "none")
    if t == "concurrent":
        codes = node.get("course_codes", [])
        names = _codes_to_names(codes, rules)
        result.append(f"Concurrent enrollment required in: {', '.join(names)}")
    elif t == "concurrent_group":
        label = node.get("group_label", node.get("group", "").replace("_", " "))
        # group_label often already reads "… or higher"; don't duplicate it.
        suffix = "" if "or higher" in label.lower() else " or higher"
        result.append(f"Concurrent enrollment required in: {label}{suffix}")
    elif t in ("all_of", "any_of"):
        for child in node.get("conditions", []):
            result.extend(_collect_coreqs(child, rules))
    return result


# ---------------------------------------------------------------------------
# Public evaluate() function
# ---------------------------------------------------------------------------

def evaluate(
    rules: dict,
    transcript: list[dict],
    course_code: str,
    student_grade: int,
    current_schedule: list[str] | None = None,
    school_year_start: int | None = None,
) -> dict:
    """
    Evaluate whether a student is eligible for *course_code* in *student_grade*.

    Parameters
    ----------
    rules         : loaded rules JSON (from _load())
    transcript    : list of dicts [{course_code, name, grade, grade_level}]
                    Add {"exam_taken": True} to mark AP exam completion.
    course_code   : target course code (e.g. "230A")
    student_grade : grade the student will be *entering* (10, 11, or 12)

    Returns
    -------
    dict with keys:
      eligible         : bool — can the student take this course?
      course_code      : str
      course_name      : str
      prereqs_met      : bool
      grade_level_ok   : bool
      reasons          : list[str]  — blocking reasons if not eligible
      warnings         : list[str]  — non-blocking notes
      corequisites     : list[str]  — concurrent enrollment requirements
      constraints      : dict       — scheduling flags
    """
    # Exclude records for grade years beyond the student's entering grade — they
    # cannot have been completed and must not satisfy prerequisites or earn credit.
    # This applies regardless of status: a future-year in-progress record is not
    # a legitimate current-year course (grade_level == student_grade) and must
    # not unlock courses the student hasn't yet earned the right to take.
    effective_transcript = [
        e for e in transcript
        if int(e.get("grade_level") or 0) <= student_grade
    ]
    tx = Transcript(_enrich_transcript(rules, effective_transcript))
    course_map = {c["course_code"]: c for c in rules.get("courses", [])}
    course = course_map.get(course_code)

    if course is None:
        return {
            "eligible": False,
            "course_code": course_code,
            "course_name": "UNKNOWN",
            "prereqs_met": False,
            "grade_level_ok": False,
            "reasons": [f"Course code '{course_code}' not found in rules file"],
            "warnings": [],
            "corequisites": [],
            "constraints": {},
        }

    reasons: list[str] = []
    warnings: list[str] = []

    # Grade level
    grade_levels = course.get("grade_levels", [9, 10, 11, 12])
    grade_level_ok = student_grade in grade_levels
    if not grade_level_ok:
        reasons.append(f"Only available in grades {min(grade_levels)}–{max(grade_levels)}")

    # AP Grade 9 hard block
    if course.get("level") == "AP" and student_grade == 9:
        reasons.append("No AP courses permitted in Grade 9")

    # Already taken. A course passed (grade >= PASSING_GPA) cannot be repeated
    # for credit and is not re-recommended. A failed course (E/F) remains
    # eligible so it can be recovered/retaken.
    already_passed = (
        course_code in tx.completed_codes()
        and tx.best_grade(course_code) >= PASSING_GPA
    )
    if already_passed:
        reasons.append("Already completed and passed — cannot repeat for credit")
    elif course_code in tx.completed_codes():
        warnings.append("Previously attempted (not passed) — eligible for recovery/retake")

    # Prerequisites
    prereq_node = course.get("prerequisites", {"type": "none"})
    prereqs_met, prereq_reasons = _eval_node(prereq_node, tx, rules, student_grade, current_schedule)
    reasons.extend(prereq_reasons)

    # Conditional eligibility — the course is eligible, but on an assumption
    # not yet confirmed:
    #   (a) a concurrent requirement that can't be checked without a schedule, or
    #   (b) a prerequisite satisfied by an IN-PROGRESS course (interim grade),
    #       so eligibility is provisional on finishing that course.
    in_prog = tx.in_progress_codes()
    prereq_codes = _prereq_referenced_codes(prereq_node, rules)
    depends_on_in_progress = prereqs_met and bool(prereq_codes & in_prog)
    conditional = prereqs_met and (
        (current_schedule is None and _has_concurrent(prereq_node))
        or depends_on_in_progress
    )
    if depends_on_in_progress:
        pending = sorted(prereq_codes & in_prog)
        warnings.append(
            "Provisional: eligibility depends on in-progress course(s) "
            f"({', '.join(_codes_to_names(pending, rules))}) — confirm after final grades."
        )

    # Corequisites
    corequisites = _collect_coreqs(prereq_node, rules)
    for coq in course.get("corequisites", []):
        names = _codes_to_names(coq.get("course_codes", []), rules)
        corequisites.append(f"Must also enroll in: {', '.join(names)}")

    # Constraints
    raw = course.get("constraints", {})
    approval_required = raw.get("approval_required", False)
    constraints = {
        "requires_study_hall": raw.get("requires_study_hall", False),
        "summer_work": raw.get("summer_work", False),
        "biannual": raw.get("biannual", False),
        "ap_course": course.get("level") == "AP",
        "dual_enrollment": raw.get("dual_enrollment"),
        "fulfills": raw.get("fulfills", []),
        "approval_required": approval_required,
    }

    # Courses gated by teacher recommendation / department appeal are eligible by
    # grade/prereq but NOT unconditional — surface the advisory so the plan is
    # not presented as a guaranteed placement.
    if approval_required:
        warnings.append(
            "Meets grade/prerequisite thresholds, but placement is not unconditional — "
            "teacher recommendation and department/supervisor appeal approval required."
        )

    biannual_parity = raw.get("biannual_parity")
    if biannual_parity:
        constraints["biannual_parity"] = biannual_parity
        if school_year_start is not None:
            # Anchor: 2026 = A year (even). even parity → available in even-start years.
            is_even_start = school_year_start % 2 == 0
            offered = (biannual_parity == "even") == is_even_start
            if not offered:
                reasons.append(
                    f"Not offered this school year ({school_year_start}–{school_year_start+1}); "
                    f"available in {'even' if biannual_parity == 'even' else 'odd'}-year starts "
                    f"(e.g. {school_year_start + 1}–{school_year_start + 2})"
                )
        else:
            warnings.append(
                f"Biannual course (runs {biannual_parity} school-year starts) — "
                "confirm availability with counselor"
            )

    eligible = (
        grade_level_ok
        and prereqs_met
        and not already_passed
        and not reasons  # covers AP-grade-9 block, rotation-parity block, and any other reason
    )

    return {
        "eligible": eligible,
        "conditional": conditional,
        "course_code": course_code,
        "course_name": course.get("name", ""),
        "prereqs_met": prereqs_met,
        "grade_level_ok": grade_level_ok,
        "reasons": reasons,
        "warnings": warnings,
        "corequisites": corequisites,
        "constraints": constraints,
        "prereq_summary": _prereq_summary(prereq_node, rules),
        "validation_tier": course.get("validation_tier", "full"),
        "recommendation_mode": course.get("recommendation_mode", "preserve_existing"),
    }
