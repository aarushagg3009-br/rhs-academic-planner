"""
recommender_api.py
FastAPI web server for the RHS course recommendation system.
"""
from __future__ import annotations

import json
import os
import re
from difflib import get_close_matches
from pathlib import Path
from typing import Annotated, Literal, Optional

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi import Path as FPath
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator

from catalog_loader import load_merged_rules
from evaluator import _load, evaluate
from recommender import build_slate, build_multi_year_plan, check_graduation, needs_math_support, TIER_GRADE_TARGET
from transcript_analysis import (
    rhs_gpa, hs_credits, latest_completed_grade, remaining_credits,
    current_grade_level, planning_start_grade, classify_courses,
)
import wams_catalog

load_dotenv()

# ---------------------------------------------------------------------------
# Load rules once at import time
# ---------------------------------------------------------------------------

_rules_path = os.environ.get(
    "RHS_RULES_PATH",
    str(Path(__file__).parent / "RHS_POS_2026-2027_rules.json"),
)
try:
    _rules: dict = load_merged_rules(_load(_rules_path))
except FileNotFoundError as exc:
    raise RuntimeError(
        f"Rules file not found: {_rules_path}. Set RHS_RULES_PATH in .env"
    ) from exc


app = FastAPI(
    title="RHS Course Recommendation API",
    description="Prerequisite-validated course planning for Ridge High School students.",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

import uuid as _uuid
from datetime import datetime, timezone

from fastapi import Request, Header
from fastapi.responses import Response, HTMLResponse, JSONResponse
from sqlalchemy.orm import Session

# ---------------------------------------------------------------------------
# Analytics DB — imported as a separate module so failures never block startup.
# All analytics writes are wrapped in try/except (DB-05).
# ---------------------------------------------------------------------------
try:
    import analytics_db as _adb
    _adb.run_migrations()
except Exception as _adb_init_err:
    import types as _types
    import logging as _logging
    _logging.getLogger(__name__).error(
        "Analytics DB setup failed (%s) — analytics disabled, planning continues",
        type(_adb_init_err).__name__,
    )
    # Provide a stub so code that calls _adb.* degrades gracefully
    _adb = _types.SimpleNamespace(  # type: ignore[assignment]
        engine=None,
        _DB_AVAILABLE=False,
        _DB_ERROR=type(_adb_init_err).__name__,
        QA_MODE=False,
        ALLOWED_SOURCES=frozenset(),
        ALLOWED_CAMPAIGNS=frozenset(),
        CAMPAIGN_REGISTRY=[],
        ALLOWED_EVENT_PROPS={},
        ALLOWED_FEEDBACK_CATEGORIES=frozenset(),
        ALLOWED_USEFULNESS=frozenset({"significantly", "somewhat", "no"}),
        ALLOWED_FEEDBACK_TYPES=frozenset({"rating", "issue", "feedback"}),
        ALLOWED_FEEDBACK_STATUSES=frozenset({"new", "in_progress", "resolved"}),
        User=None, AnalyticsSession=None, AnalyticsEvent=None, Feedback=None,
        get_analytics_status=lambda: {"db_available": False, "db_error": type(_adb_init_err).__name__},
        get_kpis=lambda *a, **k: {},
        get_daily_trend=lambda *a, **k: [],
        get_funnel=lambda *a, **k: [],
        get_attribution=lambda *a, **k: [],
        get_feature_usage=lambda *a, **k: [],
        get_reliability_stats=lambda *a, **k: {},
        get_feedback_list=lambda *a, **k: {"items": [], "total": 0, "page": 1, "page_size": 20},
        update_feedback_status=lambda *a, **k: False,
        delete_feedback_comment=lambda *a, **k: False,
        export_csv_data=lambda *a, **k: {},
        get_monthly_report=lambda *a, **k: {},
        generate_deletion_token=lambda: ("", ""),
        verify_deletion_token=lambda *a: False,
        verify_admin_key=lambda *a: False,
        check_rate_limit=lambda *a: True,
        normalize_attribution=lambda s, c: (s or "direct", c or "unknown"),
        validate_event_props=lambda t, p: {},
        _utcnow=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        _date_to_dt=lambda s, end=False: datetime.strptime(s, "%Y-%m-%d"),
    )

# Use analytics engine if available; never create a new one here
_engine = _adb.engine

# ---------------------------------------------------------------------------

_APP_API_KEY = os.environ.get("APP_API_KEY", "")
# _get_admin_key reads env dynamically so tests can set APP_API_KEY after module import
def _get_admin_key() -> str:
    return os.environ.get("APP_API_KEY", _APP_API_KEY)


def _require_admin(request: Request, x_api_key: Optional[str] = None) -> None:
    """
    Validate admin key from X-API-Key header ONLY (never query params — SEC-01).
    Uses constant-time comparison (SEC-01). Fails closed when key not configured.
    Reads APP_API_KEY dynamically so test environments can set it after import.
    DEF-16: Rate-limits failed admin attempts per remote host.
    """
    app_key = _get_admin_key()
    if not app_key:
        raise HTTPException(status_code=503, detail="Admin endpoint requires APP_API_KEY to be configured.")
    provided = x_api_key or request.headers.get("X-API-Key", "")
    # Rate-limit admin attempts (DEF-16); use forwarded IP when behind a proxy
    client_ip = request.headers.get("X-Forwarded-For", "").split(",")[0].strip() or "unknown"
    if not _adb.check_rate_limit(f"admin:{client_ip}", 30):
        raise HTTPException(status_code=429, detail="Too many admin requests.")
    if not _adb.verify_admin_key(provided, app_key):
        raise HTTPException(status_code=401, detail="Valid X-API-Key header required.")


def _is_qa_mode() -> bool:
    """Read QA_MODE env var dynamically so tests can set it after module import."""
    return os.environ.get("QA_MODE", "false").lower() in ("true", "1", "yes")


def _no_cache_headers() -> dict:
    return {"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"}


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["ngrok-skip-browser-warning"] = "true"
    # SEC-02: prevent caching of admin and analytics API responses
    path = request.url.path
    if path in ("/stats", "/admin/feedback", "/admin/export", "/admin/monthly-report") or \
       path.startswith("/admin/feedback/") or path.startswith("/track/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        response.headers["Pragma"] = "no-cache"
    return response

@app.get("/", response_class=HTMLResponse)
async def serve_frontend():
    html = (Path(__file__).parent / "frontend" / "index.html").read_text()
    return HTMLResponse(content=html)

# --- PWA (installable app) files -------------------------------------------
_PWA_DIR = Path(__file__).parent / "frontend" / "pwa"
_PWA_TYPES = {".png": "image/png", ".webmanifest": "application/manifest+json"}

@app.get("/sw.js", include_in_schema=False)
async def serve_service_worker():
    # Served from the site root so the service worker can control the whole app.
    return Response(
        (_PWA_DIR / "sw.js").read_text(),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


_FRONTEND_DIR = Path(__file__).parent / "frontend"

@app.get("/roadmap.js", include_in_schema=False)
async def serve_roadmap_js():
    # Four-year roadmap presentation component (vanilla JS, no deps, no AI).
    return Response(
        (_FRONTEND_DIR / "roadmap.js").read_text(),
        media_type="application/javascript",
    )

@app.get("/roadmap.css", include_in_schema=False)
async def serve_roadmap_css():
    return Response(
        (_FRONTEND_DIR / "roadmap.css").read_text(),
        media_type="text/css",
    )

@app.get("/pwa/{filename}", include_in_schema=False)
async def serve_pwa_file(filename: str):
    path = _PWA_DIR / filename
    if "/" in filename or path.suffix not in _PWA_TYPES or not path.is_file():
        return Response(status_code=404)
    return Response(path.read_bytes(), media_type=_PWA_TYPES[path.suffix])

@app.get("/admin", response_class=HTMLResponse)
async def serve_stats_dashboard():
    html = (Path(__file__).parent / "frontend" / "stats.html").read_text()
    return HTMLResponse(content=html)

@app.get("/privacy", response_class=HTMLResponse)
async def serve_privacy():
    html = (Path(__file__).parent / "frontend" / "privacy.html").read_text()
    return HTMLResponse(content=html)

# ---------------------------------------------------------------------------
# Shared type aliases
# ---------------------------------------------------------------------------

CareerTrack = Literal[
    "business_finance",
    "computer_science",
    "medicine_premed",
    "engineering",
    "law_polisci",
    "humanities_history",
    "social_sciences",
    "creative_arts",
]

CollegeTier = Literal[
    "ivy_top10",
    "top20_30",
    "top50_regionals",
    "state_flagship",
    "liberal_arts",
    "community_college",
]

_VALID_GRADES = frozenset(
    {"A+", "A", "A-", "B+", "B", "B-", "C+", "C", "C-", "D+", "D", "D-",
     "E", "F", "P"}  # E = RHS failing grade; P = pass (pass/fail courses)
)

# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------


class TranscriptEntry(BaseModel):
    course_code: str = Field(..., min_length=1, description="RHS course code, e.g. '120C'")
    name: str = Field(default="", description="Course name (optional — used for display only)")
    grade: str = Field(default="", description="Letter grade earned, e.g. 'B+' (blank for in-progress courses)")
    grade_level: int = Field(..., ge=8, le=12, description="Grade level when the course was taken (8 for middle-school courses)")
    exam_taken: bool = Field(default=False, description="True if the AP exam was taken for this course")
    credits: Optional[float] = Field(default=None, allow_inf_nan=False, description="Credit value (looked up from catalog when omitted)")
    status: Literal["completed", "in_progress"] = Field(
        default="completed",
        description="'completed' = final grade, earned credit; 'in_progress' = current course, interim grade, credit pending",
    )
    mp_grades: list[str] = Field(
        default_factory=list,
        description="Marking-period / quarter grades, kept separate from the final grade",
    )
    provisional_grade: bool = Field(
        default=False,
        description="True when `grade` is a marking-period grade used for projected placement only (no final grade yet)",
    )

    @field_validator("grade")
    @classmethod
    def _check_grade(cls, v: str) -> str:
        normalized = v.strip().upper()
        # Blank grade is allowed for in-progress courses (no final grade yet).
        if normalized and normalized not in _VALID_GRADES:
            raise ValueError(
                f"'{v}' is not a valid letter grade. "
                f"Accepted values: {', '.join(sorted(_VALID_GRADES))}"
            )
        return normalized

    @field_validator("course_code")
    @classmethod
    def _normalize_code(cls, v: str) -> str:
        # Normalize first, then require non-empty — reject whitespace-only codes (QA-031).
        normalized = v.strip().upper()
        if not normalized:
            raise ValueError("course_code cannot be blank or whitespace-only")
        return normalized


class StudentProfile(BaseModel):
    transcript: list[TranscriptEntry] = Field(
        default_factory=list,
        description="All courses the student has completed, with grades",
    )
    student_grade: int = Field(
        ...,
        ge=9,
        le=12,
        description="Grade the student is ENTERING (e.g. 10 means they are entering 10th grade)",
    )
    career_tracks: list[CareerTrack] = Field(
        default_factory=list,
        description="Up to 3 career interest areas that boost relevant course scores",
    )
    target_tier: CollegeTier = Field(
        default="state_flagship",
        description="College selectivity target — controls how heavily AP/Honors courses are weighted",
    )
    preferred_language: Optional[str] = Field(
        default=None,
        description="Language the student wants to study/continue (spanish, french, latin, italian, asl). None = no preference.",
    )
    selections: Optional[dict] = Field(
        default=None,
        description="Locked course choices per year: {'grade_11': {'math': '3070'}}. Rebuilds the plan with these fixed, revalidating concurrent prereqs and downstream years.",
    )
    school_year_start: Optional[int] = Field(
        default=None,
        ge=2020,
        le=2050,
        description="Fall start year of the school year the student is entering (e.g. 2026 for 2026-27). Used to enforce biannual course availability. If omitted, rotation is flagged for counselor confirmation.",
    )


class EvaluateRequest(BaseModel):
    transcript: list[TranscriptEntry] = Field(
        default_factory=list,
        description="Student's completed courses",
    )
    student_grade: int = Field(
        ...,
        ge=9,
        le=12,
        description="Grade the student is entering",
    )
    school_year_start: Optional[int] = Field(
        default=None,
        ge=2020,
        le=2050,
        description="Fall start year of the school year (e.g. 2026 for 2026-27). Used to enforce biannual course availability. If omitted, rotation is flagged for counselor confirmation.",
    )


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.get("/health", tags=["meta"])
def health() -> dict:
    """Liveness check. Returns the number of courses loaded from the rules file."""
    return {"status": "ok", "courses_loaded": len(_rules.get("courses", []))}


@app.get("/courses", tags=["catalog"])
def list_courses(
    department: Optional[str] = None,
    level: Optional[str] = None,
) -> list[dict]:
    """
    Return all courses in the catalog.

    Optional query params:
    - **department**: filter by department name (case-insensitive), e.g. `Science`
    - **level**: filter by level (case-insensitive), e.g. `AP`, `Honors`, `CP`
    """
    courses = _rules.get("courses", [])
    if department:
        courses = [c for c in courses if c.get("department", "").lower() == department.lower()]
    if level:
        courses = [c for c in courses if (c.get("level") or "").lower() == level.lower()]
    return [
        {
            "course_code": c["course_code"],
            "name": c.get("name", ""),
            "department": c.get("department", ""),
            "level": c.get("level", ""),
            "credits": c.get("credits", 0),
            "grade_levels": c.get("grade_levels", []),
            "validation_tier": c.get("validation_tier", "full"),
            "recommendation_mode": c.get("recommendation_mode", "preserve_existing"),
            "source_pdf_page": (c.get("source") or {}).get("pdf_page"),
            "prerequisite_text": (c.get("source") or {}).get("prerequisite_text"),
            "grade_levels_policy": c.get("grade_levels_policy"),
        }
        for c in courses
    ]


@app.get("/courses/grade8", tags=["catalog"])
def list_grade8_courses() -> list[dict]:
    """
    WAMS Grade-8 catalog for manual entry when a transcript row is Grade 8.
    Each item carries the school course code (leading zeros preserved), the
    canonical name, the Ridge placement code (null when none), and aliases.
    """
    return [
        {
            "course_code": g["wams_code"],          # school code, leading zeros kept
            "name": g["name"],
            "planner_code": g["planner_code"],      # Ridge placement code or null
            "category": g["category"],
            "role": g["role"],
            "aliases": g["aliases"],
            "grade_levels": [8],
        }
        for g in wams_catalog.grade8_courses()
    ]


@app.post("/evaluate/{course_code}", tags=["eligibility"])
def evaluate_course(
    course_code: Annotated[str, FPath(description="RHS course code, e.g. '120C'")],
    body: EvaluateRequest,
) -> dict:
    """
    Check whether a student is eligible for a specific course.

    Returns:
    - **eligible**: whether the student can take this course
    - **prereqs_met**: whether all prerequisites are satisfied
    - **grade_level_ok**: whether the course is offered at the student's grade
    - **reasons**: blocking reasons if not eligible
    - **warnings**: non-blocking notes (biannual availability, already taken, etc.)
    - **corequisites**: courses that must be taken concurrently
    - **constraints**: scheduling flags (study hall, summer work, dual enrollment, etc.)
    """
    code = course_code.strip().upper()
    tx_dicts = [e.model_dump() for e in body.transcript]
    result = evaluate(_rules, tx_dicts, code, body.student_grade,
                      school_year_start=body.school_year_start)
    if result["course_name"] == "UNKNOWN":
        raise HTTPException(status_code=404, detail=f"Course code '{code}' not found in the catalog")
    return result


_CATALOG_BY_CODE = {c["course_code"].upper(): c for c in _rules.get("courses", [])}

# Mutually exclusive credit variant lookup (built from merged catalog).
# variant_code → parent_code for all credit variants that share a parent.
_VARIANT_PARENT: dict[str, str] = {}
_MUTEX_CODES: set[str] = set()  # all codes involved in mutual exclusivity groups
for _c in _rules.get("courses", []):
    if _c.get("parent_course_code") and _c.get("mutually_exclusive_with_parent_in_same_year"):
        _vc = _c["course_code"].upper()
        _pc = _c["parent_course_code"].upper()
        _VARIANT_PARENT[_vc] = _pc
        _MUTEX_CODES.add(_vc)
        _MUTEX_CODES.add(_pc)

# Supported synthetic PE/Health transcript identifiers (QA-011). These marking-
# period / year-level records aren't in the catalog but are legitimate, so they
# are recognized by *validated format only* — never by a "PE"/"HLTH" prefix or a
# name containing "Health". Accepted: PE9..PE12 with an optional -1..-4 marking
# period (e.g. PE9-1), HLTH9..HLTH12 (optional), and MS-PE.
_SYNTHETIC_PE_RE = re.compile(r"^(PE(9|1[0-2])(-[1-4])?|HLTH(9|1[0-2])?|MS-PE)$")
_SYNTHETIC_PE_PERIOD_RE = re.compile(r"^(PE(9|1[0-2])-[1-4]|HLTH(9|1[0-2])?)$")  # sub-year codes
# Full-year PE codes (PE9..PE12) may carry up to 5 credits; period/Health codes cap at 1.25.
_MAX_SYNTHETIC_PE_CREDITS = 5.0
_MAX_SYNTHETIC_PE_PERIOD_CREDITS = 1.25

def _is_synthetic_pe_health(code: str) -> bool:
    return bool(_SYNTHETIC_PE_RE.match(str(code or "").strip().upper()))

def _enrich_for_analysis(entry: dict) -> dict:
    """Fill credits / department / level / grading from the catalog when absent."""
    code = str(entry.get("course_code", "")).upper()
    cat = _CATALOG_BY_CODE.get(code, {})
    out = dict(entry)
    if out.get("credits") is None:
        out["credits"] = cat.get("credits", 0)
    out.setdefault("department", cat.get("department", ""))
    # If the catalog explicitly stores level=None (unresolved CP/AP choice), mark
    # level_unresolved so rhs_gpa() does not silently default to CP weighting.
    if cat and "level" in cat and cat["level"] is None:
        out["level_unresolved"] = True
        out.setdefault("level", "")  # collapse None to empty string
    else:
        out.setdefault("level", cat.get("level", ""))
    out.setdefault("grading", cat.get("grading", ""))
    out.setdefault("constraints", cat.get("constraints", {}))
    # PE code/year consistency: PE9-* codes must be in grade year 9, etc.
    # If mismatched, zero out credits so graduation and GPA accounting agree
    # with the validation pass (QA-033).
    m = _SYNTHETIC_PE_RE.match(code)
    if m and m.group(2):
        try:
            code_year = int(m.group(2))
            gl = int(out.get("grade_level") or 0)
            if gl >= 9 and code_year != gl:
                out["credits"] = 0
        except (TypeError, ValueError):
            pass
    return out


def _prepare_eligible_tx(profile: StudentProfile) -> tuple[list[dict], list[str]]:
    """
    Run the full transcript validation and normalization pipeline.

    Returns (eligible_tx, selection_warnings).  Raises HTTPException on invalid
    input.  Both /recommend and /recommend/full must call this so they operate on
    the same validated, capped, deduplicated dataset.
    """
    raw_tx = [e.model_dump() for e in profile.transcript]

    def _glevel(e) -> int:
        try:
            return int(e.get("grade_level") or 0)
        except (TypeError, ValueError):
            return 0

    raw_tx.sort(key=lambda e: _glevel(e))

    def _normalise_credits(e: dict, code: str, in_catalog: bool, synthetic_pe: bool) -> dict:
        label = code or str(e.get("name", "") or "course")
        cr = e.get("credits")
        if cr is None:
            return e
        try:
            crf = float(cr)
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail=f"Credits for '{label}' must be a number.")
        if crf < 0:
            raise HTTPException(status_code=422, detail=f"Credits for '{label}' cannot be negative.")
        if in_catalog:
            cat_cr = float(_CATALOG_BY_CODE[code].get("credits", 0) or 0)
            if cat_cr and crf > cat_cr:
                return {**e, "credits": cat_cr}
        elif synthetic_pe:
            is_period = bool(_SYNTHETIC_PE_PERIOD_RE.match(code))
            cap = _MAX_SYNTHETIC_PE_PERIOD_CREDITS if is_period else _MAX_SYNTHETIC_PE_CREDITS
            if crf > cap:
                return {**e, "credits": cap}
        return e

    _seen: dict[tuple[str, int], tuple] = {}
    tx_dicts: list[dict] = []
    for e in raw_tx:
        code = str(e.get("course_code", "")).strip().upper()
        grade = str(e.get("grade", "")).strip().upper()
        glevel = _glevel(e)
        status = str(e.get("status", "completed")).strip().lower()
        label = code or str(e.get("name", "") or "course")
        in_catalog = code in _CATALOG_BY_CODE
        synthetic_pe = (not in_catalog) and _is_synthetic_pe_health(code)

        if synthetic_pe and glevel >= 9:
            m = _SYNTHETIC_PE_RE.match(code)
            if m and m.group(2):
                code_year = int(m.group(2))
                if code_year != glevel:
                    e = {**e, "credits": 0, "unrecognized_code": True}
                    tx_dicts.append(e)
                    continue

        entering = profile.student_grade
        if glevel >= 9 and glevel > entering:
            e = {**e, "credits": 0, "_future_year": True}

        if e.get("provisional_grade") and status == "completed":
            e = {**e, "status": "in_progress"}
            status = "in_progress"

        e = _normalise_credits(e, code, in_catalog, synthetic_pe)

        if glevel >= 9 and code and not in_catalog and not synthetic_pe and not e.get("unrecognized_code"):
            e = {**e, "credits": 0, "unrecognized_code": True}

        if code:
            key = (code, glevel)
            sig = (grade, status, e.get("credits"))
            if key in _seen:
                if _seen[key] != sig:
                    raise HTTPException(
                        status_code=422,
                        detail=(
                            f"Conflicting records for course '{code}' in grade {glevel}: the same "
                            f"course and grade year appears with a different grade, status or credit "
                            f"value. Resolve the conflict before generating a plan."
                        ),
                    )
                continue
            _seen[key] = sig
        tx_dicts.append(e)

    # --- Cross-year repeat / credit-recovery logic (QA-033) ---
    _FAIL_GRADES = {"E", "F"}
    _EXCLUSIVE_CATS = {"geometry", "algebra_1", "algebra_2"}
    _all_codes_seen: dict[str, tuple[str, int, bool]] = {}
    _cat_first_pass: dict[str, tuple[str, int]] = {}
    _cat_first_fail: dict[str, tuple[str, int]] = {}
    new_tx: list[dict] = []
    for e in tx_dicts:
        # Future-year records are not real history — skip them here so they never
        # trigger a false "already completed" 422 for a past-year enrollment of the
        # same course code.
        if e.get("_future_year"):
            new_tx.append(e)
            continue

        code = str(e.get("course_code", "")).strip().upper()
        grade = str(e.get("grade", "")).strip().upper()
        glevel = _glevel(e)
        passed = grade and grade not in _FAIL_GRADES
        cat_entry = _CATALOG_BY_CODE.get(code, {})
        fulfills = cat_entry.get("constraints", {}).get("fulfills", [])
        skip = False

        if code and code in _all_codes_seen:
            prev_grade, prev_year, prev_passed = _all_codes_seen[code]
            if prev_year != glevel:
                if prev_passed:
                    raise HTTPException(
                        status_code=422,
                        detail=(
                            f"Course '{code}' was already completed with grade {prev_grade} "
                            f"in grade {prev_year}. A passed course cannot be retaken for "
                            f"additional credit."
                        ),
                    )
        if code and code not in _all_codes_seen:
            _all_codes_seen[code] = (grade, glevel, passed)
        elif code:
            _all_codes_seen[code] = (grade, glevel, passed)

        for cat in fulfills:
            if cat not in _EXCLUSIVE_CATS:
                continue
            if cat in _cat_first_pass:
                prev_code, prev_year = _cat_first_pass[cat]
                if prev_code != code:
                    skip = True
                    break
            elif cat in _cat_first_fail:
                prev_code, prev_year = _cat_first_fail[cat]
                if prev_code != code and passed:
                    _cat_first_pass[cat] = (code, glevel)
                elif prev_code == code and passed:
                    _cat_first_pass[cat] = (code, glevel)
            else:
                if passed:
                    _cat_first_pass[cat] = (code, glevel)
                else:
                    _cat_first_fail[cat] = (code, glevel)

        if not skip:
            new_tx.append(e)

    tx_dicts = new_tx

    # --- Mutually exclusive credit variants (same grade year) ---
    _mutex_year_seen: dict[tuple[str, int], str] = {}
    for _e in tx_dicts:
        _mc = str(_e.get("course_code", "")).strip().upper()
        _mgl = _glevel(_e)
        if _mc not in _MUTEX_CODES:
            continue
        _canonical = _VARIANT_PARENT.get(_mc, _mc)
        _mkey = (_canonical, _mgl)
        if _mkey in _mutex_year_seen and _mutex_year_seen[_mkey] != _mc:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Courses '{_mc}' and '{_mutex_year_seen[_mkey]}' are mutually exclusive "
                    f"credit variants of '{_canonical}' and cannot both appear in grade {_mgl}. "
                    f"Submit only one."
                ),
            )
        _mutex_year_seen[_mkey] = _mc

    # --- PE/Health year-total cap (QA-023 + QA-033) ---
    _PE_YEAR_RE = re.compile(r"^PE(9|1[0-2])$")
    def _is_pe_health_any(code: str) -> bool:
        return bool(_PE_YEAR_RE.match(code)) or _is_synthetic_pe_health(code)
    def _effective_credits(e: dict) -> float:
        cr = e.get("credits")
        if cr is not None:
            return float(cr)
        code = str(e.get("course_code","")).strip().upper()
        return float(_CATALOG_BY_CODE.get(code, {}).get("credits") or 0)
    for glevel_i in range(9, 13):
        pe_rows = [e for e in tx_dicts if _is_pe_health_any(e.get("course_code","").upper()) and _glevel(e) == glevel_i]
        if not pe_rows:
            continue
        total = sum(_effective_credits(e) for e in pe_rows)
        if total <= _MAX_SYNTHETIC_PE_CREDITS:
            continue
        _FAIL_GRADES_SET = {"E", "F"}
        year_code = f"PE{glevel_i}"
        year_rows = [e for e in pe_rows if e.get("course_code","").upper() == year_code]
        sub_rows  = [e for e in pe_rows if e not in year_rows]
        year_total = sum(
            _effective_credits(e) for e in year_rows
            if str(e.get("grade","")).strip().upper() not in _FAIL_GRADES_SET
        )
        remaining = max(0.0, _MAX_SYNTHETIC_PE_CREDITS - year_total)
        new_rows = []
        for e in tx_dicts:
            if e in sub_rows:
                take = min(float(e.get("credits") or 0), remaining)
                remaining -= take
                if take > 0:
                    new_rows.append({**e, "credits": take})
            else:
                new_rows.append(e)
        tx_dicts = new_rows

    # --- Selection lock validation (QA-029) ---
    _selection_warnings: list[str] = []
    if profile.selections:
        _catalog_codes_set = {c["course_code"] for c in _rules.get("courses", [])}
        _known_slots = {"english","math","science","social_studies","world_language",
                        "elective_1","elective_2","pe_health"}
        for year_key, slot_map in (profile.selections or {}).items():
            try:
                year_grade = int(year_key.replace("grade_", ""))
            except (TypeError, ValueError):
                continue
            if not isinstance(slot_map, dict):
                raise HTTPException(
                    status_code=422,
                    detail=f"Selections for '{year_key}' must be a dict of slot→course_code, "
                           f"not {type(slot_map).__name__}."
                )
            for slot, locked_code in slot_map.items():
                lc = str(locked_code or "").strip().upper()
                if not lc:
                    continue
                if lc not in _catalog_codes_set:
                    _selection_warnings.append(
                        f"Selection '{locked_code}' for {year_key}/{slot} is not a recognized course code."
                    )
                else:
                    cat_entry = _CATALOG_BY_CODE.get(lc, {})
                    allowed_grades = cat_entry.get("grade_levels", [])
                    if allowed_grades and year_grade not in allowed_grades:
                        _selection_warnings.append(
                            f"Selection '{locked_code}' is not available in grade {year_grade} "
                            f"(allowed: {allowed_grades})."
                        )
                    elif slot not in _known_slots:
                        _selection_warnings.append(
                            f"Slot '{slot}' in {year_key} is not a recognized schedule slot."
                        )
                    else:
                        from recommender import _slot_for_course
                        expected_slot = _slot_for_course(cat_entry)
                        if expected_slot != slot:
                            # Elective-to-elective moves are explicitly supported:
                            # any elective course may be locked into either slot.
                            both_elective = (
                                expected_slot.startswith("elective") and slot.startswith("elective")
                            )
                            if not both_elective:
                                _selection_warnings.append(
                                    f"Selection '{locked_code}' belongs to the '{expected_slot}' slot, "
                                    f"not '{slot}' — it will be ignored or may produce unexpected results."
                                )
                        else:
                            from evaluator import evaluate
                            # Compute the school year for this selection grade so rotation-
                            # blocked biannual courses are flagged, not silently allowed.
                            sel_school_year = (
                                profile.school_year_start + (year_grade - profile.student_grade)
                                if profile.school_year_start is not None else None
                            )
                            eval_result = evaluate(
                                _rules, tx_dicts, lc, year_grade,
                                school_year_start=sel_school_year,
                            )
                            if not eval_result.get("eligible", True):
                                reasons = "; ".join(eval_result.get("reasons", []))
                                _selection_warnings.append(
                                    f"Selection '{locked_code}' for {year_key}/{slot} is not currently "
                                    f"eligible with this transcript: {reasons}"
                                )

    eligible_tx = [e for e in tx_dicts if not e.get("_future_year")]
    return eligible_tx, _selection_warnings


@app.post("/recommend", tags=["planning"])
def recommend(profile: StudentProfile) -> dict:
    """
    Build a personalized course plan for the given student profile.

    Returns the top 3 **eligible** courses per schedule slot
    (english, math, science, social_studies, world_language, elective_1, elective_2, pe_health)
    for the entering grade. If the student is in grades 9–11, a projected Year 2 slate
    is also included based on simulated completion of Year 1 core courses at a B+ grade.

    Courses are ranked by a weighted score: base level score + career track bonus × college tier multiplier.
    """
    eligible_tx, _selection_warnings = _prepare_eligible_tx(profile)

    plan = build_multi_year_plan(
        _rules,
        eligible_tx,
        profile.student_grade,
        profile.career_tracks,
        profile.target_tier,
        preferred_language=profile.preferred_language,
        selections=profile.selections,
        school_year_start=profile.school_year_start,
    )
    filtered = {
        year: {
            slot: [c for c in courses if c["eligible"]][:3]
            for slot, courses in slots.items()
        }
        for year, slots in plan.items()
    }

    # Enrich transcript with catalog metadata (credits, department, level) so the
    # GPA/credit analysis can classify PE, levels and credits correctly.
    enriched_tx = [_enrich_for_analysis(e) for e in eligible_tx]
    credits = hs_credits(enriched_tx)
    status_groups = classify_courses(enriched_tx)
    has_in_progress = bool(status_groups["in_progress"])

    return {
        "plan": filtered,
        "graduation_check": check_graduation(_rules, filtered, enriched_tx),
        "math_support_recommended": needs_math_support(eligible_tx),
        "selection_warnings": _selection_warnings,
        "transcript_analysis": {
            "latest_completed_grade": latest_completed_grade(enriched_tx),
            "current_grade_level": current_grade_level(enriched_tx),
            "planning_start_grade": planning_start_grade(enriched_tx),
            "hs_credits_attempted": credits["attempted"],
            "hs_credits_earned": credits["earned"],
            "hs_credits_in_progress": credits["in_progress"],
            "remaining_credits_min": remaining_credits(enriched_tx),
            # Official-style estimate (completed courses only)
            "rhs_gpa": rhs_gpa(enriched_tx),
            # Provisional projection folding in interim in-progress grades
            "rhs_gpa_provisional": rhs_gpa(enriched_tx, include_in_progress=True) if has_in_progress else None,
            "has_in_progress_courses": has_in_progress,
            "in_progress_courses": status_groups["in_progress"],
        },
    }


@app.post("/recommend/full", tags=["planning"])
def recommend_full(profile: StudentProfile) -> dict:
    """
    Like `/recommend` but returns **all** courses per slot — both eligible and blocked —
    sorted by score descending. Blocked courses include their `blocking_reasons` so a UI
    can show the student what they need to unlock each course.

    Uses the same validated profile path as /recommend (QA-028): honors locks,
    language preference, and transcript validation consistently.
    """
    # Run the full normalization pipeline (credit cap, dedup, PE cap, mutex, etc.)
    # so the plan is built from the same validated dataset as /recommend.
    eligible_tx, _ = _prepare_eligible_tx(profile)
    return build_multi_year_plan(
        _rules,
        eligible_tx,
        profile.student_grade,
        profile.career_tracks,
        profile.target_tier,
        preferred_language=profile.preferred_language,
        selections=profile.selections,
        school_year_start=profile.school_year_start,
    )


# ---------------------------------------------------------------------------
# Transcript PDF parsing
# ---------------------------------------------------------------------------

def _match_code(name: str, rules: dict) -> str:
    """Fuzzy-match a course name to the closest RHS course code."""
    catalog = {c.get("name", "").lower(): c["course_code"] for c in rules.get("courses", [])}
    hits = get_close_matches(name.lower(), catalog.keys(), n=1, cutoff=0.55)
    return catalog[hits[0]] if hits else ""


_PARSE_PROMPT = (
    "The attached document is a student transcript. Scan ALL pages. "
    "Extract ONLY the courses that are explicitly printed in this document — "
    "do NOT add any course that you do not see on the page.\n\n"
    "Grade coverage: include every high-school record (grades 9–12). For a "
    "middle-school transcript (e.g. William Annin / WAMS), include ONLY the "
    "Grade 8 records — IGNORE all Grade 6 and Grade 7 records entirely.\n\n"
    "Return a JSON array. Each element must have exactly these fields:\n"
    '  "course_code": the course code exactly as printed, PRESERVING LEADING '
    'ZEROS (e.g. "120H", "581", "081", "084B"). If no code column exists or the '
    'cell is blank, use an empty string "",\n'
    '  "name": the course name exactly as printed,\n'
    '  "grade": the FINAL grade exactly as printed — preserve the original value '
    '(letter grade such as "A", "B+", "C-", or a number such as "92"). '
    'If no final grade is posted yet (course still in progress) or the cell is '
    'blank or illegible, use an empty string "". Do NOT copy a marking-period '
    'grade into this field,\n'
    '  "mp_grades": an array of the marking-period / quarter grades exactly as '
    'printed, in order (e.g. ["B-","","",""] when only MP1 is posted). Use an '
    'empty string for each period with no grade. Use [] if the transcript shows '
    'no marking-period columns,\n'
    '  "credits": the numeric credit value exactly as printed (e.g. 5.0, 2.5). '
    'Use null if credits are not shown,\n'
    '  "grade_level": the grade year shown in the transcript section header '
    '(e.g. "9th Grade" → 9, "Grade 8" → 8). Use the printed heading only — never '
    'guess from the course name,\n'
    '  "exam_taken": true only if an AP exam score is explicitly shown for this course.\n\n'
    "Return ONLY a valid JSON array with no markdown and no explanation."
)


class _PDFFile(BaseModel):
    name: str
    data: str  # base64-encoded PDF bytes


class ParseTranscriptRequest(BaseModel):
    files: list[_PDFFile] = Field(..., min_length=1)


@app.post("/parse-transcript", tags=["transcript"])
def parse_transcript(body: ParseTranscriptRequest) -> dict:
    """
    Parse one or more base64-encoded PDF transcripts with Claude and return
    a deduplicated list of TranscriptEntry-compatible dicts.

    Requires ANTHROPIC_API_KEY in the environment.
    """
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail="ANTHROPIC_API_KEY is not set. Add it to your .env file.",
        )

    # --- Upload validation (QA-026): reject before any provider call ---
    # Validate base64 encoding and file size; reject empty or unencodable data.
    import base64 as _b64
    _MAX_PDF_BYTES = 20 * 1024 * 1024   # 20 MB hard limit per file
    _PDF_SIG = b"%PDF-"
    _validated: list[tuple[_PDFFile, bytes]] = []
    for f in body.files:
        raw_data = (f.data or "").strip()
        if not raw_data:
            raise HTTPException(status_code=422, detail=f"File '{f.name}' has no data.")
        try:
            decoded = _b64.b64decode(raw_data, validate=True)
        except Exception:
            raise HTTPException(status_code=422, detail=f"File '{f.name}' is not valid base64.")
        if len(decoded) == 0:
            raise HTTPException(status_code=422, detail=f"File '{f.name}' decoded to empty content.")
        if len(decoded) > _MAX_PDF_BYTES:
            raise HTTPException(status_code=413, detail=f"File '{f.name}' exceeds the 20 MB limit.")
        # Lightweight structural validation: check PDF header signature and require
        # the %%EOF end-of-file marker. This rejects truncated/corrupt files before
        # they reach the provider, without parsing the full PDF structure.
        if len(decoded) < 8:
            raise HTTPException(status_code=415, detail=f"File '{f.name}' is too small to be a valid PDF.")
        if decoded[:5] != _PDF_SIG:
            raise HTTPException(status_code=415, detail=f"File '{f.name}' does not appear to be a PDF (wrong file signature).")
        # Require %%EOF somewhere in the last 1 KB — absent in truncated/incomplete files.
        tail = decoded[-1024:] if len(decoded) >= 1024 else decoded
        if b"%%EOF" not in tail:
            raise HTTPException(status_code=415, detail=f"File '{f.name}' appears to be an incomplete PDF (missing %%EOF).")
        # Require at least one object end marker. A file with only the PDF header and
        # %%EOF but no object structure (e.g. `%PDF-1.7\nnot a PDF\n%%EOF`) is not a
        # valid PDF document and must be rejected before the provider is called.
        if b"endobj" not in decoded:
            raise HTTPException(
                status_code=415,
                detail=f"File '{f.name}' is not a valid PDF (no object structure found).",
            )
        # Deep structural validation using pypdf. Catches malformed files that contain
        # all the right byte patterns but lack a valid PDF document structure (e.g.
        # missing xref/startxref). strict=False preserves support for scanned PDFs
        # with minor spec deviations.
        try:
            import io as _io
            import pypdf as _pypdf
            _pypdf.PdfReader(_io.BytesIO(decoded), strict=False)
        except Exception as _pdf_exc:
            raise HTTPException(
                status_code=415,
                detail=f"File '{f.name}' is not a readable PDF document: {_pdf_exc}",
            )
        _validated.append((f, decoded))

    all_courses: list[dict] = []

    for f, _decoded_bytes in _validated:
        try:
            resp = httpx.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": "claude-sonnet-4-6",
                    "max_tokens": 4096,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "document",
                                    "source": {
                                        "type": "base64",
                                        "media_type": "application/pdf",
                                        "data": f.data,
                                    },
                                },
                                {"type": "text", "text": _PARSE_PROMPT},
                            ],
                        }
                    ],
                },
                timeout=60.0,
            )
        except httpx.RequestError as exc:
            raise HTTPException(status_code=502, detail=f"Network error calling Claude API: {exc}")
        except Exception as exc:
            # Catch test-stub RuntimeError and other unexpected errors; never propagate
            # as 500 — return 400 so callers can distinguish from server bugs (QA-033).
            raise HTTPException(status_code=400, detail=f"Failed to call transcript provider for '{f.name}': {exc}")

        if resp.status_code != 200:
            raise HTTPException(
                status_code=502,
                detail=f"Claude API returned {resp.status_code} for '{f.name}': {resp.text[:300]}",
            )

        raw = resp.json()["content"][0]["text"].strip()
        # Strip markdown code fences if Claude includes them
        if raw.startswith("```"):
            parts = raw.split("```")
            raw = parts[1].lstrip("json").strip() if len(parts) > 1 else raw

        try:
            courses: list[dict] = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Could not parse Claude response for '{f.name}': {exc}",
            )

        # Code resolution. Grade 9–12 keep existing high-school handling. Grade 8
        # (middle school) is normalised against the WAMS catalog for placement;
        # grades 6–7 are middle-school history we ignore.
        for c in courses:
            try:
                gl = int(c.get("grade_level") or 0)
            except (TypeError, ValueError):
                gl = 0
            printed_code = str(c.get("course_code", "") or "").strip()  # keep leading zeros

            if 0 < gl <= 7:
                c["_drop"] = True            # ignore Grade 6 / 7 records entirely
                continue

            if gl == 8:
                norm = wams_catalog.normalize_record(printed_code, c.get("name", ""))
                c["grade_level"] = 8
                c["wams_code"] = norm["wams_code"] or printed_code
                c["_wams_matched"] = norm["matched"]

                # Marking-period grades are kept separate from the final grade.
                # For a current (in-progress) Grade-8 course with no final grade,
                # the most recent valid marking-period grade becomes a PROVISIONAL
                # grade used for projected placement only — never a final grade.
                mp = [str(g or "").strip().upper() for g in (c.get("mp_grades") or [])]
                c["mp_grades"] = mp
                final_grade = str(c.get("grade", "") or "").strip().upper()
                if not final_grade and mp:
                    provisional = next(
                        (g for g in reversed(mp) if g in _VALID_GRADES), ""
                    )
                    if provisional:
                        c["grade"] = provisional
                        c["status"] = "in_progress"
                        c["provisional_grade"] = True
                if norm["matched"]:
                    # Display the WAMS *school* course code (leading zeros kept);
                    # placement is resolved from the planner code via the rules,
                    # not inferred from the printed code alone. Unmapped courses
                    # (e.g. Geometry 08, Italian) keep the WAMS code and are flagged.
                    c["course_code"] = norm["wams_code"]
                    c["planner_code"] = norm["planner_code"]
                    c["name"] = norm["canonical_name"] or c.get("name", "")
                    c["_wams_placement"] = bool(norm["planner_code"])
                else:
                    c["course_code"] = printed_code.upper()
                    c["planner_code"] = None
                continue

            # High school (9–12): trust the printed code, else fuzzy name-match.
            if printed_code:
                c["course_code"] = printed_code.upper()
            else:
                matched = _match_code(c.get("name", ""), _rules)
                c["course_code"] = matched.upper() if matched else ""

        all_courses.extend([c for c in courses if not c.get("_drop")])

    # ---------------------------------------------------------------------------
    # Validation pass — build warnings and determine transcript status
    # ---------------------------------------------------------------------------
    _VALID_LETTER_GRADES = frozenset(
        {"A+","A","A-","B+","B","B-","C+","C","C-","D+","D","D-","E","F","P"}
    )
    _CATALOG_CODES = {c["course_code"].upper() for c in _rules.get("courses", [])}
    # Build known MS codes from rules (ms_equivalent + ms_equivalent_alt fields) plus static set
    _KNOWN_MS_CODES = {
        "SCI8","ENG8","LA8","SS8","SPAN_8","FR_8","LATIN_8","ALGEBRA_I_8",
        "MS-PE","MS-ART","MS-MTH","MS-ALG-ACC","MS-ALG-REG","MS-SP8B","MS-SP8A",
    }
    for _c in _rules.get("courses", []):
        for _field in ("ms_equivalent","ms_equivalent_alt","ms_equivalent_alt2","ms_equivalent_alt3"):
            _ms = _c.get("constraints", {}).get(_field, "")
            if _ms:
                _KNOWN_MS_CODES.add(_ms.upper())
    _GPA_PTS = {
        "A+":4.0,"A":4.0,"A-":3.7,"B+":3.3,"B":3.0,"B-":2.7,
        "C+":2.3,"C":2.0,"C-":1.7,"D+":1.3,"D":1.0,"D-":0.7,"F":0.0,
    }

    def _is_recognized_pe_health(code: str, name: str) -> bool:
        """PE/Health marking-period courses use synthetic codes (PE9-1, HLTH10, …)
        that aren't in the catalog but are recognised by name/pattern — so they
        are not flagged as unresolved mappings (IMP-01)."""
        c, n = code.upper(), name.lower()
        if c.startswith("PE") or c.startswith("HLTH") or c == "MS-PE":
            return True
        return any(w in n for w in (
            "physical education", "health", "project adventure",
            "fitness", "driver education", "intro to sport", "introduction to sport",
        ))

    def _suggest_ms_code(name: str) -> str:
        n = name.lower()
        # Pre-Algebra is NOT Algebra I — do not suggest ALGEBRA_I_8
        if "pre-algebra" in n or "pre algebra" in n:
            return ""
        if "algebra i" in n or "algebra 1" in n:
            return "ALGEBRA_I_8"
        if "science" in n:              return "SCI8"
        if "english" in n or "language arts" in n: return "ENG8 or LA8"
        if "social studies" in n or "history" in n: return "SS8"
        if "spanish" in n:              return "SPAN_8"
        if "french" in n:               return "FR_8"
        if "latin" in n:                return "LATIN_8"
        return ""

    # Severity levels: "invalid" blocks plan generation; "review" allows provisional plan
    _INVALID_TYPES = frozenset({
        "negative_credits","invalid_credits","duplicate_conflict",
    })
    _REVIEW_TYPES = frozenset({
        "missing_grade","invalid_grade","no_code","unknown_code",
        "exact_duplicate","f_credits_earned","unmatched_course","incomplete_grade",
    })

    warnings: list[dict] = []
    seen_codes: dict[str, str] = {}
    clean: list[dict] = []

    # Determine the latest (highest) grade level present. Courses in that year
    # with a blank grade are treated as IN-PROGRESS (currently enrolled) rather
    # than missing-grade errors — the student is mid-year in that grade.
    def _gl(c):
        try:
            return int(c.get("grade_level") or 0)
        except (TypeError, ValueError):
            return 0
    _max_gl = max((_gl(c) for c in all_courses), default=0)

    for c in all_courses:
        name  = c.get("name", "") or ""
        code  = str(c.get("course_code","") or "").strip().upper()
        grade = str(c.get("grade","") or "").strip().upper()
        glevel = _gl(c)

        # --- Credit validation ---
        raw_credits = c.get("credits")
        credits_ok = True
        if raw_credits is not None:
            try:
                cr = float(raw_credits)
                if cr < 0:
                    warnings.append({
                        "type": "negative_credits",
                        "message": f"Negative credits ({cr}) for \"{name}\" ({code}).",
                        "suggestion": (
                            f"Credits cannot be negative. Check your transcript for the "
                            f"correct credit value for \"{name}\" and correct it before "
                            f"generating a plan."
                        ),
                    })
                    credits_ok = False
            except (TypeError, ValueError):
                warnings.append({
                    "type": "invalid_credits",
                    "message": f"Non-numeric credits \"{raw_credits}\" for \"{name}\" ({code}).",
                    "suggestion": (
                        f"Credits must be a number (e.g. 5.0). Check the credit value "
                        f"for \"{name}\" on your transcript."
                    ),
                })
                credits_ok = False

        if not credits_ok:
            continue  # exclude course with invalid credits from clean set

        # Collect all row-level issues independently so a single row with multiple
        # problems (e.g. missing code AND numeric grade) reports every one.
        row_blocked = False

        # --- Code validation (runs regardless of grade validity) ---
        is_g8 = glevel == 8
        if is_g8 and c.get("_wams_matched"):
            # Recognised WAMS Grade-8 course. Flag (but keep) ones with no Ridge
            # placement equivalent (e.g. Geometry 08, Italian) so the user knows
            # they are history only.
            if not c.get("_wams_placement"):
                warnings.append({
                    "type": "wams_no_placement",
                    "message": f"Grade 8 \"{name}\" ({c.get('wams_code') or code}) has no Ridge placement equivalent.",
                    "suggestion": "Kept as Grade-8 history; it does not unlock a specific Ridge course. Confirm with your counselor if placement should apply.",
                })
        elif is_g8:
            # Unidentified Grade-8 record — never silently discarded. Keep it and
            # ask the user to correct the mapping.
            warnings.append({
                "type": "unmatched_course",
                "message": f"Grade 8 \"{name or '(no name)'}\" ({code or 'no code'}) did not match the WAMS Grade-8 catalog.",
                "suggestion": "Pick the correct Grade-8 course from the suggestions in the table, or enter it as a custom course. It will not be used for placement until matched.",
            })
            # kept (not blocked) for manual correction
        elif not code:
            sc = _suggest_ms_code(name)
            warnings.append({
                "type": "no_code",
                "message": f"No course code found for \"{name}\".",
                "suggestion": (
                    (f"If this is 8th-grade {name.split()[-1] if name else 'course'}, "
                     f"try using code {sc}."
                     if sc else
                     f"Look up the RHS course code for \"{name}\" and add it manually.")
                ),
            })
            row_blocked = True
        elif code not in _CATALOG_CODES and code not in _KNOWN_MS_CODES and not _is_recognized_pe_health(code, name):
            sc = _suggest_ms_code(name)
            warnings.append({
                "type": "unknown_code",
                "message": f"Code \"{code}\" for \"{name}\" is not in the RHS catalog.",
                "suggestion": (
                    (f"Try changing the code to {sc} in the table below."
                     if sc else
                     f"Check the RHS course catalog for the correct code and update it.")
                ),
            })
            # Unknown code is a soft warning — still include the course for manual fix

        # --- Grade validation (runs regardless of code validity) ---
        if not grade and glevel == _max_gl and _max_gl >= 8:
            # Blank grade in the latest year (including a current Grade-8 student)
            # → currently in progress, not a missing-grade error.
            c["status"] = "in_progress"
            warnings.append({
                "type": "in_progress",
                "message": f"\"{name}\" ({code or 'no code'}) appears to be in progress (no final grade yet).",
                "suggestion": (
                    f"Marked as In progress. Its credits are not counted as earned, and "
                    f"next-year options that depend on it are shown provisionally. Set an "
                    f"expected grade in the table if you want it factored into eligibility."
                ),
            })
            # not blocked — keep the course as in-progress
        elif not grade:
            warnings.append({
                "type": "missing_grade",
                "message": f"No grade found for \"{name}\" ({code or 'no code'}).",
                "suggestion": (
                    f"Find the final grade for \"{name}\" on your transcript and "
                    f"add this course manually in the table below."
                ),
            })
            row_blocked = True
        elif grade not in _VALID_LETTER_GRADES:
            warnings.append({
                "type": "invalid_grade",
                "message": f"Unrecognised grade \"{grade}\" for \"{name}\" ({code or 'no code'}).",
                "suggestion": (
                    f"\"{grade}\" is not a standard letter grade. "
                    + (f"If this is a percentage, convert it to a letter grade "
                       f"(e.g. 90–100 = A, 80–89 = B) and enter it manually."
                       if grade.replace(".","").isdigit() else
                       f"Check your transcript and enter a valid letter grade "
                       f"(A, B+, C-, etc.) manually.")
                ),
            })
            row_blocked = True

        # --- Provisional (marking-period) grade note for in-progress Grade 8 ---
        if c.get("provisional_grade"):
            mp1 = next((g for g in (c.get("mp_grades") or []) if g), "")
            warnings.append({
                "type": "provisional_placement",
                "message": f"\"{name}\" ({code}) has no final grade; using marking-period grade {mp1 or grade} for projected placement only.",
                "suggestion": (
                    "Grade 9 options that depend on this course are shown as projected "
                    "and conditional. They are confirmed only when a final grade is posted."
                ),
            })
        # --- Incomplete ('I') marking-period grade: flag, never treat as failing ---
        if glevel == 8 and not grade and any(
            str(g).strip().upper() == "I" for g in (c.get("mp_grades") or [])
        ):
            warnings.append({
                "type": "incomplete_grade",
                "message": f"\"{name}\" ({code or 'no code'}) shows an Incomplete (I) with no posted grade.",
                "suggestion": (
                    "An Incomplete is not a failing grade. It is kept as in-progress and "
                    "excluded from placement until a grade is posted; confirm with your counselor."
                ),
            })

        if row_blocked:
            continue

        # Failed course earning credits (grade is a valid letter grade here)
        if grade == "F":
            cr_val = None
            try:
                cr_val = float(c.get("credits") or 0)
            except (TypeError, ValueError):
                pass
            if cr_val and cr_val > 0:
                warnings.append({
                    "type": "f_credits_earned",
                    "message": f"Failed course \"{name}\" ({code}) shows {cr_val} credits earned.",
                    "suggestion": (
                        f"A failing grade (F) should not earn credit. "
                        f"Verify with your counselor whether this course was passed "
                        f"or failed and correct the record."
                    ),
                })

        # --- Duplicate detection (skip blank codes — unmatched rows aren't dups) ---
        if code and code in seen_codes:
            if seen_codes[code] == grade:
                warnings.append({
                    "type": "exact_duplicate",
                    "message": f"Duplicate row for \"{name}\" ({code}) — same grade {grade}. Second row ignored.",
                    "suggestion": f"Check your transcript; this course appears twice with the same grade. Only one entry will be used.",
                })
            else:
                warnings.append({
                    "type": "duplicate_conflict",
                    "message": (
                        f"Two entries for \"{code}\" ({name}) with conflicting grades "
                        f"{seen_codes[code]} and {grade}."
                    ),
                    "suggestion": (
                        f"The transcript shows two different grades for \"{name}\". "
                        f"This must be resolved before generating a plan — check with "
                        f"your counselor to confirm the correct final grade."
                    ),
                })
            continue

        if code:
            seen_codes[code] = grade
        clean.append({**c, "course_code": code, "grade": grade})

    # --- Transcript status ---
    warning_types = {w["type"] for w in warnings}
    if warning_types & _INVALID_TYPES:
        transcript_status = "invalid"
    elif warning_types & _REVIEW_TYPES:
        transcript_status = "review_required"
    else:
        transcript_status = "valid"

    # --- Credit-weighted GPA (computed from accepted COMPLETED courses) ---
    # In-progress courses have no final grade and are excluded from the GPA.
    graded = [c for c in clean if c.get("status") != "in_progress" and c.get("grade")]
    gpa_result: Optional[float] = None
    gpa_method = "none"
    if graded:
        weighted_sum = sum(
            _GPA_PTS.get(c["grade"], 0) * float(c.get("credits") or 0)
            for c in graded if c.get("credits") is not None
        )
        total_credits = sum(float(c.get("credits") or 0) for c in graded if c.get("credits") is not None)
        if total_credits > 0:
            gpa_result = round(weighted_sum / total_credits, 2)
            gpa_method = "credit_weighted"
        else:
            pts = [_GPA_PTS.get(c["grade"], 0) for c in graded]
            gpa_result = round(sum(pts) / len(pts), 2)
            gpa_method = "simple_average"

    return {
        "courses": clean,
        "warnings": warnings,
        "transcript_status": transcript_status,
        "computed_gpa": gpa_result,
        "gpa_method": gpa_method,
    }


# ---------------------------------------------------------------------------
# Analytics — privacy-first, opt-in gated, no student academic data
# DEF-04: session auto-creation for returning opted-in browsers
# DEF-05: deletion returns explicit confirmation; token kept on failure
# DEF-06: strict allowlist on all metadata including attribution
# DEF-09: deletion token assigned to existing browsers without one
# DEF-14: session ownership validated on every event
# DEF-16: IP-aware rate limit keys to harden against client spoofing
# DEF-19: admin credentials stored only in sessionStorage; logout clears state
# DEF-20: QA_MODE read dynamically per request
# ---------------------------------------------------------------------------

import csv as _csv
import io as _io
import re as _re

_UUID_RE = _re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', _re.I)
_SESSION_ID_RE = _re.compile(r'^[a-zA-Z0-9_\-]{8,64}$')


def _safe_uuid(v: str) -> bool:
    return bool(_UUID_RE.match(str(v or "")))


def _safe_session_id(v: str) -> bool:
    return bool(_SESSION_ID_RE.match(str(v or "")))


class _ConsentBody(BaseModel):
    browser_id: str = Field(..., min_length=10, max_length=64)
    session_id: str = Field(..., min_length=8, max_length=64)
    source: str = Field(default="", max_length=64)
    campaign: str = Field(default="", max_length=64)


class _OptOutBody(BaseModel):
    browser_id: str = Field(..., min_length=10, max_length=64)


class _DeleteDataBody(BaseModel):
    browser_id: str = Field(..., min_length=10, max_length=64)
    deletion_token: str = Field(..., min_length=10, max_length=100)


class _TrackEventBody(BaseModel):
    browser_id: str = Field(..., min_length=10, max_length=64)
    session_id: str = Field(..., min_length=8, max_length=64)
    event_id: str = Field(..., min_length=8, max_length=64)    # client UUID for idempotency
    event_type: str = Field(..., min_length=1, max_length=64)
    props: dict = Field(default_factory=dict)
    # V2-07: optional attribution for new sessions (returning browsers, new tabs)
    session_source: str = Field(default="", max_length=64)
    session_campaign: str = Field(default="", max_length=64)


class _FeedbackBody(BaseModel):
    browser_id: str = Field(default="", max_length=64)
    # user_id kept for backward compatibility with older clients
    user_id: str = Field(default="", max_length=64)
    session_id: str = Field(default="", max_length=64)
    submission_id: str = Field(default="", max_length=64)      # client idempotency key
    rating: Optional[int] = Field(default=None, ge=1, le=5)
    usefulness: Optional[str] = Field(default=None, max_length=32)
    category: Optional[str] = Field(default=None, max_length=64)
    fb_type: str = Field(default="rating", max_length=16)
    comment: str = Field(default="", max_length=1000)

    @field_validator("usefulness")
    @classmethod
    def _check_usefulness(cls, v):
        if v and v not in _adb.ALLOWED_USEFULNESS:
            raise ValueError("Invalid usefulness value")
        return v

    @field_validator("category")
    @classmethod
    def _check_category(cls, v):
        if v and v not in _adb.ALLOWED_FEEDBACK_CATEGORIES:
            raise ValueError("Invalid category")
        return v

    @field_validator("fb_type")
    @classmethod
    def _check_fb_type(cls, v):
        if v and v not in _adb.ALLOWED_FEEDBACK_TYPES:
            raise ValueError("Invalid fb_type")
        return v


# Kept for backward compatibility — old clients that POST {user_id, rating, comment}
class _LegacyFeedbackBody(BaseModel):
    user_id: str = Field(default="", max_length=64)
    rating: int = Field(..., ge=1, le=5)
    comment: str = Field(default="", max_length=1000)


@app.post("/track/consent", tags=["analytics"])
def track_consent(body: _ConsentBody, request: Request) -> dict:
    """
    Record analytics opt-in. Issues a one-time deletion token.
    Creates or updates the browser record; creates the initial session.
    No IP addresses stored.
    """
    if not _adb._DB_AVAILABLE or _adb.engine is None:
        return {"ok": True, "analytics_available": False}

    if not _safe_uuid(body.browser_id) and not _safe_session_id(body.browser_id):
        raise HTTPException(status_code=422, detail="Invalid browser_id format.")
    if not _safe_session_id(body.session_id):
        raise HTTPException(status_code=422, detail="Invalid session_id format.")

    # Rate limit: 20 consent calls per minute per browser_id
    if not _adb.check_rate_limit(f"consent:{body.browser_id}", 20):
        raise HTTPException(status_code=429, detail="Too many requests.")

    deletion_token, token_hash = _adb.generate_deletion_token()
    source, campaign = _adb.normalize_attribution(body.source, body.campaign)
    now = _adb._utcnow()
    is_test = _is_qa_mode()

    try:
        with Session(_adb.engine) as s:
            from sqlalchemy import text as _t
            existing = s.execute(
                _t("SELECT id, deletion_token_hash FROM users WHERE id=:id"),
                {"id": body.browser_id},
            ).fetchone()
            if existing:
                if existing[1]:
                    # Existing token: keep it, don't re-issue (client already has it)
                    s.execute(
                        _t("UPDATE users SET opted_in=:t, last_seen=:now, is_test=:is_test, "
                           "consented_at=CASE WHEN consented_at IS NULL THEN :now ELSE consented_at END "
                           "WHERE id=:id"),
                        {"t": True, "now": now, "id": body.browser_id, "is_test": is_test},
                    )
                    deletion_token = None
                else:
                    # DEF-09: existing browser without a deletion token — assign one now
                    s.execute(
                        _t("UPDATE users SET opted_in=:t, last_seen=:now, deletion_token_hash=:hash, "
                           "is_test=:is_test, consented_at=CASE WHEN consented_at IS NULL THEN :now ELSE consented_at END "
                           "WHERE id=:id"),
                        {"t": True, "now": now, "hash": token_hash, "id": body.browser_id, "is_test": is_test},
                    )
                    # deletion_token is returned to client so they can delete later
            else:
                # V2-01: use typed boolean True (not integer 1) for opted_in
                s.execute(
                    _t("INSERT INTO users (id, first_seen, last_seen, deletion_token_hash, opted_in, is_test, consented_at) "
                       "VALUES (:id, :now, :now, :hash, :opted, :is_test, :now)"),
                    {"id": body.browser_id, "now": now, "hash": token_hash,
                     "opted": True, "is_test": is_test},
                )

            # Create session if not already present
            sess_exists = s.execute(
                _t("SELECT session_id FROM sessions WHERE session_id=:sid"),
                {"sid": body.session_id},
            ).fetchone()
            if not sess_exists:
                s.execute(
                    _t("INSERT INTO sessions (session_id, browser_id, server_start, last_activity, source, campaign, is_test) "
                       "VALUES (:sid, :bid, :now, :now, :src, :camp, :is_test)"),
                    {"sid": body.session_id, "bid": body.browser_id,
                     "now": now, "src": source, "camp": campaign, "is_test": is_test},
                )
            s.commit()
    except Exception as _exc:
        import logging
        logging.getLogger(__name__).warning("track_consent DB error (%s)", type(_exc).__name__)
        return {"ok": True, "analytics_available": False}

    return {
        "ok": True,
        "analytics_available": True,
        "deletion_token": deletion_token,  # None if browser already registered
    }


@app.post("/track/session", tags=["analytics"])
def track_session(body: _ConsentBody) -> dict:
    """
    V2-02 / V2-07: Register a new session for an already opted-in browser.
    Used when: (a) a returning browser creates a session after 30-min timeout;
               (b) a new tab starts a session; (c) consent registration is retried.
    Does NOT re-issue a deletion token (opt-in has already occurred).
    Returns {ok, registered, analytics_available}.
    """
    if not _adb._DB_AVAILABLE or _adb.engine is None:
        return {"ok": True, "registered": False, "analytics_available": False}

    if not _safe_session_id(body.browser_id):
        raise HTTPException(status_code=422, detail="Invalid browser_id format.")
    if not _safe_session_id(body.session_id):
        raise HTTPException(status_code=422, detail="Invalid session_id format.")

    if not _adb.check_rate_limit(f"session:{body.browser_id}", 60):
        raise HTTPException(status_code=429, detail="Too many requests.")

    source, campaign = _adb.normalize_attribution(body.source, body.campaign)
    now = _adb._utcnow()
    is_test = _is_qa_mode()

    try:
        with Session(_adb.engine) as s:
            from sqlalchemy import text as _t
            user_row = s.execute(
                _t("SELECT opted_in FROM users WHERE id=:id"), {"id": body.browser_id}
            ).fetchone()
            if not user_row or not user_row[0]:
                return {"ok": True, "registered": False, "reason": "not_opted_in"}

            # Upsert session (create if new, update last_activity if exists)
            sess_row = s.execute(
                _t("SELECT session_id FROM sessions WHERE session_id=:sid"),
                {"sid": body.session_id},
            ).fetchone()
            if not sess_row:
                s.execute(
                    _t("INSERT INTO sessions (session_id, browser_id, server_start, last_activity, "
                       "source, campaign, is_test) VALUES (:sid, :bid, :now, :now, :src, :camp, :it)"),
                    {"sid": body.session_id, "bid": body.browser_id,
                     "now": now, "src": source, "camp": campaign, "it": is_test},
                )
            # Update user's last_seen
            s.execute(
                _t("UPDATE users SET last_seen=:now WHERE id=:id"),
                {"now": now, "id": body.browser_id},
            )
            s.commit()
    except Exception as _exc:
        import logging
        logging.getLogger(__name__).warning("track_session error (%s)", type(_exc).__name__)
        return {"ok": True, "registered": False, "analytics_available": False}

    return {"ok": True, "registered": True, "analytics_available": True}


@app.post("/track/optout", tags=["analytics"])
def track_optout(body: _OptOutBody) -> dict:
    """Stop tracking: mark browser opted_out. Queued events should be discarded client-side.
    Returns ok=False when DB update fails so the client can retry safely.
    DEF-05: deletion token is never cleared here — user may still want to delete data.
    """
    if not _adb._DB_AVAILABLE or _adb.engine is None:
        # DB unavailable — no active tracking to stop, treat as success for client UX
        return {"ok": True, "note": "opted_out"}
    if not _safe_uuid(body.browser_id) and not _safe_session_id(body.browser_id):
        raise HTTPException(status_code=422, detail="Invalid browser_id format.")
    try:
        with Session(_adb.engine) as s:
            from sqlalchemy import text as _t
            # DEF-02: parameterized boolean False (portable SQLite/PostgreSQL)
            s.execute(
                _t("UPDATE users SET opted_in=:f WHERE id=:id"),
                {"f": False, "id": body.browser_id},
            )
            s.commit()
    except Exception as _exc:
        import logging
        logging.getLogger(__name__).warning("track_optout DB error (%s)", type(_exc).__name__)
        # Return ok=False so client retries the server-side opt-out
        return {"ok": False, "error": "db_error", "note": "retry_recommended"}
    # DEF-05: opt-out does NOT clear deletion token — user may still want to delete data
    return {"ok": True, "note": "opted_out"}


@app.delete("/track/data", tags=["analytics"])
def delete_analytics_data(body: _DeleteDataBody) -> dict:
    """
    Delete pseudonymous analytics records for this browser, authenticated by
    the deletion token issued at opt-in. No arbitrary browser ID deletion.
    """
    if not _adb._DB_AVAILABLE or _adb.engine is None:
        return {"ok": True, "deleted": False, "reason": "analytics_unavailable"}

    if not _safe_uuid(body.browser_id) and not _safe_session_id(body.browser_id):
        raise HTTPException(status_code=422, detail="Invalid browser_id.")

    # Rate limit deletion attempts
    if not _adb.check_rate_limit(f"delete:{body.browser_id}", 5):
        raise HTTPException(status_code=429, detail="Too many requests.")

    _deleted = False
    try:
        with Session(_adb.engine) as s:
            from sqlalchemy import text as _t
            row = s.execute(
                _t("SELECT deletion_token_hash FROM users WHERE id=:id"),
                {"id": body.browser_id},
            ).fetchone()
            if not row or not row[0]:
                raise HTTPException(status_code=404, detail="Browser ID not found.")
            if not _adb.verify_deletion_token(body.deletion_token, row[0]):
                raise HTTPException(status_code=403, detail="Invalid deletion credential.")

            # Delete events and sessions
            session_rows = s.execute(
                _t("SELECT session_id FROM sessions WHERE browser_id=:bid"),
                {"bid": body.browser_id},
            ).fetchall()
            for sess_row in session_rows:
                s.execute(_t("DELETE FROM events WHERE session_id=:sid"), {"sid": sess_row[0]})
            s.execute(_t("DELETE FROM sessions WHERE browser_id=:bid"), {"bid": body.browser_id})
            # V2-13: Anonymize feedback transactionally.
            # Remove identifying links AND redact comment text (potential PII).
            # Retain rating and category for aggregate statistics.
            s.execute(
                _t("UPDATE feedback SET session_id=NULL, user_id='', comment='' WHERE user_id=:uid"),
                {"uid": body.browser_id},
            )
            # Remove user record
            s.execute(_t("DELETE FROM users WHERE id=:id"), {"id": body.browser_id})
            s.commit()
            _deleted = True
    except HTTPException:
        raise
    except Exception as _exc:
        import logging
        logging.getLogger(__name__).warning("delete_analytics_data error (%s)", type(_exc).__name__)
        # DEF-05: on failure, return explicit error so client retains deletion token
        raise HTTPException(status_code=500, detail="Deletion failed. Your deletion credential is still valid — please retry.")

    # DEF-05: only report deleted=True when backend explicitly confirmed it
    return {"ok": True, "deleted": _deleted}


@app.post("/track/event", tags=["analytics"])
def track_event(body: _TrackEventBody, request: Request) -> dict:
    """
    Ingest a single allowlisted analytics event. No-op for opted-out browsers.
    Idempotent: duplicate event_id silently ignored.
    No transcript, grades, GPA, course choices, or personal data accepted.
    """
    if not _adb._DB_AVAILABLE or _adb.engine is None:
        return {"ok": True}

    if body.event_type not in _adb.ALLOWED_EVENT_PROPS:
        raise HTTPException(status_code=422, detail=f"Unknown event type: {body.event_type!r}")
    if not _safe_session_id(body.session_id):
        raise HTTPException(status_code=422, detail="Invalid session_id.")
    if not _safe_session_id(body.event_id):
        raise HTTPException(status_code=422, detail="Invalid event_id.")

    # DEF-16: rate limit key uses browser_id (server cannot verify IP without logging it)
    if not _adb.check_rate_limit(f"event:{body.browser_id}", 120):
        return {"ok": True, "rate_limited": True}

    try:
        with Session(_adb.engine) as s:
            from sqlalchemy import text as _t
            # DEF-14: verify browser opted_in
            user_row = s.execute(
                _t("SELECT opted_in FROM users WHERE id=:id"),
                {"id": body.browser_id},
            ).fetchone()
            if not user_row or not user_row[0]:
                return {"ok": True, "not_opted_in": True}

            # DEF-04: auto-create session if opted-in browser has a new session
            # (e.g. returning after 30-min timeout, new tab, page reload)
            sess_row = s.execute(
                _t("SELECT browser_id FROM sessions WHERE session_id=:sid"),
                {"sid": body.session_id},
            ).fetchone()
            is_test = _is_qa_mode()
            now = _adb._utcnow()
            if not sess_row:
                # V2-07: auto-create session with allowlisted attribution from body
                _sess_src, _sess_camp = _adb.normalize_attribution(
                    body.session_source, body.session_campaign
                )
                try:
                    s.execute(
                        _t("INSERT INTO sessions (session_id, browser_id, server_start, last_activity, "
                           "source, campaign, is_test) "
                           "VALUES (:sid, :bid, :now, :now, :src, :camp, :is_test)"),
                        {"sid": body.session_id, "bid": body.browser_id,
                         "now": now, "src": _sess_src, "camp": _sess_camp, "is_test": is_test},
                    )
                except Exception:
                    pass  # race condition: another request created it first
            else:
                # DEF-14: session ownership check — session must belong to this browser
                if sess_row[0] != body.browser_id:
                    return {"ok": True, "session_mismatch": True}

            # Sanitize props (allowlist only, DEF-06)
            clean_props = _adb.validate_event_props(body.event_type, body.props)

            # Extract allowlisted IDs from clean props
            allowed_keys = _adb.ALLOWED_EVENT_PROPS.get(body.event_type, frozenset())
            gen_id = clean_props.get("generation_id") if "generation_id" in allowed_keys else None
            att_id = clean_props.get("attempt_id")    if "attempt_id"    in allowed_keys else None

            # Update session attribution when session_started is received
            if body.event_type == "session_started" and clean_props:
                src  = clean_props.get("source", "")
                camp = clean_props.get("campaign", "")
                if src or camp:
                    norm_src, norm_camp = _adb.normalize_attribution(src, camp)
                    s.execute(
                        _t("UPDATE sessions SET source=:src, campaign=:camp WHERE session_id=:sid"),
                        {"src": norm_src, "camp": norm_camp, "sid": body.session_id},
                    )

            # For plan_generated: deduplicate on generation_id — one success per generation
            if body.event_type == "plan_generated" and gen_id:
                already = s.execute(
                    _t("SELECT event_id FROM events WHERE event_type='plan_generated' "
                       "AND generation_id=:gid AND is_test=:qt"),
                    {"gid": gen_id, "qt": is_test},
                ).fetchone()
                if already:
                    s.commit()
                    return {"ok": True, "deduplicated": True}

            meta = json.dumps(clean_props) if clean_props else None

            try:
                s.execute(
                    _t("INSERT INTO events (event_id, session_id, event_type, generation_id, "
                       "attempt_id, server_ts, metadata_json, is_test) "
                       "VALUES (:eid, :sid, :et, :gid, :aid, :ts, :meta, :is_test)"),
                    {"eid": body.event_id, "sid": body.session_id,
                     "et": body.event_type, "gid": gen_id, "aid": att_id,
                     "ts": now, "meta": meta, "is_test": is_test},
                )
                s.execute(
                    _t("UPDATE sessions SET last_activity=:now WHERE session_id=:sid"),
                    {"now": now, "sid": body.session_id},
                )
                s.commit()
            except Exception:
                # Duplicate event_id (idempotent) or concurrent insert — ignore
                s.rollback()
    except HTTPException:
        raise
    except Exception as _exc:
        import logging
        logging.getLogger(__name__).warning("track_event error (%s)", type(_exc).__name__)

    return {"ok": True}


@app.post("/feedback", tags=["analytics"])
def submit_feedback(request: Request, body: _FeedbackBody) -> dict:
    """
    Store voluntary feedback. Separate from analytics opt-in; no opt-in required.
    Issue reports do not require a star rating. Never stores transcript or academic data.
    """
    # DEF-16: rate limit per browser_id (or submission_id as fallback)
    # Use browser_id when present so the limit is not trivially bypassed with new submission_ids
    client_key = (body.browser_id or body.submission_id or "anon")[:64]
    if not _adb.check_rate_limit(f"feedback:{client_key}", 10):
        raise HTTPException(status_code=429, detail="Too many feedback submissions.")

    if not _adb._DB_AVAILABLE or _adb.engine is None:
        raise HTTPException(status_code=503, detail="Feedback storage unavailable. Please try again later.")

    # Validate: either rating OR category (issue) must be provided
    if body.rating is None and not body.category:
        raise HTTPException(status_code=422, detail="Provide either a rating (1–5) or an issue category.")

    # Normalize comment: plain text, strip, truncate at 1000 chars
    comment = body.comment.strip()[:1000] if body.comment else ""

    # Determine feedback type
    fb_type = body.fb_type if body.fb_type in _adb.ALLOWED_FEEDBACK_TYPES else "rating"
    if body.rating is None and body.category:
        fb_type = "issue"

    is_test = _is_qa_mode()
    submission_id = body.submission_id.strip()[:64] if body.submission_id else None
    new_id = str(_uuid.uuid4())

    try:
        with Session(_adb.engine) as s:
            from sqlalchemy import text as _t
            # Idempotency: reject duplicate submission_id
            if submission_id:
                dup = s.execute(
                    _t("SELECT id FROM feedback WHERE submission_id=:sid"),
                    {"sid": submission_id},
                ).fetchone()
                if dup:
                    return {"ok": True, "deduplicated": True, "id": dup[0]}

            sess_id = body.session_id.strip()[:64] if body.session_id else None
            # DEF-14: only link session if the session belongs to this browser
            if sess_id and body.browser_id:
                sess_owner = s.execute(
                    _t("SELECT browser_id FROM sessions WHERE session_id=:sid"),
                    {"sid": sess_id},
                ).fetchone()
                if not sess_owner or sess_owner[0] != body.browser_id:
                    sess_id = None   # don't link unowned or unverified session
            s.execute(
                _t("INSERT INTO feedback (id, user_id, rating, comment, created_at, "
                   "submission_id, usefulness, category, fb_type, status, session_id, is_test) "
                   "VALUES (:id, :uid, :rating, :comment, :now, "
                   ":sub_id, :use, :cat, :fbt, 'new', :sess, :is_test)"),
                {
                    "id": new_id,
                    "uid": (body.browser_id or body.user_id or "")[:64],
                    "rating": body.rating,
                    "comment": comment,
                    "now": _adb._utcnow(),
                    "sub_id": submission_id,
                    "use": body.usefulness,
                    "cat": body.category,
                    "fbt": fb_type,
                    "sess": sess_id,
                    "is_test": is_test,
                },
            )
            s.commit()
    except Exception as _exc:
        import logging
        _exc_name = type(_exc).__name__
        # DEF-21: IntegrityError on submission_id unique constraint = race-condition duplicate
        # Treat as deduplicated (idempotent), not as a server error
        if "IntegrityError" in _exc_name or "Unique" in str(_exc)[:100]:
            return {"ok": True, "deduplicated": True}
        logging.getLogger(__name__).warning("submit_feedback error (%s)", _exc_name)
        raise HTTPException(status_code=500, detail="Could not save feedback.")

    return {"ok": True, "id": new_id}


@app.post("/feedback/legacy", tags=["analytics"])
def submit_feedback_legacy(body: _LegacyFeedbackBody) -> dict:
    """Backward-compatible legacy feedback endpoint for older clients."""
    if not _adb._DB_AVAILABLE or _adb.engine is None:
        return {"ok": True}
    try:
        with Session(_adb.engine) as s:
            from sqlalchemy import text as _t
            is_test = _is_qa_mode()
            s.execute(
                _t("INSERT INTO feedback (id, user_id, rating, comment, created_at, fb_type, status, is_test) "
                   "VALUES (:id, :uid, :rating, :comment, :now, 'rating', 'new', :is_test)"),
                {"id": str(_uuid.uuid4()), "uid": body.user_id[:64],
                 "rating": body.rating, "comment": body.comment.strip()[:1000],
                 "now": _adb._utcnow(), "is_test": is_test},
            )
            s.commit()
    except Exception:
        pass
    return {"ok": True}


@app.get("/admin/retention", tags=["admin"])
def admin_retention_config(
    request: Request,
    x_api_key: Optional[str] = Header(default=None),
) -> dict:
    """DEF-15: Return retention configuration. Dry-run cleanup stats."""
    _require_admin(request, x_api_key)
    config = _adb.get_retention_config()
    if _adb._DB_AVAILABLE:
        config["dry_run_counts"] = _adb.run_retention_cleanup(dry_run=True)
    return JSONResponse(content=config, headers=_no_cache_headers())


@app.get("/stats", tags=["admin"])
def stats(
    request: Request,
    start: Optional[str] = None,
    end: Optional[str] = None,
    x_api_key: Optional[str] = Header(default=None),
) -> dict:
    """
    Aggregate analytics dashboard data. Requires X-API-Key header (never query param).
    Returns db_available=False and no fake data when analytics DB is unavailable.
    Date range: start/end as YYYY-MM-DD (America/New_York boundaries → UTC stored).
    """
    _require_admin(request, x_api_key)

    # V2-03: Live DB check to detect post-startup failures.
    db_status = _adb.get_analytics_status(live_check=True)
    if not db_status["db_available"]:
        return JSONResponse(
            content={
                "db_available": False,
                "db_error": db_status.get("db_error"),
                "is_qa_mode": db_status.get("is_qa_mode", False),
                "is_production": db_status.get("is_production", False),
                "message": (
                    "Analytics database is unavailable. No data shown to prevent misleading metrics. "
                    + ("Provision a managed PostgreSQL database and set DATABASE_URL in production. "
                       if db_status.get("is_production") and not db_status.get("db_url_type") == "postgresql"
                       else "")
                ),
            },
            headers=_no_cache_headers(),
        )

    # V2-09: America/New_York reporting boundaries
    start_dt, end_dt = _adb._parse_reporting_range(start, end)

    kpis = _adb.get_kpis(start_dt, end_dt)
    # FIX-02: None means runtime DB failure (distinct from legitimately empty data)
    if kpis is None:
        return JSONResponse(
            content={"db_available": False, "db_error": "runtime_query_failure",
                     "message": "Analytics database encountered a runtime error. No data shown."},
            headers=_no_cache_headers(),
        )

    from datetime import datetime as _dt
    today = _dt.utcnow()
    trend        = _adb.get_daily_trend(start_dt, end_dt)
    funnel       = _adb.get_funnel(start_dt, end_dt)
    attribution  = _adb.get_attribution(start_dt, end_dt)
    feature_usage = _adb.get_feature_usage(start_dt, end_dt)
    reliability  = _adb.get_reliability_stats(start_dt, end_dt)

    # FIX-02: Any None indicates a runtime query failure — refuse to return partial/misleading data
    if any(v is None for v in [trend, funnel, attribution, feature_usage, reliability]):
        return JSONResponse(
            content={"db_available": False, "db_error": "runtime_query_failure",
                     "message": "Analytics database encountered a runtime error. No data shown."},
            headers=_no_cache_headers(),
        )

    return JSONResponse(
        content={
            "db_available": True,
            "is_qa_mode": _is_qa_mode(),
            "period": {
                "start": start_dt.date().isoformat(),
                "end": (end_dt - __import__("datetime").timedelta(seconds=1)).date().isoformat(),
                "timezone": "America/New_York (boundaries) / UTC (storage)",
            },
            "refreshed_at": today.isoformat() + "Z",
            "kpis": kpis,
            "trend": trend,
            "funnel": funnel,
            "attribution": attribution,
            "feature_usage": feature_usage,
            "reliability": reliability,
            "campaign_registry": _adb.CAMPAIGN_REGISTRY,
            "disclaimer": "Metrics reflect consenting browsers only, not unique individual students.",
        },
        headers=_no_cache_headers(),
    )


@app.get("/admin/feedback", tags=["admin"])
def admin_feedback_list(
    request: Request,
    page: int = 1,
    page_size: int = 20,
    status: Optional[str] = None,
    fb_type: Optional[str] = None,
    min_rating: Optional[int] = None,
    max_rating: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    include_test: bool = False,
    x_api_key: Optional[str] = Header(default=None),
) -> dict:
    """Paginated feedback list with filters. Requires X-API-Key header.
    Set include_test=true to include QA/test submissions (for QA environments).
    """
    _require_admin(request, x_api_key)
    return JSONResponse(
        content=_adb.get_feedback_list(
            page=page, page_size=page_size,
            status=status, fb_type=fb_type,
            min_rating=min_rating, max_rating=max_rating,
            start_date=start_date, end_date=end_date,
            include_test=include_test or _is_qa_mode(),
        ),
        headers=_no_cache_headers(),
    )


@app.patch("/admin/feedback/{feedback_id}", tags=["admin"])
def admin_update_feedback_status(
    feedback_id: str,
    request: Request,
    x_api_key: Optional[str] = Header(default=None),
) -> dict:
    """Update feedback status (new/in_progress/resolved). Requires X-API-Key header."""
    _require_admin(request, x_api_key)
    try:
        body = request.scope.get("_body_cache") or {}
    except Exception:
        body = {}
    # Read body asynchronously isn't possible in sync route; use query param fallback
    new_status = request.query_params.get("status", "")
    if not new_status or new_status not in _adb.ALLOWED_FEEDBACK_STATUSES:
        raise HTTPException(status_code=422, detail=f"status must be one of: {', '.join(sorted(_adb.ALLOWED_FEEDBACK_STATUSES))}")
    updated = _adb.update_feedback_status(feedback_id, new_status)
    if not updated:
        raise HTTPException(status_code=404, detail="Feedback not found.")
    return JSONResponse(content={"ok": True}, headers=_no_cache_headers())


@app.delete("/admin/feedback/{feedback_id}/comment", tags=["admin"])
def admin_delete_feedback_comment(
    feedback_id: str,
    request: Request,
    x_api_key: Optional[str] = Header(default=None),
) -> dict:
    """Redact a feedback comment (keeps rating and metadata). Requires X-API-Key header."""
    _require_admin(request, x_api_key)
    deleted = _adb.delete_feedback_comment(feedback_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Feedback not found.")
    return JSONResponse(content={"ok": True}, headers=_no_cache_headers())


@app.get("/admin/export", tags=["admin"])
def admin_export_csv(
    request: Request,
    start: Optional[str] = None,
    end: Optional[str] = None,
    x_api_key: Optional[str] = Header(default=None),
):
    """
    Aggregate CSV export for selected period.
    No browser/session IDs, raw comments, or personal data included.
    CSV cells sanitized against formula injection.
    """
    _require_admin(request, x_api_key)

    from datetime import datetime as _dt, timedelta as _td
    today = _dt.utcnow()
    if start and end:
        try:
            start_dt = _adb._date_to_dt(start)
            end_dt = _adb._date_to_dt(end, end=True)
        except ValueError:
            raise HTTPException(status_code=422, detail="Dates must be YYYY-MM-DD.")
    else:
        end_dt = _dt(today.year, today.month, today.day) + _td(days=1)
        start_dt = end_dt - _td(days=30)

    data = _adb.export_csv_data(start_dt, end_dt)

    def _safe_cell(v) -> str:
        """Prevent CSV formula injection."""
        s = str(v) if v is not None else ""
        if s and s[0] in ('=', '+', '-', '@', '\t', '\r'):
            s = "'" + s
        return s

    buf = _io.StringIO()
    writer = _csv.writer(buf)

    # Metadata header
    writer.writerow(["# RHS Academic Planner — Analytics Export"])
    writer.writerow(["# Period", _safe_cell(start_dt.date()), "to", _safe_cell((end_dt - _td(seconds=1)).date())])
    writer.writerow(["# Timezone", "UTC (server storage)"])
    writer.writerow(["# Note", "Metrics reflect consenting browsers only. Not unique individual students."])
    writer.writerow([])

    # Daily usage
    writer.writerow(["DAILY USAGE"])
    writer.writerow(["Date", "Unique Browsers", "Completed Plans"])
    for row in data.get("daily_usage", []):
        writer.writerow([_safe_cell(row["date"]), _safe_cell(row["browsers"]), _safe_cell(row["plans"])])
    writer.writerow([])

    # Campaign performance
    writer.writerow(["CAMPAIGN PERFORMANCE"])
    writer.writerow(["Source", "Campaign", "Sessions", "Unique Browsers", "Plan Sessions", "Conversion Rate"])
    for row in data.get("campaign_performance", []):
        cr = f"{row['conversion_rate']:.1%}" if row.get("conversion_rate") is not None else "N/A"
        writer.writerow([
            _safe_cell(row["source"]), _safe_cell(row["campaign"]),
            _safe_cell(row["sessions"]), _safe_cell(row["browsers"]),
            _safe_cell(row["plan_sessions"]), _safe_cell(cr),
        ])
    writer.writerow([])

    # KPIs
    kpis = data.get("kpis", {})
    writer.writerow(["KEY METRICS"])
    for key, val in kpis.items():
        if isinstance(val, dict):
            continue   # skip nested dicts
        writer.writerow([_safe_cell(key), _safe_cell(val)])

    csv_content = buf.getvalue()
    return Response(
        content=csv_content,
        media_type="text/csv",
        headers={
            **_no_cache_headers(),
            "Content-Disposition": f'attachment; filename="rhs-analytics-{start_dt.date()}-to-{(end_dt-_td(seconds=1)).date()}.csv"',
        },
    )


@app.get("/admin/monthly-report", tags=["admin"])
def admin_monthly_report(
    request: Request,
    year: Optional[int] = None,
    month: Optional[int] = None,
    x_api_key: Optional[str] = Header(default=None),
) -> dict:
    """Monthly community impact report. Requires X-API-Key header."""
    _require_admin(request, x_api_key)
    from datetime import datetime as _dt
    now = _dt.utcnow()
    y = year or now.year
    m = month or now.month
    if not (2020 <= y <= 2100 and 1 <= m <= 12):
        raise HTTPException(status_code=422, detail="Invalid year or month.")
    return JSONResponse(
        content=_adb.get_monthly_report(y, m),
        headers=_no_cache_headers(),
    )
