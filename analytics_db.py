"""
analytics_db.py  v3
Privacy-first analytics database layer for the RHS Academic Planner.

Design principles:
- No student academic data stored (grades, GPA, course choices, transcript content).
- Opt-in by default: no browser identifier created or stored before explicit consent.
- Analytics failures never block the core planning workflow.
- Pseudonymous browser UUIDs only; deletion via secure one-time token.
- Three /recommend calls for one plan generation = one completed plan.
- PostgreSQL and SQLite compatible throughout.

Changes from v1:
- DEF-01: CREATE users and feedback on fresh DB initialization.
- DEF-02: Portable boolean defaults and comparisons for SQLite and PostgreSQL.
- DEF-03: Consistent datetime coercion (server_ts can be string in SQLite).
- DEF-06: Strict allowlist validation for all metadata including session attribution.
- DEF-09: Assign deletion credential to existing browsers without one.
- DEF-11: Strictly ordered funnel stages; corrected returning-visitor definition.
- DEF-12: Explicit unavailable state; never return zeros on DB error.
- DEF-13: No silent ephemeral SQLite fallback in production; warning when unset.
- DEF-15: Configurable retention periods (not auto-enabled; owner must approve).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from collections import defaultdict
from datetime import datetime, timezone, timedelta, date as _date

try:
    from zoneinfo import ZoneInfo as _ZoneInfo
    _NY_TZ = _ZoneInfo("America/New_York")
    _HAS_ZONEINFO = True
except Exception:
    _NY_TZ = None
    _HAS_ZONEINFO = False
from typing import Any, Optional

from sqlalchemy import (
    Boolean, Column, DateTime, Integer, String, Text,
    create_engine, func, text,
)
from sqlalchemy.orm import declarative_base, Session

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# DB URL normalization and production detection
# ---------------------------------------------------------------------------

_DB_URL_RAW: Optional[str] = os.environ.get("DATABASE_URL")  # None if not set

def _normalize_db_url(url: str) -> str:
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://"):]
    return url

# V2-05: Explicit production vs development detection.
# Production = DATABASE_URL is explicitly set (should be managed PostgreSQL).
# Development = DATABASE_URL not set (falls back to local SQLite — ephemeral on Render).
# RENDER env var is set by Render.com hosting; use it to detect production.
_IS_RENDER = bool(os.environ.get("RENDER") or os.environ.get("RENDER_SERVICE_ID"))

if _DB_URL_RAW:
    _DB_URL = _normalize_db_url(_DB_URL_RAW)
    _IS_DEV_SQLITE = False
elif _IS_RENDER:
    # V2-05: Running on Render without DATABASE_URL — analytics disabled, planning continues.
    # Do not silently create ephemeral SQLite in production.
    _DB_URL = ""  # will cause engine init to fail safely
    _IS_DEV_SQLITE = False
    log.error(
        "PRODUCTION: DATABASE_URL not set on Render. "
        "Analytics are disabled to prevent data loss. "
        "Provision a managed PostgreSQL database and set DATABASE_URL."
    )
else:
    _DB_URL = "sqlite:///./planner.db"
    _IS_DEV_SQLITE = True
    log.warning(
        "DATABASE_URL not set — using local SQLite (./planner.db). "
        "Data is ephemeral; set DATABASE_URL to PostgreSQL for production."
    )

_IS_SQLITE = _DB_URL.startswith("sqlite") if _DB_URL else False

# Portable boolean defaults for DDL (DEF-02)
_BOOL_F = "0" if _IS_SQLITE else "FALSE"
_BOOL_T = "1" if _IS_SQLITE else "TRUE"

# ---------------------------------------------------------------------------
# Engine — isolated try/except so analytics failure never blocks startup
# ---------------------------------------------------------------------------

engine: Any = None
_DB_AVAILABLE = False
_DB_ERROR: Optional[str] = None

try:
    if not _DB_URL:
        raise ValueError("DATABASE_URL not configured")
    engine = create_engine(
        _DB_URL,
        connect_args={"check_same_thread": False} if _IS_SQLITE else {},
        pool_pre_ping=True,
    )
    # Verify connectivity immediately
    with engine.connect() as _probe:
        _probe.execute(text("SELECT 1"))
    _DB_AVAILABLE = True
except Exception as _e:
    _DB_ERROR = type(_e).__name__
    log.error(
        "Analytics DB init failed (%s) — analytics disabled, planning continues. "
        "Admin dashboard will show explicit unavailable state.",
        _DB_ERROR,
    )

_Base = declarative_base()

# ---------------------------------------------------------------------------
# QA / test mode — read dynamically so tests can set env after import
# ---------------------------------------------------------------------------

def _is_qa_mode() -> bool:
    """Read QA_MODE env var dynamically (not cached at import time)."""
    return os.environ.get("QA_MODE", "false").lower() in ("true", "1", "yes")

# Legacy module-level alias (do not cache the result)
QA_MODE: bool = _is_qa_mode()

# ---------------------------------------------------------------------------
# Retention configuration (DEF-15)
# ---------------------------------------------------------------------------

ANALYTICS_RETENTION_DAYS: int = int(os.environ.get("ANALYTICS_RETENTION_DAYS", "90"))
FEEDBACK_RETENTION_DAYS: int = int(os.environ.get("FEEDBACK_RETENTION_DAYS", "180"))

# DEF-15: Automated retention deletion requires explicit owner opt-in.
# Set ANALYTICS_RETENTION_ENABLED=true in env ONLY after legal/privacy review.
ANALYTICS_RETENTION_ENABLED: bool = (
    os.environ.get("ANALYTICS_RETENTION_ENABLED", "false").lower() in ("true", "1", "yes")
)

# ---------------------------------------------------------------------------
# Models (ORM layer — used only as reference; raw SQL queries used for portability)
# ---------------------------------------------------------------------------

class User(_Base):
    __tablename__ = "users"
    id                  = Column(String, primary_key=True)
    first_seen          = Column(DateTime)
    last_seen           = Column(DateTime)
    deletion_token_hash = Column(String, nullable=True)
    opted_in            = Column(Boolean, default=False)
    is_test             = Column(Boolean, default=False)


class AnalyticsSession(_Base):
    __tablename__ = "sessions"
    session_id    = Column(String, primary_key=True)
    browser_id    = Column(String, nullable=False, index=True)
    server_start  = Column(DateTime, index=True)
    last_activity = Column(DateTime)
    source        = Column(String, nullable=True)
    campaign      = Column(String, nullable=True)
    is_test       = Column(Boolean, default=False)


class AnalyticsEvent(_Base):
    __tablename__ = "events"
    event_id      = Column(String, primary_key=True)
    session_id    = Column(String, nullable=False, index=True)
    event_type    = Column(String, nullable=False, index=True)
    generation_id = Column(String, nullable=True)
    attempt_id    = Column(String, nullable=True)
    server_ts     = Column(DateTime, index=True)
    metadata_json = Column(Text, nullable=True)
    is_test       = Column(Boolean, default=False)


class Feedback(_Base):
    __tablename__ = "feedback"
    id                = Column(String, primary_key=True)
    user_id           = Column(String, default="")
    rating            = Column(Integer, nullable=True)
    comment           = Column(Text, default="")
    created_at        = Column(DateTime)
    submission_id     = Column(String, nullable=True)
    usefulness        = Column(String, nullable=True)
    category          = Column(String, nullable=True)
    fb_type           = Column(String, default="rating")
    status            = Column(String, default="new")
    status_updated_at = Column(DateTime, nullable=True)
    session_id        = Column(String, nullable=True)
    is_test           = Column(Boolean, default=False)


# ---------------------------------------------------------------------------
# Campaign and event constants
# ---------------------------------------------------------------------------

ALLOWED_SOURCES: frozenset = frozenset({
    "facebook", "instagram", "whatsapp", "patch", "tapinto",
    "library", "student_news", "nextdoor", "moms_network", "direct",
})

ALLOWED_CAMPAIGNS: frozenset = frozenset({
    "basking_ridge_moms", "basking_ridge_helping_basking_ridge",
    "student_outreach", "parent_outreach", "community_article",
    "community_workshop", "ridge_article", "neighborhood_outreach",
    "morris_bernards_moms",
})

CAMPAIGN_REGISTRY: list[dict] = [
    {"source": "facebook",      "campaign": "basking_ridge_moms"},
    {"source": "facebook",      "campaign": "basking_ridge_helping_basking_ridge"},
    {"source": "instagram",     "campaign": "student_outreach"},
    {"source": "whatsapp",      "campaign": "parent_outreach"},
    {"source": "patch",         "campaign": "community_article"},
    {"source": "tapinto",       "campaign": "community_article"},
    {"source": "library",       "campaign": "community_workshop"},
    {"source": "student_news",  "campaign": "ridge_article"},
    {"source": "nextdoor",      "campaign": "neighborhood_outreach"},
    {"source": "moms_network",  "campaign": "morris_bernards_moms"},
]

ALLOWED_EVENT_PROPS: dict = {
    "page_view":                frozenset({"page"}),
    "session_started":          frozenset({"source", "campaign"}),
    "planner_opened":           frozenset(),
    "planning_started":         frozenset({"entry_method"}),
    "transcript_parse_started": frozenset({"attempt_id"}),
    "transcript_parse_succeeded": frozenset({"attempt_id", "latency_bucket"}),
    "transcript_parse_failed":  frozenset({"attempt_id", "error_category"}),
    "plan_generation_started":  frozenset({"generation_id"}),
    "plan_generated":           frozenset({"generation_id", "latency_bucket"}),
    "plan_generation_failed":   frozenset({"generation_id", "error_category"}),
    "pathway_viewed":           frozenset({"feature"}),
    "roadmap_viewed":           frozenset(),
    "graduation_viewed":        frozenset(),
    "plan_exported":            frozenset({"format"}),
    "feedback_prompt_shown":    frozenset({"prompt_id"}),
    "feedback_submitted":       frozenset({"category"}),
}

ALLOWED_PROP_VALUES: dict = {
    "page":           frozenset({"home", "planner", "roadmap", "graduation", "feedback"}),
    "entry_method":   frozenset({"manual", "upload"}),
    "latency_bucket": frozenset({"lt1s", "1to3s", "3to10s", "gt10s"}),
    "error_category": frozenset({"validation", "network", "timeout", "provider_unavailable", "internal", "other"}),
    "feature":        frozenset({"standard", "honors", "advanced", "roadmap", "graduation"}),
    "format":         frozenset({"print", "pdf", "other"}),
    # source/campaign in session_started must ALSO be allowlisted (DEF-06)
    "source":         ALLOWED_SOURCES,
    "campaign":       ALLOWED_CAMPAIGNS | frozenset({"unknown", "other", "direct"}),
}

ALLOWED_FEEDBACK_CATEGORIES: frozenset = frozenset({
    "course_prereq_concern", "transcript_upload", "plan_generation",
    "confusing_ui", "feature_suggestion", "general", "other",
})

ALLOWED_USEFULNESS: frozenset = frozenset({"significantly", "somewhat", "no"})
ALLOWED_FEEDBACK_TYPES: frozenset = frozenset({"rating", "issue", "feedback"})
ALLOWED_FEEDBACK_STATUSES: frozenset = frozenset({"new", "in_progress", "resolved"})

# Safe identifier pattern for UUIDs, session IDs, attempt IDs, generation IDs
_SAFE_ID_RE = re.compile(r'^[a-zA-Z0-9_\-]{8,64}$')


# ---------------------------------------------------------------------------
# Migration (DEF-01, DEF-02) — idempotent, versioned, SQLite + PostgreSQL
# ---------------------------------------------------------------------------

def _table_exists(conn, table: str) -> bool:
    if _IS_SQLITE:
        row = conn.execute(
            text("SELECT name FROM sqlite_master WHERE type='table' AND name=:t"),
            {"t": table},
        ).fetchone()
    else:
        row = conn.execute(
            text("SELECT table_name FROM information_schema.tables "
                 "WHERE table_name=:t AND table_schema='public'"),
            {"t": table},
        ).fetchone()
    return row is not None


def _column_exists(conn, table: str, column: str) -> bool:
    if _IS_SQLITE:
        rows = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
        return any(r[1] == column for r in rows)
    else:
        row = conn.execute(
            text("SELECT column_name FROM information_schema.columns "
                 "WHERE table_name=:t AND column_name=:c"),
            {"t": table, "c": column},
        ).fetchone()
        return row is not None


def _add_column(conn, table: str, col_name: str, col_def: str) -> None:
    if not _column_exists(conn, table, col_name):
        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}"))


def _index_exists(conn, index_name: str) -> bool:
    if _IS_SQLITE:
        row = conn.execute(
            text("SELECT name FROM sqlite_master WHERE type='index' AND name=:n"),
            {"n": index_name},
        ).fetchone()
    else:
        row = conn.execute(
            text("SELECT indexname FROM pg_indexes WHERE indexname=:n"),
            {"n": index_name},
        ).fetchone()
    return row is not None


def _create_index(conn, name: str, table: str, cols: str, unique: bool = False) -> None:
    if not _index_exists(conn, name):
        u = "UNIQUE " if unique else ""
        conn.execute(text(f"CREATE {u}INDEX {name} ON {table}({cols})"))


def run_migrations() -> None:
    """
    Idempotent startup migration. Safe to call on every startup.
    DEF-01: Creates all four tables on a completely fresh database.
    DEF-02: Uses portable boolean defaults for SQLite and PostgreSQL.
    Preserves all existing data.
    """
    if not _DB_AVAILABLE or engine is None:
        return
    try:
        with engine.begin() as conn:

            # ---- users (DEF-01: create when absent) ----
            if not _table_exists(conn, "users"):
                conn.execute(text(f"""
                    CREATE TABLE users (
                        id TEXT PRIMARY KEY,
                        first_seen TIMESTAMP,
                        last_seen TIMESTAMP,
                        deletion_token_hash TEXT,
                        opted_in BOOLEAN DEFAULT {_BOOL_F},
                        is_test BOOLEAN DEFAULT {_BOOL_F},
                        consented_at TIMESTAMP
                    )
                """))
            else:
                # Migrate existing table
                _add_column(conn, "users", "deletion_token_hash", "TEXT")
                _add_column(conn, "users", "opted_in",     f"BOOLEAN DEFAULT {_BOOL_F}")
                _add_column(conn, "users", "is_test",      f"BOOLEAN DEFAULT {_BOOL_F}")
                # V2-08: consented_at for accurate new-browser counting (not affected by opt-out)
                _add_column(conn, "users", "consented_at", "TIMESTAMP")

            # ---- feedback (DEF-01: create when absent) ----
            if not _table_exists(conn, "feedback"):
                conn.execute(text(f"""
                    CREATE TABLE feedback (
                        id TEXT PRIMARY KEY,
                        user_id TEXT DEFAULT '',
                        rating INTEGER,
                        comment TEXT DEFAULT '',
                        created_at TIMESTAMP,
                        submission_id TEXT,
                        usefulness TEXT,
                        category TEXT,
                        fb_type TEXT DEFAULT 'rating',
                        status TEXT DEFAULT 'new',
                        status_updated_at TIMESTAMP,
                        session_id TEXT,
                        is_test BOOLEAN DEFAULT {_BOOL_F}
                    )
                """))
            else:
                # Migrate existing table
                _add_column(conn, "feedback", "submission_id",     "TEXT")
                _add_column(conn, "feedback", "usefulness",        "TEXT")
                _add_column(conn, "feedback", "category",          "TEXT")
                _add_column(conn, "feedback", "fb_type",           "TEXT DEFAULT 'rating'")
                _add_column(conn, "feedback", "status",            "TEXT DEFAULT 'new'")
                _add_column(conn, "feedback", "status_updated_at", "TIMESTAMP")
                _add_column(conn, "feedback", "session_id",        "TEXT")
                _add_column(conn, "feedback", "is_test",           f"BOOLEAN DEFAULT {_BOOL_F}")

            # ---- sessions ----
            if not _table_exists(conn, "sessions"):
                conn.execute(text(f"""
                    CREATE TABLE sessions (
                        session_id TEXT PRIMARY KEY,
                        browser_id TEXT NOT NULL,
                        server_start TIMESTAMP,
                        last_activity TIMESTAMP,
                        source TEXT,
                        campaign TEXT,
                        is_test BOOLEAN DEFAULT {_BOOL_F}
                    )
                """))
            _create_index(conn, "ix_sessions_browser_id",    "sessions", "browser_id")
            _create_index(conn, "ix_sessions_server_start",  "sessions", "server_start")

            # ---- events ----
            if not _table_exists(conn, "events"):
                conn.execute(text(f"""
                    CREATE TABLE events (
                        event_id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL,
                        event_type TEXT NOT NULL,
                        generation_id TEXT,
                        attempt_id TEXT,
                        server_ts TIMESTAMP,
                        metadata_json TEXT,
                        is_test BOOLEAN DEFAULT {_BOOL_F}
                    )
                """))
            _create_index(conn, "ix_events_session_id", "events", "session_id")
            _create_index(conn, "ix_events_event_type", "events", "event_type")
            _create_index(conn, "ix_events_server_ts",  "events", "server_ts")

            # Partial unique index on feedback.submission_id
            try:
                _create_index(
                    conn,
                    "ix_feedback_submission_id",
                    "feedback",
                    "submission_id",
                    unique=True,
                )
            except Exception:
                pass  # partial-index syntax differs; handle per-driver below
            if not _index_exists(conn, "ix_feedback_submission_id"):
                try:
                    conn.execute(text(
                        "CREATE UNIQUE INDEX ix_feedback_submission_id "
                        "ON feedback(submission_id) WHERE submission_id IS NOT NULL"
                    ))
                except Exception:
                    pass  # already exists or not supported

        log.info("Analytics migrations complete (QA_MODE=%s, SQLite=%s)", _is_qa_mode(), _IS_SQLITE)
    except Exception as exc:
        log.error("Migration error (%s): %s", type(exc).__name__, str(exc)[:300])
        raise


# ---------------------------------------------------------------------------
# Security helpers
# ---------------------------------------------------------------------------

def generate_deletion_token() -> tuple:
    """Return (plain_token, sha256_hash). Store hash; return plain to client once."""
    token = secrets.token_urlsafe(32)
    h = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return token, h


def verify_deletion_token(plain_token: str, stored_hash: str) -> bool:
    if not plain_token or not stored_hash:
        return False
    computed = hashlib.sha256(plain_token.encode("utf-8")).hexdigest()
    return hmac.compare_digest(computed, stored_hash)


def verify_admin_key(provided: str, expected: str) -> bool:
    if not provided or not expected:
        return False
    return hmac.compare_digest(
        provided.encode("utf-8"),
        expected.encode("utf-8"),
    )


# ---------------------------------------------------------------------------
# Rate limiter — in-memory per-key sliding window (DEF-16)
# ---------------------------------------------------------------------------

_rate_buckets: dict = defaultdict(list)
_RATE_WINDOW = 60.0
_MAX_BUCKETS = 10000  # prevent unbounded memory growth (DEF-16)


def check_rate_limit(key: str, max_calls: int) -> bool:
    """Return True if allowed; False if rate limited."""
    now = time.monotonic()
    # Prune oversized buckets to prevent memory leak (DEF-16)
    if len(_rate_buckets) > _MAX_BUCKETS:
        oldest = min(_rate_buckets, key=lambda k: max(_rate_buckets[k], default=0))
        del _rate_buckets[oldest]
    calls = _rate_buckets[key]
    calls[:] = [t for t in calls if now - t < _RATE_WINDOW]
    if len(calls) >= max_calls:
        return False
    calls.append(now)
    return True


# ---------------------------------------------------------------------------
# Campaign attribution normalization (DEF-06: strict allowlist)
# ---------------------------------------------------------------------------

def normalize_attribution(source: Optional[str], campaign: Optional[str]) -> tuple:
    """
    DEF-06: Normalize and strictly allowlist source/campaign.
    Reject arbitrary strings; never store free-form input verbatim.
    """
    s = (source or "").strip().lower()[:64]
    c = (campaign or "").strip().lower()[:64]
    # Only accept explicitly allowlisted sources/campaigns
    norm_source   = s if s in ALLOWED_SOURCES   else ("direct" if not s else "other")
    norm_campaign = c if c in ALLOWED_CAMPAIGNS else ("unknown" if not c else "other")
    return norm_source, norm_campaign


# ---------------------------------------------------------------------------
# Event property validation (DEF-06: strict allowlist on values too)
# ---------------------------------------------------------------------------

def validate_event_props(event_type: str, props: dict) -> dict:
    """
    DEF-06: Return sanitized props with allowlisted keys AND values.
    Strips any personal information, academic data, or unexpected fields.
    """
    allowed_keys = ALLOWED_EVENT_PROPS.get(event_type, frozenset())
    out: dict = {}
    for k, v in props.items():
        if k not in allowed_keys:
            continue
        v_str = str(v)[:64]
        if k in ALLOWED_PROP_VALUES:
            allowed_vals = ALLOWED_PROP_VALUES[k]
            v_str = v_str if v_str in allowed_vals else "other"
        # Validate safe identifiers (attempt_id, generation_id, prompt_id)
        if k in ("attempt_id", "generation_id", "prompt_id"):
            if not _SAFE_ID_RE.match(v_str):
                continue
        out[k] = v_str
    return out


# ---------------------------------------------------------------------------
# Date / timezone helpers (V2-09: America/New_York reporting boundaries)
# ---------------------------------------------------------------------------

def _utcnow() -> datetime:
    """Return current UTC time as naive datetime for DB storage."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _coerce_dt(v) -> Optional[datetime]:
    """Normalize a value that may be datetime or ISO string from SQLite."""
    if v is None:
        return None
    if isinstance(v, datetime):
        return v
    if isinstance(v, _date):
        return datetime(v.year, v.month, v.day)
    s = str(v).strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:26], fmt)
        except ValueError:
            continue
    return None


def _safe_iso(v) -> Optional[str]:
    """Convert datetime, date, or ISO string to ISO string safely."""
    dt = _coerce_dt(v)
    return dt.isoformat() if dt else None


def _date_to_dt(date_str: str, end: bool = False) -> datetime:
    """Parse YYYY-MM-DD to naive UTC datetime (start-of-day or start-of-next-day)."""
    d = datetime.strptime(date_str[:10], "%Y-%m-%d")
    return d + timedelta(days=1) if end else d


def _ny_date_to_utc_range(date_str: str) -> tuple:
    """
    V2-09: Convert a YYYY-MM-DD date in America/New_York to a UTC (start, end) tuple.
    Handles daylight saving time correctly when zoneinfo is available.
    Falls back to treating date as UTC (day boundary) when zoneinfo unavailable.
    Returns naive UTC datetimes for consistent DB storage.
    """
    if _HAS_ZONEINFO and _NY_TZ is not None:
        d = datetime.strptime(date_str[:10], "%Y-%m-%d")
        start_ny = datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=_NY_TZ)
        end_ny   = start_ny + timedelta(days=1)
        start_utc = start_ny.astimezone(timezone.utc).replace(tzinfo=None)
        end_utc   = end_ny.astimezone(timezone.utc).replace(tzinfo=None)
        return start_utc, end_utc
    # Fallback: UTC day boundaries
    return _date_to_dt(date_str), _date_to_dt(date_str, end=True)


def _parse_reporting_range(start_str: Optional[str], end_str: Optional[str],
                            default_days: int = 30) -> tuple:
    """
    V2-09: Parse a date range from YYYY-MM-DD strings using NY timezone boundaries.
    Returns (start_dt, end_dt) as naive UTC datetimes.
    """
    if start_str and end_str:
        try:
            start_dt, _ = _ny_date_to_utc_range(start_str)
            _, end_dt   = _ny_date_to_utc_range(end_str)
            return start_dt, end_dt
        except ValueError:
            pass
    # Default: last N days ending at start of today (NY time)
    today_str = _utcnow().strftime("%Y-%m-%d")
    _, end_dt = _ny_date_to_utc_range(today_str)   # end_dt = start of tomorrow UTC
    start_dt  = end_dt - timedelta(days=default_days)
    return start_dt, end_dt


# ---------------------------------------------------------------------------
# V2-03: Runtime database health check
# ---------------------------------------------------------------------------

def _check_db_alive() -> bool:
    """
    V2-03: Live probe to detect post-startup database failures.
    Returns False on any connection or query error.
    Does NOT update the global _DB_AVAILABLE flag (startup state is preserved).
    """
    if not _DB_AVAILABLE or engine is None:
        return False
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception as _probe_err:
        log.warning("DB liveness probe failed (%s)", type(_probe_err).__name__)
        return False


# ---------------------------------------------------------------------------
# Analytics status
# ---------------------------------------------------------------------------

def get_analytics_status(live_check: bool = False) -> dict:
    """
    Return analytics DB status.
    live_check=True: performs a live DB probe (V2-03).
    live_check=False (default): returns cached startup status.
    """
    alive = _check_db_alive() if live_check else _DB_AVAILABLE
    return {
        "db_available": alive,
        "db_error": _DB_ERROR if not alive else None,
        "is_qa_mode": _is_qa_mode(),
        "db_url_type": "sqlite" if _IS_SQLITE else "postgresql",
        "is_dev_sqlite": _IS_DEV_SQLITE,
        "is_production": _IS_RENDER,
    }


# ---------------------------------------------------------------------------
# KPI queries (DEF-02: parameterized booleans; DEF-03: datetime coercion)
# ---------------------------------------------------------------------------

def get_kpis(start_dt: datetime, end_dt: datetime) -> dict:
    """
    Compute all KPI metrics for the given UTC period (non-test only).
    FIX-02: Returns None on runtime DB failure to distinguish from legitimately empty data.
    V2-08: new_browsers counted by sessions (not opted_in flag; opt-out-safe).
    """
    if not _DB_AVAILABLE or engine is None:
        return None
    p = {"start": start_dt, "end": end_dt, "f": False, "t": True}

    try:
      with Session(engine) as s:
        def q(sql: str, **extra):
            return s.execute(text(sql), {**p, **extra})

        # Unique tracked browsers in period
        unique_browsers = q(
            "SELECT COUNT(DISTINCT browser_id) FROM sessions "
            "WHERE is_test=:f AND server_start>=:start AND server_start<:end"
        ).scalar() or 0

        # Sessions starting in period
        visits = q(
            "SELECT COUNT(*) FROM sessions "
            "WHERE is_test=:f AND server_start>=:start AND server_start<:end"
        ).scalar() or 0

        # V2-08: New browsers = browsers whose first session is in this period.
        # Uses sessions table (not opted_in flag), so a subsequent opt-out does not
        # reclassify a historical new browser as a legacy/unknown browser.
        new_browsers = q(
            "SELECT COUNT(DISTINCT browser_id) FROM sessions s1 "
            "WHERE s1.is_test=:f AND s1.server_start>=:start AND s1.server_start<:end "
            "AND NOT EXISTS ("
            "  SELECT 1 FROM sessions s2 "
            "  WHERE s2.browser_id=s1.browser_id AND s2.is_test=:f AND s2.server_start<:start"
            ")"
        ).scalar() or 0

        # Returning browsers: active in period AND had a session before the period.
        # (new + returning = unique_browsers; they are mutually exclusive)
        returning_browsers = q(
            "SELECT COUNT(DISTINCT s.browser_id) FROM sessions s "
            "WHERE s.is_test=:f AND s.server_start>=:start AND s.server_start<:end "
            "AND EXISTS ("
            "  SELECT 1 FROM sessions older "
            "  WHERE older.browser_id=s.browser_id AND older.is_test=:f AND older.server_start<:start"
            ")"
        ).scalar() or 0

        # Browsers completing a plan
        browsers_completing = q(
            "SELECT COUNT(DISTINCT s.browser_id) FROM events e "
            "JOIN sessions s ON s.session_id=e.session_id "
            "WHERE e.is_test=:f AND e.event_type='plan_generated' "
            "AND e.server_ts>=:start AND e.server_ts<:end"
        ).scalar() or 0

        # Completed plans (distinct generation_id)
        completed_plans = q(
            "SELECT COUNT(DISTINCT generation_id) FROM events "
            "WHERE is_test=:f AND event_type='plan_generated' "
            "AND generation_id IS NOT NULL AND server_ts>=:start AND server_ts<:end"
        ).scalar() or 0

        # Plan success rate
        plan_succeeded = q(
            "SELECT COUNT(DISTINCT generation_id) FROM events "
            "WHERE is_test=:f AND event_type='plan_generated' "
            "AND generation_id IS NOT NULL AND server_ts>=:start AND server_ts<:end"
        ).scalar() or 0
        plan_failed = q(
            "SELECT COUNT(DISTINCT generation_id) FROM events "
            "WHERE is_test=:f AND event_type='plan_generation_failed' "
            "AND generation_id IS NOT NULL AND server_ts>=:start AND server_ts<:end"
        ).scalar() or 0
        plan_denom = plan_succeeded + plan_failed
        plan_success_rate = round(plan_succeeded / plan_denom, 3) if plan_denom else None

        # Session conversion rate
        sessions_with_plan = q(
            "SELECT COUNT(DISTINCT s.session_id) FROM sessions s "
            "JOIN events e ON e.session_id=s.session_id "
            "WHERE s.is_test=:f AND s.server_start>=:start AND s.server_start<:end "
            "AND e.event_type='plan_generated'"
        ).scalar() or 0
        conversion_rate = round(sessions_with_plan / visits, 3) if visits else None

        # PDF parse success rate
        parse_succeeded = q(
            "SELECT COUNT(DISTINCT attempt_id) FROM events "
            "WHERE is_test=:f AND event_type='transcript_parse_succeeded' "
            "AND attempt_id IS NOT NULL AND server_ts>=:start AND server_ts<:end"
        ).scalar() or 0
        parse_failed = q(
            "SELECT COUNT(DISTINCT attempt_id) FROM events "
            "WHERE is_test=:f AND event_type='transcript_parse_failed' "
            "AND attempt_id IS NOT NULL AND server_ts>=:start AND server_ts<:end"
        ).scalar() or 0
        parse_denom = parse_succeeded + parse_failed
        parse_success_rate = round(parse_succeeded / parse_denom, 3) if parse_denom else None

        # Ratings
        rating_rows = s.execute(
            text("SELECT rating FROM feedback WHERE is_test=:f AND rating IS NOT NULL "
                 "AND created_at>=:start AND created_at<:end"),
            p,
        ).fetchall()
        ratings = [r[0] for r in rating_rows if r[0] is not None]
        avg_rating = round(sum(ratings) / len(ratings), 2) if ratings else None
        rating_count = len(ratings)
        dist: dict = {1: 0, 2: 0, 3: 0, 4: 0, 5: 0}
        for r in ratings:
            if 1 <= r <= 5:
                dist[r] = dist.get(r, 0) + 1

        # Helpfulness
        use_rows = s.execute(
            text("SELECT usefulness FROM feedback WHERE is_test=:f AND usefulness IS NOT NULL "
                 "AND created_at>=:start AND created_at<:end"),
            p,
        ).fetchall()
        usefulness_vals = [r[0] for r in use_rows if r[0]]
        use_count = len(usefulness_vals)
        helpful = sum(1 for v in usefulness_vals if v in ("significantly", "somewhat"))
        helpfulness_pct = round(helpful / use_count * 100, 1) if use_count else None
        use_breakdown = {
            "significantly": usefulness_vals.count("significantly"),
            "somewhat": usefulness_vals.count("somewhat"),
            "no": usefulness_vals.count("no"),
        }

        # Total feedback responses
        feedback_responses = q(
            "SELECT COUNT(*) FROM feedback WHERE is_test=:f "
            "AND created_at>=:start AND created_at<:end"
        ).scalar() or 0

        # Issues by category
        issue_rows = s.execute(
            text("SELECT category, COUNT(*) FROM feedback "
                 "WHERE is_test=:f AND fb_type='issue' AND created_at>=:start AND created_at<:end "
                 "GROUP BY category"),
            p,
        ).fetchall()
        issues_by_category = {r[0] or "other": r[1] for r in issue_rows}

        # Issues by status
        status_rows = s.execute(
            text("SELECT status, COUNT(*) FROM feedback "
                 "WHERE is_test=:f AND fb_type='issue' AND created_at>=:start AND created_at<:end "
                 "GROUP BY status"),
            p,
        ).fetchall()
        issues_by_status = {r[0] or "new": r[1] for r in status_rows}

        # Coverage start (DEF-03: coerce safely)
        first_event_raw = s.execute(
            text("SELECT MIN(server_ts) FROM events WHERE is_test=:f"), {"f": False}
        ).scalar()
        coverage_start = _safe_iso(first_event_raw)

        # Legacy lifetime browsers (pre-analytics era)
        legacy_browsers = s.execute(
            text("SELECT COUNT(*) FROM users WHERE (opted_in IS NULL OR opted_in=:f)"),
            {"f": False},
        ).scalar() or 0

      return {
        "unique_browsers": unique_browsers,
        "visits": visits,
        "new_browsers": new_browsers,
        "returning_browsers": returning_browsers,
        "browsers_completing_plan": browsers_completing,
        "completed_plans": completed_plans,
        "plan_success_rate": plan_success_rate,
        "plan_succeeded": plan_succeeded,
        "plan_failed": plan_failed,
        "session_conversion_rate": conversion_rate,
        "sessions_with_plan": sessions_with_plan,
        "avg_rating": avg_rating,
        "rating_count": rating_count,
        "rating_distribution": dist,
        "helpfulness_pct": helpfulness_pct,
        "helpfulness_count": use_count,
        "helpfulness_breakdown": use_breakdown,
        "feedback_responses": feedback_responses,
        "pdf_parse_success_rate": parse_success_rate,
        "pdf_parse_succeeded": parse_succeeded,
        "pdf_parse_failed": parse_failed,
        "issues_by_category": issues_by_category,
        "issues_by_status": issues_by_status,
        "coverage_start": coverage_start,
        "legacy_lifetime_browsers": legacy_browsers,
      }
    except Exception as _exc:
        log.warning("get_kpis runtime failure (%s) — returning None to signal failure", type(_exc).__name__)
        return None


def get_daily_trend(start_dt: datetime, end_dt: datetime) -> list:
    """Daily unique browsers and completed plans. Returns None on runtime DB failure (FIX-02)."""
    if not _DB_AVAILABLE or engine is None:
        return None
    p = {"start": start_dt, "end": end_dt, "f": False}
    try:
        day_sess = "strftime('%Y-%m-%d', server_start)" if _IS_SQLITE else "CAST(server_start AS DATE)"
        day_ev   = "strftime('%Y-%m-%d', server_ts)"    if _IS_SQLITE else "CAST(server_ts AS DATE)"

        with Session(engine) as s:
            browser_rows = s.execute(
                text(f"SELECT {day_sess} as d, COUNT(DISTINCT browser_id) "
                     f"FROM sessions WHERE is_test=:f AND server_start>=:start AND server_start<:end "
                     f"GROUP BY d ORDER BY d"),
                p,
            ).fetchall()
            plan_rows = s.execute(
                text(f"SELECT {day_ev} as d, COUNT(DISTINCT generation_id) "
                     f"FROM events WHERE is_test=:f AND event_type='plan_generated' "
                     f"AND generation_id IS NOT NULL AND server_ts>=:start AND server_ts<:end "
                     f"GROUP BY d ORDER BY d"),
                p,
            ).fetchall()

        # Coerce date values (may be date objects or strings)
        def _day_str(v) -> str:
            if isinstance(v, _date):
                return v.isoformat()
            return str(v)[:10]

        browser_map = {_day_str(r[0]): r[1] for r in browser_rows}
        plan_map    = {_day_str(r[0]): r[1] for r in plan_rows}
        all_days = sorted(set(browser_map.keys()) | set(plan_map.keys()))
        return [
            {"date": d, "browsers": browser_map.get(d, 0), "plans": plan_map.get(d, 0)}
            for d in all_days
        ]
    except Exception as _exc:
        log.warning("get_daily_trend runtime failure (%s)", type(_exc).__name__)
        return None


def get_funnel(start_dt: datetime, end_dt: datetime) -> list:
    """
    V2-06: True sequential funnel. Each stage is a strict subset of the prior:
      - Stage 1: all non-QA sessions starting in the period.
      - Stage 2: Stage-1 sessions that ALSO had a planner_opened event (non-QA).
      - Stage 3: Stage-2 sessions that ALSO had a planning_started event (non-QA).
      - Stage 4: Stage-3 sessions that ALSO had a plan_generated event (non-QA).

    V2-12: QA data excluded at every stage (both sessions AND events filtered).
    """
    if not _DB_AVAILABLE or engine is None:
        return None
    p = {"start": start_dt, "end": end_dt, "f": False}

    try:
        with Session(engine) as s:
            # Stage 1: eligible non-QA sessions in period
            eligible_rows = s.execute(
                text("SELECT session_id FROM sessions "
                     "WHERE is_test=:f AND server_start>=:start AND server_start<:end"),
                p,
            ).fetchall()
            stage1_ids = set(r[0] for r in eligible_rows)

            def _sessions_with_event(candidate_ids: set, event_type: str) -> set:
                """Return subset of candidate_ids that had a non-QA event of this type."""
                if not candidate_ids:
                    return set()
                ph = ",".join(f":sid{i}" for i in range(len(candidate_ids)))
                sp = {f"sid{i}": v for i, v in enumerate(candidate_ids)}
                rows = s.execute(
                    text(f"SELECT DISTINCT session_id FROM events "
                         f"WHERE event_type=:et AND is_test=:f AND session_id IN ({ph})"),
                    {"et": event_type, "f": False, **sp},
                ).fetchall()
                return {r[0] for r in rows}

            stage2_ids = _sessions_with_event(stage1_ids, "planner_opened")
            stage3_ids = _sessions_with_event(stage2_ids, "planning_started")
            stage4_ids = _sessions_with_event(stage3_ids, "plan_generated")

        return [
            {"stage": "session_started",  "count": len(stage1_ids)},
            {"stage": "planner_opened",   "count": len(stage2_ids)},
            {"stage": "planning_started", "count": len(stage3_ids)},
            {"stage": "plan_generated",   "count": len(stage4_ids)},
        ]
    except Exception as _exc:
        log.warning("get_funnel runtime failure (%s)", type(_exc).__name__)
        return None


def get_attribution(start_dt: datetime, end_dt: datetime) -> list:
    """Sessions, unique browsers, completed plans, conversion rate by source/campaign.
    FIX-02: Returns None on runtime DB failure (never raises, never returns partial data)."""
    if not _DB_AVAILABLE or engine is None:
        return None
    p = {"start": start_dt, "end": end_dt, "f": False}

    try:
        with Session(engine) as s:
            rows = s.execute(
                text("""
                    SELECT
                        s.source,
                        s.campaign,
                        COUNT(DISTINCT s.session_id) AS sessions,
                        COUNT(DISTINCT s.browser_id) AS browsers,
                        COUNT(DISTINCT CASE WHEN e.event_type='plan_generated' THEN s.session_id END) AS plan_sess
                    FROM sessions s
                    LEFT JOIN events e ON e.session_id=s.session_id
                    WHERE s.is_test=:f AND s.server_start>=:start AND s.server_start<:end
                    GROUP BY s.source, s.campaign
                    ORDER BY sessions DESC
                """),
                p,
            ).fetchall()

        result = []
        for r in rows:
            sess      = r[2] or 0
            plan_sess = r[4] or 0
            result.append({
                "source":          r[0] or "direct",
                "campaign":        r[1] or "unknown",
                "sessions":        sess,
                "browsers":        r[3] or 0,
                "plan_sessions":   plan_sess,
                "conversion_rate": round(plan_sess / sess, 3) if sess else None,
            })
        return result
    except Exception as _exc:
        log.warning("get_attribution runtime failure (%s) — returning None", type(_exc).__name__)
        return None


def get_feature_usage(start_dt: datetime, end_dt: datetime) -> list:
    """Distinct sessions using each feature. FIX-02: Returns None on runtime DB failure."""
    if not _DB_AVAILABLE or engine is None:
        return None
    p = {"start": start_dt, "end": end_dt, "f": False}
    feature_events = ["planner_opened", "planning_started", "roadmap_viewed",
                      "graduation_viewed", "plan_exported"]

    try:
        with Session(engine) as s:
            rows = s.execute(
                text("""
                    SELECT e.event_type, COUNT(DISTINCT e.session_id)
                    FROM events e
                    JOIN sessions ses ON ses.session_id=e.session_id
                    WHERE e.is_test=:f AND ses.server_start>=:start AND ses.server_start<:end
                    AND e.event_type IN ({})
                    GROUP BY e.event_type ORDER BY COUNT(DISTINCT e.session_id) DESC
                """.format(",".join(f"'{et}'" for et in feature_events))),
                p,
            ).fetchall()

        return [{"feature": r[0], "sessions": r[1]} for r in rows]
    except Exception as _exc:
        log.warning("get_feature_usage runtime failure (%s) — returning None", type(_exc).__name__)
        return None


def get_reliability_stats(start_dt: datetime, end_dt: datetime) -> dict:
    """Error categories and latency buckets. FIX-02: Returns None on runtime DB failure."""
    if not _DB_AVAILABLE or engine is None:
        return None
    p = {"start": start_dt, "end": end_dt, "f": False}

    try:
        with Session(engine) as s:
            err_rows = s.execute(
                text("SELECT metadata_json FROM events "
                     "WHERE is_test=:f AND event_type IN ('plan_generation_failed','transcript_parse_failed') "
                     "AND server_ts>=:start AND server_ts<:end"),
                p,
            ).fetchall()
            lat_rows = s.execute(
                text("SELECT metadata_json FROM events "
                     "WHERE is_test=:f AND event_type IN ('plan_generated','transcript_parse_succeeded') "
                     "AND server_ts>=:start AND server_ts<:end"),
                p,
            ).fetchall()

        err_cats: dict = defaultdict(int)
        latency: dict  = defaultdict(int)
        for row in err_rows:
            try:
                meta = json.loads(row[0] or "{}")
                err_cats[meta.get("error_category", "other")] += 1
            except Exception:
                err_cats["other"] += 1
        for row in lat_rows:
            try:
                meta = json.loads(row[0] or "{}")
                lb = meta.get("latency_bucket")
                if lb:
                    latency[lb] += 1
            except Exception:
                pass

        return {"error_categories": dict(err_cats), "latency_buckets": dict(latency)}
    except Exception as _exc:
        log.warning("get_reliability_stats runtime failure (%s) — returning None", type(_exc).__name__)
        return None


def get_feedback_list(
    page: int = 1,
    page_size: int = 20,
    status: Optional[str] = None,
    fb_type: Optional[str] = None,
    min_rating: Optional[int] = None,
    max_rating: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    include_test: bool = False,
) -> dict:
    """DEF-03: Datetime coercion applied to all timestamp fields."""
    if not _DB_AVAILABLE or engine is None:
        return {"items": [], "total": 0, "page": page, "page_size": page_size}

    page = max(1, page)
    page_size = min(100, max(1, page_size))
    offset = (page - 1) * page_size

    filters: list = []
    params: dict = {"offset": offset, "limit": page_size}
    if not include_test:
        filters.append("is_test=:is_test_f")
        params["is_test_f"] = False
    if status and status in ALLOWED_FEEDBACK_STATUSES:
        filters.append("status=:status")
        params["status"] = status
    if fb_type and fb_type in ALLOWED_FEEDBACK_TYPES:
        filters.append("fb_type=:fb_type")
        params["fb_type"] = fb_type
    if min_rating is not None:
        filters.append("rating>=:min_rating")
        params["min_rating"] = min_rating
    if max_rating is not None:
        filters.append("rating<=:max_rating")
        params["max_rating"] = max_rating
    if start_date:
        filters.append("created_at>=:start_date")
        params["start_date"] = _date_to_dt(start_date)
    if end_date:
        filters.append("created_at<:end_date")
        params["end_date"] = _date_to_dt(end_date, end=True)

    where = ("WHERE " + " AND ".join(filters)) if filters else ""

    with Session(engine) as s:
        total = s.execute(text(f"SELECT COUNT(*) FROM feedback {where}"), params).scalar() or 0
        rows  = s.execute(
            text(f"SELECT id, rating, comment, created_at, submission_id, usefulness, "
                 f"category, fb_type, status, status_updated_at, is_test "
                 f"FROM feedback {where} "
                 f"ORDER BY created_at DESC LIMIT :limit OFFSET :offset"),
            params,
        ).fetchall()

    items = [
        {
            "id": r[0],
            "rating": r[1],
            "has_comment": bool(r[2]),
            "comment": r[2] or "",
            "created_at": _safe_iso(r[3]),
            "submission_id": r[4],
            "usefulness": r[5],
            "category": r[6],
            "fb_type": r[7] or "rating",
            "status": r[8] or "new",
            "status_updated_at": _safe_iso(r[9]),
            "is_test": bool(r[10]),
        }
        for r in rows
    ]
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def update_feedback_status(feedback_id: str, new_status: str) -> bool:
    if not _DB_AVAILABLE or engine is None:
        return False
    if new_status not in ALLOWED_FEEDBACK_STATUSES:
        return False
    with Session(engine) as s:
        result = s.execute(
            text("UPDATE feedback SET status=:status, status_updated_at=:now WHERE id=:id"),
            {"status": new_status, "now": _utcnow(), "id": feedback_id},
        )
        s.commit()
        return result.rowcount > 0


def delete_feedback_comment(feedback_id: str) -> bool:
    """Redact the comment text; keep rating and metadata."""
    if not _DB_AVAILABLE or engine is None:
        return False
    with Session(engine) as s:
        result = s.execute(
            text("UPDATE feedback SET comment='' WHERE id=:id"),
            {"id": feedback_id},
        )
        s.commit()
        return result.rowcount > 0


def export_csv_data(start_dt: datetime, end_dt: datetime) -> dict:
    """Aggregate data for CSV export. No IDs, comments, or personal data."""
    if not _DB_AVAILABLE or engine is None:
        return {}
    return {
        "daily_usage":        get_daily_trend(start_dt, end_dt),
        "campaign_performance": get_attribution(start_dt, end_dt),
        "kpis":               get_kpis(start_dt, end_dt),
        "feature_usage":      get_feature_usage(start_dt, end_dt),
        "reliability":        get_reliability_stats(start_dt, end_dt),
    }


def get_monthly_report(year: int, month: int) -> dict:
    """Aggregate monthly impact report — no raw comments or identifiers."""
    from calendar import monthrange
    days_in_month = monthrange(year, month)[1]
    start_dt = datetime(year, month, 1)
    end_dt   = datetime(year, month, days_in_month) + timedelta(days=1)

    if not _DB_AVAILABLE:
        return {
            "period": f"{year}-{month:02d}",
            "error": "Analytics database unavailable.",
            "limitations": "No data available.",
        }

    kpis       = get_kpis(start_dt, end_dt)
    attribution = get_attribution(start_dt, end_dt)

    fb_summary: dict = {}
    if engine is not None:
        p = {"start": start_dt, "end": end_dt, "f": False}
        with Session(engine) as s:
            cat_rows = s.execute(
                text("SELECT category, COUNT(*) FROM feedback "
                     "WHERE is_test=:f AND fb_type='issue' AND created_at>=:start AND created_at<:end "
                     "GROUP BY category"),
                p,
            ).fetchall()
            res_rows = s.execute(
                text("SELECT status, COUNT(*) FROM feedback "
                     "WHERE is_test=:f AND fb_type='issue' AND created_at>=:start AND created_at<:end "
                     "GROUP BY status"),
                p,
            ).fetchall()
        fb_summary = {
            "issues_by_category": {r[0] or "other": r[1] for r in cat_rows},
            "issues_by_status":   {r[0] or "new":   r[1] for r in res_rows},
        }

    return {
        "period": f"{year}-{month:02d}",
        "adoption": {
            "unique_tracked_browsers": kpis.get("unique_browsers"),
            "note": "Consenting browsers only; not unique individual students.",
        },
        "plans_completed": kpis.get("completed_plans"),
        "session_conversion_rate": kpis.get("session_conversion_rate"),
        "rating": {
            "average": kpis.get("avg_rating"),
            "response_count": kpis.get("rating_count"),
        },
        "helpfulness": {
            "percent_easier": kpis.get("helpfulness_pct"),
            "response_count": kpis.get("helpfulness_count"),
            "breakdown": kpis.get("helpfulness_breakdown"),
        },
        "outreach_channels": attribution[:10],
        "feedback": fb_summary,
        "limitations": (
            "Analytics covers only users who opted into tracking. "
            "Historical data predating analytics opt-in is not included. "
            "Browser count is not equivalent to unique student count."
        ),
    }


# ---------------------------------------------------------------------------
# Retention (DEF-15) — documented, configurable, NOT auto-enabled
# ---------------------------------------------------------------------------

def get_retention_config() -> dict:
    """Return configured retention periods. Deletion jobs are NOT automatic by default."""
    return {
        "analytics_retention_days": ANALYTICS_RETENTION_DAYS,
        "feedback_retention_days": FEEDBACK_RETENTION_DAYS,
        "deletion_enabled": ANALYTICS_RETENTION_ENABLED,
        "note": (
            "Automated retention deletion is currently ENABLED — records older than "
            "the configured periods will be deleted on each cleanup call."
            if ANALYTICS_RETENTION_ENABLED else
            "Automated retention deletion is currently DISABLED. "
            "Owner must set ANALYTICS_RETENTION_ENABLED=true to activate. "
            "Call run_retention_cleanup(dry_run=False) only after explicit approval."
        ),
    }


def run_retention_cleanup(dry_run: bool = True) -> dict:
    """
    V2-04: Configurable, cascading retention cleanup.
    - Deletes expired events first, then orphaned sessions, then inactive browsers.
    - Anonymizes feedback older than feedback_cutoff (clears comment text).
    - Prevents orphaned events and broken session references.
    - dry_run=True (default): count-only, no mutations.
    - Set dry_run=False only after explicit owner approval.
    """
    if not _DB_AVAILABLE or engine is None:
        return {"error": "analytics_unavailable"}

    analytics_cutoff = _utcnow() - timedelta(days=ANALYTICS_RETENTION_DAYS)
    feedback_cutoff  = _utcnow() - timedelta(days=FEEDBACK_RETENTION_DAYS)

    try:
        with Session(engine) as s:
            # Count expired records
            old_events = s.execute(
                text("SELECT COUNT(*) FROM events WHERE server_ts < :cutoff"),
                {"cutoff": analytics_cutoff},
            ).scalar() or 0

            # Sessions with no events remaining after event cleanup, or last_activity expired
            old_sessions = s.execute(
                text("SELECT COUNT(*) FROM sessions WHERE last_activity < :cutoff"),
                {"cutoff": analytics_cutoff},
            ).scalar() or 0

            # Inactive browsers: last_seen before analytics cutoff AND opted_in=False
            # (opted-in browsers keep their record until they delete; we only clean up inactive/opted-out)
            old_browsers = s.execute(
                text("SELECT COUNT(*) FROM users WHERE last_seen < :cutoff AND (opted_in IS NULL OR opted_in=:f)"),
                {"cutoff": analytics_cutoff, "f": False},
            ).scalar() or 0

            # Feedback older than cutoff (redact comments; keep aggregate counts)
            old_feedback_with_comments = s.execute(
                text("SELECT COUNT(*) FROM feedback WHERE created_at < :cutoff AND comment != ''"),
                {"cutoff": feedback_cutoff},
            ).scalar() or 0

            old_feedback_total = s.execute(
                text("SELECT COUNT(*) FROM feedback WHERE created_at < :cutoff"),
                {"cutoff": feedback_cutoff},
            ).scalar() or 0

            if dry_run:
                return {
                    "dry_run": True,
                    "deletion_enabled": ANALYTICS_RETENTION_ENABLED,
                    "would_delete_events": old_events,
                    "would_delete_sessions": old_sessions,
                    "would_purge_inactive_browsers": old_browsers,
                    "would_redact_feedback_comments": old_feedback_with_comments,
                    "would_delete_feedback_rows": old_feedback_total,
                    "analytics_cutoff": analytics_cutoff.isoformat(),
                    "feedback_cutoff": feedback_cutoff.isoformat(),
                    "retention_days": {
                        "analytics": ANALYTICS_RETENTION_DAYS,
                        "feedback": FEEDBACK_RETENTION_DAYS,
                    },
                }

            # DEF-15: Refuse actual deletion unless owner has explicitly enabled it.
            if not ANALYTICS_RETENTION_ENABLED:
                return {
                    "dry_run": False,
                    "skipped": True,
                    "reason": "ANALYTICS_RETENTION_ENABLED is not set to true — no records deleted.",
                    "would_delete_events": old_events,
                    "would_delete_sessions": old_sessions,
                    "would_purge_inactive_browsers": old_browsers,
                }

            # --- Actual deletion: cascade order prevents orphans (V2-04) ---
            # 1. Events first
            s.execute(text("DELETE FROM events WHERE server_ts < :cutoff"),
                      {"cutoff": analytics_cutoff})
            # 2. Sessions with no remaining events and expired last_activity
            s.execute(text("DELETE FROM sessions WHERE last_activity < :cutoff"),
                      {"cutoff": analytics_cutoff})
            # 3. Inactive opted-out browsers
            s.execute(
                text("DELETE FROM users WHERE last_seen < :cutoff AND (opted_in IS NULL OR opted_in=:f)"),
                {"cutoff": analytics_cutoff, "f": False},
            )
            # 4. Redact old feedback comment text; delete very old rows
            s.execute(
                text("UPDATE feedback SET comment='' WHERE created_at < :cutoff AND comment != ''"),
                {"cutoff": feedback_cutoff},
            )
            very_old = feedback_cutoff - timedelta(days=180)  # delete after 2x retention
            s.execute(text("DELETE FROM feedback WHERE created_at < :very_old"),
                      {"very_old": very_old})
            s.commit()

        return {
            "dry_run": False,
            "deleted_events": old_events,
            "deleted_sessions": old_sessions,
            "purged_inactive_browsers": old_browsers,
            "redacted_feedback_comments": old_feedback_with_comments,
        }
    except Exception as _exc:
        log.error("Retention cleanup failed (%s)", type(_exc).__name__)
        return {"error": type(_exc).__name__}
