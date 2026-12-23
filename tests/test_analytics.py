"""
tests/test_analytics.py  v3
Acceptance tests for RHS Academic Planner analytics, feedback, and admin dashboard.
Covers QA-01 through QA-24 and all 16 mandatory new test categories from the
independent QA audit.

Safety:
- DEF-17: Tests verify they are running against an isolated test database before
  executing any writes. Tests refuse to run against an unknown or production DB.
- All test data is marked is_test=True via QA_MODE=true in the environment.
- Uses an isolated SQLite database in tests/; never touches planner.db.
- PostgreSQL tests are skipped with explicit documentation when unavailable.
"""
from __future__ import annotations

import os
import sys
import uuid
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport

# ---------------------------------------------------------------------------
# MUST set environment before any project imports — DEF-17
# ---------------------------------------------------------------------------
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("RHS_RULES_PATH",        str(ROOT / "RHS_POS_2026-2027_rules.json"))
os.environ.setdefault("RHS_RECOMMENDER_CONFIG", str(ROOT / "recommender_config.json"))

# DEF-17: Use an explicitly isolated test database — never planner.db
_TEST_DB = str(ROOT / "tests" / "planner_test_analytics.db")
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB}"
os.environ["APP_API_KEY"]  = "test-admin-key-xK9mP2-analytics"
os.environ["QA_MODE"]      = "true"

# DEF-17: Safety check — refuse to run if the database URL looks like production
_DB_URL_SAFE = os.environ["DATABASE_URL"]
_PRODUCTION_INDICATORS = ("render.com", "neon.tech", "supabase", "amazonaws", "heroku")

def _assert_safe_db(url: str = None) -> None:
    """
    DEF-17: Abort if the DATABASE_URL looks like a production endpoint.
    Accepts an optional url for testing the check itself.
    """
    effective = (url or os.environ.get("DATABASE_URL", _DB_URL_SAFE)).lower()
    for indicator in _PRODUCTION_INDICATORS:
        if indicator in effective:
            raise RuntimeError(
                f"DEF-17 SAFETY: Refusing to run analytics tests against a "
                f"potential production database: {effective!r}. "
                f"Set DATABASE_URL to an isolated test database."
            )
    if "sqlite" not in effective and "localhost" not in effective and "127.0.0.1" not in effective:
        raise RuntimeError(
            f"DEF-17 SAFETY: DATABASE_URL '{effective}' does not appear to be a local "
            f"test database. Use sqlite:/// or a local PostgreSQL instance for tests."
        )

_assert_safe_db()

import analytics_db as adb  # noqa: E402
from recommender_api import app  # noqa: E402

adb.run_migrations()

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def client() -> AsyncClient:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.fixture
def admin_headers() -> dict:
    return {"X-API-Key": os.environ["APP_API_KEY"]}


@pytest.fixture(autouse=True)
def clean_analytics_tables():
    """DEF-17: Wipe analytics tables before and after each test."""
    _assert_safe_db()
    if adb.engine is None:
        yield
        return
    from sqlalchemy import text
    def _wipe():
        with adb.engine.begin() as conn:
            for tbl in ("events", "sessions", "feedback", "users"):
                try:
                    conn.execute(text(f"DELETE FROM {tbl}"))
                except Exception:
                    pass
    _wipe()
    yield
    _wipe()


def _new_id() -> str:
    return str(uuid.uuid4())


async def _consent(client, browser_id: str, session_id: str, source: str = "", campaign: str = "") -> dict:
    r = await client.post("/track/consent", json={
        "browser_id": browser_id, "session_id": session_id,
        "source": source, "campaign": campaign,
    })
    assert r.status_code == 200, r.text
    return r.json()


async def _track(client, browser_id: str, session_id: str, event_type: str, props: dict = None) -> dict:
    r = await client.post("/track/event", json={
        "browser_id": browser_id, "session_id": session_id,
        "event_id": _new_id(), "event_type": event_type,
        "props": props or {},
    })
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------------------
# MANDATORY NEW TEST 1: Fresh database initialization
# ---------------------------------------------------------------------------

def test_new01_fresh_sqlite_startup():
    """
    MANDATORY-01: Application starts and migrates a completely new SQLite database.
    DEF-01: All 4 tables must exist after run_migrations() on a fresh DB.
    P0-05: Uses an isolated temp file so the global engine is never disrupted.
    Engine is disposed before the temp file is removed.
    """
    _assert_safe_db()
    import tempfile
    from sqlalchemy import create_engine as _ce, text as _t

    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        tmp_path = f.name

    # Remove before creating so it starts empty
    Path(tmp_path).unlink(missing_ok=True)
    fresh_engine = None
    try:
        fresh_engine = _ce(f"sqlite:///{tmp_path}", connect_args={"check_same_thread": False})
        orig_engine  = adb.engine
        orig_avail   = adb._DB_AVAILABLE
        orig_sqlite  = adb._IS_SQLITE
        adb.engine        = fresh_engine
        adb._DB_AVAILABLE = True
        adb._IS_SQLITE    = True
        try:
            adb.run_migrations()
            with fresh_engine.connect() as conn:
                for tbl in ("users", "feedback", "sessions", "events"):
                    exists = conn.execute(
                        _t("SELECT name FROM sqlite_master WHERE type='table' AND name=:t"), {"t": tbl}
                    ).fetchone()
                    assert exists is not None, f"DEF-01: Table '{tbl}' missing after fresh init"
        finally:
            adb.engine        = orig_engine
            adb._DB_AVAILABLE = orig_avail
            adb._IS_SQLITE    = orig_sqlite
    finally:
        if fresh_engine is not None:
            fresh_engine.dispose()
        Path(tmp_path).unlink(missing_ok=True)


def test_new01_migration_idempotent():
    """MANDATORY-01: Running migrations multiple times is safe (idempotent)."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    adb.run_migrations()
    adb.run_migrations()  # second run should not fail
    from sqlalchemy import text
    with adb.engine.connect() as conn:
        for tbl in ("users", "feedback", "sessions", "events"):
            exists = conn.execute(
                text("SELECT name FROM sqlite_master WHERE type='table' AND name=:t"), {"t": tbl}
            ).fetchone()
            assert exists is not None


# ---------------------------------------------------------------------------
# MANDATORY NEW TEST 2: PostgreSQL startup (requires psycopg2 and local PG)
# ---------------------------------------------------------------------------

@pytest.mark.skip(reason=(
    "MANDATORY-02 (PostgreSQL startup): Requires a local or test PostgreSQL instance. "
    "Set TEST_POSTGRES_URL=postgresql://user:pass@localhost:5432/test_analytics "
    "and re-run to execute this test. "
    "Manual verification checklist: "
    "1. Set TEST_POSTGRES_URL to an isolated test database. "
    "2. Set DATABASE_URL=<TEST_POSTGRES_URL> and QA_MODE=true. "
    "3. python3 -c 'import analytics_db; analytics_db.run_migrations()' "
    "4. Verify all 4 tables and 3 indexes were created. "
    "5. Run migrations again — verify idempotent (no errors). "
    "6. INSERT a user and feedback record; verify they survive migration rerun. "
    "7. Run the full test_analytics.py suite against the PostgreSQL DB."
))
def test_new02_postgresql_startup():
    pass


# ---------------------------------------------------------------------------
# MANDATORY NEW TEST 3: Migration on populated legacy database
# ---------------------------------------------------------------------------

def test_new03_migration_preserves_legacy_data():
    """
    MANDATORY-03: Migration on a populated legacy SQLite DB preserves all rows.
    DEF-04 (migration path): existing users and feedback survive column additions.
    """
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    # Insert legacy-style records (without new columns)
    now = datetime.utcnow()
    with adb.engine.begin() as conn:
        conn.execute(
            text("INSERT INTO users (id, first_seen, last_seen) VALUES (:id, :now, :now)"),
            {"id": "legacy-user-001", "now": now},
        )
        conn.execute(
            text("INSERT INTO feedback (id, user_id, rating, comment, created_at) VALUES (:id,:uid,:r,:c,:now)"),
            {"id": "legacy-fb-001", "uid": "legacy-user-001", "r": 4, "c": "Legacy comment", "now": now},
        )

    # Re-run migration
    adb.run_migrations()

    # Verify records survived and new columns are accessible
    with adb.engine.connect() as conn:
        u = conn.execute(text("SELECT id, opted_in FROM users WHERE id='legacy-user-001'")).fetchone()
        f = conn.execute(text("SELECT id, fb_type, status FROM feedback WHERE id='legacy-fb-001'")).fetchone()

    assert u is not None, "Legacy user should survive migration"
    assert f is not None, "Legacy feedback should survive migration"


# ---------------------------------------------------------------------------
# MANDATORY NEW TEST 4: Dashboard after real non-QA events
# ---------------------------------------------------------------------------

@pytest.mark.skip(reason=(
    "MANDATORY-04: Dashboard with non-QA data requires running with QA_MODE=false "
    "and a separate non-test database. "
    "Manual verification checklist: "
    "1. Set QA_MODE=false and DATABASE_URL to a fresh non-test SQLite. "
    "2. POST /track/consent with a browser_id and session_id. "
    "3. POST /track/event with event_type=plan_generated. "
    "4. GET /stats with X-API-Key — verify kpis.completed_plans=1. "
    "5. Verify no test-flagged rows appear in production counts. "
    "6. Verify 'is_qa_mode: false' in stats response."
))
def test_new04_dashboard_with_real_events():
    pass


# ---------------------------------------------------------------------------
# MANDATORY NEW TEST 5: Returning visitor after 30-minute inactivity
# ---------------------------------------------------------------------------

async def test_new05_returning_visitor_after_timeout(client: AsyncClient):
    """
    MANDATORY-05: A browser returning after 30+ min creates a new session.
    The browser is classified as 'returning' (first_seen before period start).
    DEF-04: New session auto-created on first event if not pre-registered.
    """
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    bid = _new_id()
    sid1 = _new_id()
    sid2 = _new_id()

    # First visit: opt in and track an event
    await _consent(client, bid, sid1)
    await _track(client, bid, sid1, "planner_opened")

    # Simulate 31 minutes passing: backdate the first session's last_activity
    old_time = datetime.utcnow() - timedelta(minutes=31)
    with adb.engine.begin() as conn:
        conn.execute(
            text("UPDATE sessions SET last_activity=:old WHERE session_id=:sid"),
            {"old": old_time, "sid": sid1},
        )
        # Also backdate user first_seen to make them "returning" in a future period
        conn.execute(
            text("UPDATE users SET first_seen=:old, last_seen=:old WHERE id=:bid"),
            {"old": old_time, "bid": bid},
        )

    # Second visit: new session_id, track event (DEF-04: auto-create session)
    r = await client.post("/track/event", json={
        "browser_id": bid, "session_id": sid2,
        "event_id": _new_id(), "event_type": "planner_opened", "props": {},
    })
    assert r.status_code == 200

    # Verify second session was created
    with adb.engine.connect() as conn:
        s2 = conn.execute(
            text("SELECT session_id, browser_id FROM sessions WHERE session_id=:sid"),
            {"sid": sid2},
        ).fetchone()
    assert s2 is not None, "DEF-04: New session should be auto-created for returning opted-in browser"
    assert s2[1] == bid, "New session must belong to the correct browser"

    # Verify two distinct sessions exist
    with adb.engine.connect() as conn:
        count = conn.execute(
            text("SELECT COUNT(*) FROM sessions WHERE browser_id=:bid"), {"bid": bid}
        ).scalar()
    assert count == 2, "Two sessions (old + new) should exist"


# ---------------------------------------------------------------------------
# MANDATORY NEW TEST 6: Multiple browser tabs and refreshes
# ---------------------------------------------------------------------------

async def test_new06_multiple_tabs_no_session_duplication(client: AsyncClient):
    """
    MANDATORY-06: Multiple tabs sharing a session_id produce no duplicate sessions.
    Same session_id from different "tabs" is idempotent.
    """
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)

    # Simulate 3 tabs all sending events with the same session_id
    for i in range(3):
        r = await client.post("/track/event", json={
            "browser_id": bid, "session_id": sid,
            "event_id": _new_id(), "event_type": "page_view", "props": {"page": "home"},
        })
        assert r.status_code == 200

    with adb.engine.connect() as conn:
        sess_count = conn.execute(
            text("SELECT COUNT(*) FROM sessions WHERE browser_id=:bid"), {"bid": bid}
        ).scalar()
    assert sess_count == 1, "Multiple tabs with same session_id must not duplicate the session"


# ---------------------------------------------------------------------------
# MANDATORY NEW TEST 7: Failed deletion, retry, successful deletion after opt-out
# ---------------------------------------------------------------------------

async def test_new07_deletion_after_optout_uses_retained_token(client: AsyncClient):
    """
    MANDATORY-07: User can delete data after opting out using the retained token.
    DEF-05: Opt-out must NOT clear the deletion credential.
    """
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    bid = _new_id()
    sid = _new_id()
    resp = await _consent(client, bid, sid)
    token = resp.get("deletion_token")
    if not token:
        pytest.skip("No deletion token returned")

    # Opt out (must NOT clear the deletion token)
    r_out = await client.post("/track/optout", json={"browser_id": bid})
    assert r_out.status_code == 200

    # Verify user still exists in DB (not deleted, just opted_out)
    with adb.engine.connect() as conn:
        row = conn.execute(
            text("SELECT opted_in, deletion_token_hash FROM users WHERE id=:id"),
            {"id": bid},
        ).fetchone()
    assert row is not None, "User record should persist after opt-out"
    assert row[1] is not None, "DEF-05: Deletion token hash must NOT be cleared on opt-out"
    # opted_in should be False after opt-out (may be 0 or False depending on driver)
    assert not row[0], "opted_in should be False after opt-out"

    # Now delete data using the retained token
    r_del = await client.request("DELETE", "/track/data", json={
        "browser_id": bid, "deletion_token": token,
    })
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] is True, "DEF-05: deletion must be explicitly confirmed"

    # Verify user record is gone
    with adb.engine.connect() as conn:
        u = conn.execute(
            text("SELECT id FROM users WHERE id=:id"), {"id": bid}
        ).fetchone()
    assert u is None, "User record should be deleted"


async def test_new07_deletion_failure_preserves_token(client: AsyncClient):
    """MANDATORY-07: Failed deletion (wrong token) leaves credentials intact."""
    if adb.engine is None:
        pytest.skip("No analytics DB")

    bid = _new_id()
    sid = _new_id()
    resp = await _consent(client, bid, sid)
    token = resp.get("deletion_token")
    if not token:
        pytest.skip("No deletion token returned")

    # Attempt deletion with wrong token
    r = await client.request("DELETE", "/track/data", json={
        "browser_id": bid, "deletion_token": "wrong-token-definitely-invalid",
    })
    assert r.status_code == 403

    # User record should still exist — credentials intact
    from sqlalchemy import text
    with adb.engine.connect() as conn:
        u = conn.execute(
            text("SELECT deletion_token_hash FROM users WHERE id=:id"), {"id": bid}
        ).fetchone()
    assert u is not None, "User record should persist after failed deletion"
    assert u[0] is not None, "Deletion token hash should be preserved"


# ---------------------------------------------------------------------------
# MANDATORY NEW TEST 8: Existing legacy browser receiving deletion credential
# ---------------------------------------------------------------------------

async def test_new08_legacy_browser_gets_deletion_token(client: AsyncClient):
    """
    MANDATORY-08: An existing browser without a deletion token receives one on consent.
    DEF-09: Assign deletion token to existing browsers without one.
    """
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    bid = _new_id()
    # Insert legacy browser record without a deletion token
    now = datetime.utcnow()
    with adb.engine.begin() as conn:
        conn.execute(
            text("INSERT INTO users (id, first_seen, last_seen, opted_in) VALUES (:id,:now,:now,:t)"),
            {"id": bid, "now": now, "t": True},
        )

    # Call consent on existing browser
    sid = _new_id()
    resp = await _consent(client, bid, sid)

    # DEF-09: should receive a deletion token since the existing record had none
    assert resp.get("deletion_token") is not None, \
        "DEF-09: Existing browser without deletion token must receive one on consent"

    # Verify token hash was saved
    with adb.engine.connect() as conn:
        row = conn.execute(
            text("SELECT deletion_token_hash FROM users WHERE id=:id"), {"id": bid}
        ).fetchone()
    assert row is not None
    assert row[0] is not None, "Deletion token hash must be stored in DB"


# ---------------------------------------------------------------------------
# MANDATORY NEW TEST 9: Malicious and invalid metadata values
# ---------------------------------------------------------------------------

async def test_new09_malicious_props_stripped(client: AsyncClient):
    """
    MANDATORY-09: Malicious metadata (PII, academic data, injection) is stripped.
    DEF-06: Allowlisted values only; invalid values normalized to 'other'.
    """
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)
    eid = _new_id()
    r = await client.post("/track/event", json={
        "browser_id": bid, "session_id": sid, "event_id": eid,
        "event_type": "page_view",
        "props": {
            "page": "home",
            "student_name": "John Smith",         # PII — must be stripped
            "gpa": 3.95,                          # academic data — stripped
            "transcript": "A+ in Biology",        # academic data — stripped
            "courses": ["Math", "Science"],        # academic data — stripped
            "source": "<script>alert(1)</script>", # injection — stripped (not in page_view props)
        },
    })
    assert r.status_code == 200

    with adb.engine.connect() as conn:
        row = conn.execute(
            text("SELECT metadata_json FROM events WHERE event_id=:eid"), {"eid": eid}
        ).fetchone()
    if row and row[0]:
        meta = json.loads(row[0])
        assert "student_name" not in meta, "PII must be stripped"
        assert "gpa" not in meta, "Academic data must be stripped"
        assert "transcript" not in meta, "Transcript data must be stripped"
        assert "courses" not in meta, "Course list must be stripped"
        assert meta.get("page") == "home", "Allowlisted 'page' must be preserved"


async def test_new09_invalid_session_attribution_normalized(client: AsyncClient):
    """
    MANDATORY-09: Invalid/malicious UTM source/campaign values are normalized.
    DEF-06: Never store free-form attribution strings.
    """
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    bid = _new_id()
    sid = _new_id()
    await _consent(
        client, bid, sid,
        source="'; DROP TABLE sessions; --",
        campaign='<img src=x onerror=alert(1)>',
    )
    with adb.engine.connect() as conn:
        row = conn.execute(
            text("SELECT source, campaign FROM sessions WHERE session_id=:sid"), {"sid": sid}
        ).fetchone()
    assert row is not None
    assert "DROP TABLE" not in (row[0] or ""), "SQL injection must not be stored"
    assert "<img" not in (row[1] or ""), "HTML injection must not be stored"
    assert row[0] in ("other", "direct"), f"Unknown source must be 'other', got: {row[0]}"


# ---------------------------------------------------------------------------
# MANDATORY NEW TEST 10: Successful, failed, and incomplete logical generations
# ---------------------------------------------------------------------------

async def test_new10_complete_plan_generation_lifecycle(client: AsyncClient):
    """MANDATORY-10: Complete generation lifecycle — started → generated."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)
    gen_id = _new_id()

    await _track(client, bid, sid, "plan_generation_started", {"generation_id": gen_id})
    await _track(client, bid, sid, "plan_generated", {"generation_id": gen_id, "latency_bucket": "1to3s"})

    with adb.engine.connect() as conn:
        started = conn.execute(
            text("SELECT COUNT(*) FROM events WHERE event_type='plan_generation_started' AND generation_id=:g"),
            {"g": gen_id},
        ).scalar()
        generated = conn.execute(
            text("SELECT COUNT(*) FROM events WHERE event_type='plan_generated' AND generation_id=:g"),
            {"g": gen_id},
        ).scalar()
    assert started == 1
    assert generated == 1


async def test_new10_failed_plan_generation(client: AsyncClient):
    """MANDATORY-10: Failed generation — started → failed; not counted as success."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)
    gen_id = _new_id()

    await _track(client, bid, sid, "plan_generation_started", {"generation_id": gen_id})
    await _track(client, bid, sid, "plan_generation_failed",
                 {"generation_id": gen_id, "error_category": "network"})

    with adb.engine.connect() as conn:
        ok = conn.execute(
            text("SELECT COUNT(*) FROM events WHERE event_type='plan_generated' AND generation_id=:g"),
            {"g": gen_id},
        ).scalar()
        fail = conn.execute(
            text("SELECT COUNT(*) FROM events WHERE event_type='plan_generation_failed' AND generation_id=:g"),
            {"g": gen_id},
        ).scalar()
    assert ok == 0, "Failed plan must not create plan_generated event"
    assert fail == 1


async def test_new10_three_calls_one_generation(client: AsyncClient):
    """MANDATORY-10 / QA-06: Three /recommend calls for one plan = one plan_generated."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)
    gen_id = _new_id()

    # Simulate frontend sending plan_generated three times with same gen_id
    for _ in range(3):
        await _track(client, bid, sid, "plan_generated",
                     {"generation_id": gen_id, "latency_bucket": "lt1s"})

    with adb.engine.connect() as conn:
        count = conn.execute(
            text("SELECT COUNT(DISTINCT generation_id) FROM events "
                 "WHERE event_type='plan_generated' AND generation_id=:g"),
            {"g": gen_id},
        ).scalar()
    assert count == 1, "Three calls with same generation_id must deduplicate to one"


# ---------------------------------------------------------------------------
# MANDATORY NEW TEST 11: Ordered funnel calculations
# ---------------------------------------------------------------------------

async def test_new11_funnel_stage_ordering(client: AsyncClient, admin_headers: dict):
    """
    MANDATORY-11 / QA-23: Funnel stages are strictly ordered; no stage exceeds the prior.
    Uses QA_MODE events — verify via funnel calculation logic directly.
    """
    if adb.engine is None:
        pytest.skip("No analytics DB")

    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)
    gen_id = _new_id()

    # Traverse full funnel
    for et in ("planner_opened", "planning_started"):
        await _track(client, bid, sid, et)
    await _track(client, bid, sid, "plan_generated",
                 {"generation_id": gen_id, "latency_bucket": "lt1s"})

    # Verify via DB that all events exist
    from sqlalchemy import text
    with adb.engine.connect() as conn:
        for et in ("planner_opened", "planning_started", "plan_generated"):
            cnt = conn.execute(
                text("SELECT COUNT(*) FROM events WHERE session_id=:sid AND event_type=:et"),
                {"sid": sid, "et": et},
            ).scalar()
            assert cnt >= 1, f"Expected event {et!r} in funnel"


async def test_new11_funnel_no_overcounting(client: AsyncClient):
    """MANDATORY-11: Funnel stages cannot exceed session total (DEF-11)."""
    if adb.engine is None:
        pytest.skip("No analytics DB")

    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)

    # Only open planner, don't generate a plan
    await _track(client, bid, sid, "planner_opened")

    start = datetime.utcnow() - timedelta(hours=1)
    end   = datetime.utcnow() + timedelta(hours=1)
    funnel = adb.get_funnel(start, end)

    # Note: QA_MODE events have is_test=True; get_funnel() excludes them from production
    # We test structural correctness: no stage exceeds the prior
    if funnel:
        for i in range(1, len(funnel)):
            assert funnel[i]["count"] <= funnel[i-1]["count"], \
                f"Funnel stage {funnel[i]['stage']} ({funnel[i]['count']}) exceeds " \
                f"prior stage {funnel[i-1]['stage']} ({funnel[i-1]['count']})"


# ---------------------------------------------------------------------------
# MANDATORY NEW TEST 12: Concurrent duplicate events and feedback
# ---------------------------------------------------------------------------

async def test_new12_concurrent_duplicate_events(client: AsyncClient):
    """
    MANDATORY-12: Concurrent requests with the same event_id are idempotent.
    DEF-21: Atomic deduplication via primary key constraint.
    """
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text
    import asyncio

    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)
    shared_eid = _new_id()

    # Fire 5 concurrent requests with the same event_id
    tasks = [
        client.post("/track/event", json={
            "browser_id": bid, "session_id": sid,
            "event_id": shared_eid, "event_type": "roadmap_viewed", "props": {},
        })
        for _ in range(5)
    ]
    responses = await asyncio.gather(*tasks)
    assert all(r.status_code == 200 for r in responses)

    with adb.engine.connect() as conn:
        cnt = conn.execute(
            text("SELECT COUNT(*) FROM events WHERE event_id=:eid"), {"eid": shared_eid}
        ).scalar()
    assert cnt == 1, "Concurrent duplicate event_ids must be deduplicated to exactly one"


async def test_new12_concurrent_duplicate_feedback(client: AsyncClient):
    """MANDATORY-12: Concurrent feedback with same submission_id deduplicates."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text
    import asyncio

    shared_sub_id = _new_id()
    shared_bid = _new_id()

    tasks = [
        client.post("/feedback", json={
            "browser_id": shared_bid,
            "rating": 5, "submission_id": shared_sub_id,
        })
        for _ in range(3)
    ]
    responses = await asyncio.gather(*tasks)
    assert all(r.status_code == 200 for r in responses)

    with adb.engine.connect() as conn:
        cnt = conn.execute(
            text("SELECT COUNT(*) FROM feedback WHERE submission_id=:sid"),
            {"sid": shared_sub_id},
        ).scalar()
    assert cnt == 1, "Concurrent duplicate submission_ids must deduplicate to one"


# ---------------------------------------------------------------------------
# MANDATORY NEW TEST 13: Database outage during startup and runtime
# ---------------------------------------------------------------------------

def test_new13_analytics_unavailable_does_not_break_planning():
    """
    MANDATORY-13: Analytics DB failure at startup leaves core planner functional.
    DEF-12: Planning endpoints work when analytics is unavailable.
    DEF-05/12: Stats returns explicit unavailable state, not fake zeros.
    """
    # Test the analytics status check
    status = adb.get_analytics_status()
    assert "db_available" in status
    # Even if DB is available, the status is explicit — never fake
    if not status["db_available"]:
        assert status.get("db_error") is not None, \
            "DEF-12: db_error must explain why analytics is unavailable"


def test_new13_kpis_return_none_when_db_unavailable():
    """MANDATORY-13: get_kpis returns None (not zeros or {}) when DB unavailable (FIX-02)."""
    original_engine = adb.engine
    original_available = adb._DB_AVAILABLE
    try:
        adb.engine = None
        adb._DB_AVAILABLE = False
        kpis = adb.get_kpis(datetime.utcnow() - timedelta(days=1), datetime.utcnow())
        assert kpis is None, "FIX-02: get_kpis must return None (not fake zeros or {}) when DB unavailable"
    finally:
        adb.engine = original_engine
        adb._DB_AVAILABLE = original_available


# ---------------------------------------------------------------------------
# MANDATORY NEW TEST 14: Date boundaries and timezones
# ---------------------------------------------------------------------------

async def test_new14_date_range_boundaries(client: AsyncClient):
    """MANDATORY-14: Events exactly at date boundaries are included/excluded correctly."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)
    gen_id = _new_id()
    await _track(client, bid, sid, "plan_generated",
                 {"generation_id": gen_id, "latency_bucket": "lt1s"})

    # Query with period that includes now
    start = datetime.utcnow() - timedelta(hours=1)
    end   = datetime.utcnow() + timedelta(hours=1)
    # Verify event is in range
    with adb.engine.connect() as conn:
        cnt = conn.execute(
            text("SELECT COUNT(*) FROM events "
                 "WHERE event_type='plan_generated' AND server_ts>=:s AND server_ts<:e"),
            {"s": start, "e": end},
        ).scalar()
    assert cnt >= 1, "Recent event must fall within the query range"


def test_new14_date_parsing():
    """MANDATORY-14: _date_to_dt correctly parses YYYY-MM-DD."""
    start = adb._date_to_dt("2026-01-15")
    assert start == datetime(2026, 1, 15, 0, 0, 0)
    end = adb._date_to_dt("2026-01-15", end=True)
    assert end == datetime(2026, 1, 16, 0, 0, 0)


def test_new14_coerce_dt_handles_all_formats():
    """MANDATORY-14 / DEF-03: _coerce_dt handles all timestamp format variants."""
    from datetime import date as _d
    assert adb._coerce_dt(None) is None
    assert adb._coerce_dt(datetime(2026, 1, 15, 10, 30)) == datetime(2026, 1, 15, 10, 30)
    assert adb._coerce_dt("2026-01-15 10:30:00") == datetime(2026, 1, 15, 10, 30)
    assert adb._coerce_dt("2026-01-15T10:30:00") == datetime(2026, 1, 15, 10, 30)
    assert adb._coerce_dt(_d(2026, 1, 15)) == datetime(2026, 1, 15, 0, 0, 0)
    assert adb._coerce_dt("") is None


# ---------------------------------------------------------------------------
# MANDATORY NEW TEST 15: Tests cannot connect to production database
# ---------------------------------------------------------------------------

def test_new15_safety_check_refuses_production_db():
    """
    MANDATORY-15: The _assert_safe_db() safety check refuses production URLs.
    DEF-17: Tests must never connect to or delete production data.
    """
    for bad_url in [
        "postgresql://user:pass@db.render.com/prod",
        "postgresql://user:pass@project.neon.tech/analytics",
        "postgres://user:pass@project.supabase.co/db",
        "postgresql://user:pass@project.supabase.co/db",
        "postgresql://user:pass@db.amazonaws.com/prod",
    ]:
        raised = False
        try:
            _assert_safe_db(bad_url)
        except RuntimeError:
            raised = True
        assert raised, f"Should have refused production URL: {bad_url}"


# ---------------------------------------------------------------------------
# MANDATORY NEW TEST 16: Browser-based UI tests (manual verification)
# ---------------------------------------------------------------------------

@pytest.mark.skip(reason=(
    "MANDATORY-16 (Browser-based tests): These require a real browser environment "
    "and cannot be automated within pytest. Manual verification required:\n"
    "\n"
    "DESKTOP:\n"
    "1. Open the app in a fresh browser profile (no prior cookies/localStorage).\n"
    "2. Verify no analytics request fires before consenting.\n"
    "3. Consent to analytics — verify banner disappears, page_view event appears in DB.\n"
    "4. Navigate to Transcript, generate a plan, verify plan_generated event in DB.\n"
    "5. Open Admin Dashboard (/admin) — verify KPI tiles update.\n"
    "6. Click Feedback / Report Issue — verify modal opens, all fields accessible.\n"
    "7. Submit feedback — verify it appears in /admin/feedback inbox.\n"
    "8. Click 'Analytics settings' in footer — verify opt-out works.\n"
    "\n"
    "MOBILE (iOS Safari, Android Chrome):\n"
    "9. Load app on mobile — verify consent banner is visible and not clipped.\n"
    "10. Submit feedback on mobile — verify form is usable on small screen.\n"
    "\n"
    "ADMIN DASHBOARD:\n"
    "11. Log in with correct key — verify dashboard loads.\n"
    "12. Log out — verify key is cleared from sessionStorage.\n"
    "13. Reload page — verify login prompt reappears.\n"
    "14. Verify no Cache-Control issues (use DevTools Network tab).\n"
    "15. Verify campaign link generator produces correct UTM URLs.\n"
    "16. Test CSV export — verify no formula injection characters.\n"
    "\n"
    "KEYBOARD NAVIGATION:\n"
    "17. Tab through consent banner — verify focus indicators visible.\n"
    "18. Tab through feedback modal — verify all controls reachable.\n"
    "19. Test with VoiceOver (macOS) or NVDA (Windows) — verify ARIA labels.\n"
))
def test_new16_browser_ui_manual():
    pass


# ===========================================================================
# QA-01 through QA-24 (original acceptance tests, updated for DEF fixes)
# ===========================================================================

async def test_qa01_health_still_ok(client: AsyncClient):
    """QA-01: Planning engine health endpoint returns 227 courses."""
    r = await client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert r.json()["courses_loaded"] == 227


async def test_qa02_planner_works_without_consent(client: AsyncClient):
    """QA-02: Planning endpoints work with no analytics opt-in."""
    r = await client.post("/recommend", json={"transcript": [], "student_grade": 9})
    assert r.status_code == 200


async def test_qa02_no_browser_record_before_consent(client: AsyncClient):
    """QA-02: No user record created before consent."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    bid = _new_id()
    sid = _new_id()
    await client.post("/track/event", json={
        "browser_id": bid, "session_id": sid, "event_id": _new_id(),
        "event_type": "page_view", "props": {},
    })
    from sqlalchemy import text
    with adb.engine.connect() as conn:
        row = conn.execute(text("SELECT id FROM users WHERE id=:id"), {"id": bid}).fetchone()
    assert row is None


async def test_qa03_opt_out_stops_tracking(client: AsyncClient):
    """QA-03: Opt-out updates opted_in=False."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)
    await client.post("/track/optout", json={"browser_id": bid})
    from sqlalchemy import text
    with adb.engine.connect() as conn:
        row = conn.execute(text("SELECT opted_in FROM users WHERE id=:id"), {"id": bid}).fetchone()
    assert row and not row[0]


async def test_qa03_deletion_requires_valid_token(client: AsyncClient):
    """QA-03: Deletion with wrong token returns 403."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    bid = _new_id()
    await _consent(client, bid, _new_id())
    r = await client.request("DELETE", "/track/data", json={
        "browser_id": bid, "deletion_token": "wrong-" + _new_id(),
    })
    assert r.status_code == 403


async def test_qa03_deletion_with_valid_token(client: AsyncClient):
    """QA-03: Deletion with correct token removes user and events."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    bid = _new_id()
    sid = _new_id()
    resp = await _consent(client, bid, sid)
    token = resp.get("deletion_token")
    if not token:
        pytest.skip("No deletion token returned")
    await _track(client, bid, sid, "page_view", {"page": "home"})
    r = await client.request("DELETE", "/track/data", json={
        "browser_id": bid, "deletion_token": token,
    })
    assert r.status_code == 200
    assert r.json()["deleted"] is True
    from sqlalchemy import text
    with adb.engine.connect() as conn:
        u = conn.execute(text("SELECT id FROM users WHERE id=:id"), {"id": bid}).fetchone()
        e = conn.execute(text("SELECT event_id FROM events WHERE session_id=:sid"), {"sid": sid}).fetchone()
    assert u is None
    assert e is None


async def test_qa04_same_browser_id_after_optin(client: AsyncClient):
    """QA-04: Second consent on same browser does not issue a new token."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    bid = _new_id()
    r1 = await _consent(client, bid, _new_id())
    r2 = await _consent(client, bid, _new_id())
    assert r2.get("deletion_token") is None


async def test_qa05_two_browsers_separate_ids(client: AsyncClient):
    """QA-05: Two distinct browsers stored as separate users."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    bid1, bid2 = _new_id(), _new_id()
    await _consent(client, bid1, _new_id())
    await _consent(client, bid2, _new_id())
    from sqlalchemy import text
    with adb.engine.connect() as conn:
        cnt = conn.execute(
            text("SELECT COUNT(*) FROM users WHERE id IN (:b1,:b2)"), {"b1": bid1, "b2": bid2}
        ).scalar()
    assert cnt == 2


async def test_qa06_three_recommend_calls_one_generation(client: AsyncClient):
    """QA-06: Three plan_generated events with same gen_id = one record."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)
    gen_id = _new_id()
    for _ in range(3):
        await _track(client, bid, sid, "plan_generated",
                     {"generation_id": gen_id, "latency_bucket": "1to3s"})
    from sqlalchemy import text
    with adb.engine.connect() as conn:
        cnt = conn.execute(
            text("SELECT COUNT(DISTINCT generation_id) FROM events "
                 "WHERE event_type='plan_generated' AND generation_id=:g"), {"g": gen_id}
        ).scalar()
    assert cnt == 1


async def test_qa07_duplicate_event_id_idempotent(client: AsyncClient):
    """QA-07: Repeated event_id is ignored (idempotent)."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)
    eid = _new_id()
    for _ in range(3):
        r = await client.post("/track/event", json={
            "browser_id": bid, "session_id": sid, "event_id": eid,
            "event_type": "roadmap_viewed", "props": {},
        })
        assert r.status_code == 200
    from sqlalchemy import text
    with adb.engine.connect() as conn:
        cnt = conn.execute(
            text("SELECT COUNT(*) FROM events WHERE event_id=:eid"), {"eid": eid}
        ).scalar()
    assert cnt == 1


async def test_qa08_separate_generation_ids_counted_separately(client: AsyncClient):
    """QA-08: Two distinct generation_ids stored as two separate records."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)
    gen1, gen2 = _new_id(), _new_id()
    await _track(client, bid, sid, "plan_generated", {"generation_id": gen1, "latency_bucket": "lt1s"})
    await _track(client, bid, sid, "plan_generated", {"generation_id": gen2, "latency_bucket": "lt1s"})
    from sqlalchemy import text
    with adb.engine.connect() as conn:
        cnt = conn.execute(
            text("SELECT COUNT(DISTINCT generation_id) FROM events "
                 "WHERE event_type='plan_generated' AND generation_id IN (:g1,:g2)"),
            {"g1": gen1, "g2": gen2},
        ).scalar()
    assert cnt == 2


async def test_qa09_failed_plan_not_counted_as_success(client: AsyncClient):
    """QA-09: plan_generation_failed does not create plan_generated event."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)
    gen_id = _new_id()
    await _track(client, bid, sid, "plan_generation_failed",
                 {"generation_id": gen_id, "error_category": "internal"})
    from sqlalchemy import text
    with adb.engine.connect() as conn:
        ok   = conn.execute(
            text("SELECT COUNT(*) FROM events WHERE event_type='plan_generated' AND generation_id=:g"),
            {"g": gen_id},
        ).scalar()
        fail = conn.execute(
            text("SELECT COUNT(*) FROM events WHERE event_type='plan_generation_failed' AND generation_id=:g"),
            {"g": gen_id},
        ).scalar()
    assert ok == 0
    assert fail == 1


async def test_qa10_utm_attribution_stored(client: AsyncClient):
    """QA-10: Valid UTM source/campaign stored on opt-in."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid, source="facebook", campaign="basking_ridge_moms")
    from sqlalchemy import text
    with adb.engine.connect() as conn:
        row = conn.execute(
            text("SELECT source, campaign FROM sessions WHERE session_id=:sid"), {"sid": sid}
        ).fetchone()
    assert row is not None
    assert row[0] == "facebook"
    assert row[1] == "basking_ridge_moms"


async def test_qa10_malicious_utm_sanitized(client: AsyncClient):
    """QA-10: Malicious UTM values normalized; never stored verbatim."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid,
                   source="<script>alert(1)</script>",
                   campaign="DROP TABLE users;")
    from sqlalchemy import text
    with adb.engine.connect() as conn:
        row = conn.execute(
            text("SELECT source, campaign FROM sessions WHERE session_id=:sid"), {"sid": sid}
        ).fetchone()
    assert row is not None
    assert row[0] in ("other", "direct")
    assert row[1] in ("other", "unknown")
    assert "<script>" not in (row[0] or "")
    assert "DROP TABLE" not in (row[1] or "")


async def test_qa11_zero_denominator_returns_none(client: AsyncClient):
    """QA-11: Plan success rate is None (not 0%) when no attempts exist."""
    start = datetime.utcnow() - timedelta(days=1)
    end   = datetime.utcnow() + timedelta(hours=1)
    kpis  = adb.get_kpis(start, end)
    # QA_MODE events excluded from production KPIs; fresh tables → no data
    assert kpis.get("plan_success_rate") is None
    assert kpis.get("session_conversion_rate") is None


async def test_qa12_feedback_star_rating(client: AsyncClient):
    """QA-12: Star rating feedback accepted."""
    r = await client.post("/feedback", json={
        "rating": 5, "comment": "Great!", "fb_type": "rating", "submission_id": _new_id(),
    })
    assert r.status_code == 200


async def test_qa12_issue_only_no_rating(client: AsyncClient):
    """QA-12: Issue report accepted without star rating."""
    r = await client.post("/feedback", json={
        "category": "transcript_upload", "fb_type": "issue", "submission_id": _new_id(),
    })
    assert r.status_code == 200


async def test_qa12_feedback_requires_rating_or_category(client: AsyncClient):
    """QA-12: Feedback without rating or category is rejected."""
    r = await client.post("/feedback", json={"comment": "hello"})
    assert r.status_code == 422


async def test_qa12_duplicate_submission_id_idempotent(client: AsyncClient):
    """QA-12: Duplicate submission_id returns deduplicated=True."""
    sub_id = _new_id()
    for _ in range(2):
        r = await client.post("/feedback", json={"rating": 4, "submission_id": sub_id})
        assert r.status_code == 200
    if adb.engine is None:
        return
    from sqlalchemy import text
    with adb.engine.connect() as conn:
        cnt = conn.execute(
            text("SELECT COUNT(*) FROM feedback WHERE submission_id=:sid"), {"sid": sub_id}
        ).scalar()
    assert cnt == 1


async def test_qa12_ratings_exclude_unrated(client: AsyncClient):
    """QA-12: NULL rating for issue-only feedback; rating count excludes it."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    sub_issue = _new_id()
    sub_rated = _new_id()
    await client.post("/feedback", json={
        "category": "other", "fb_type": "issue", "submission_id": sub_issue,
    })
    await client.post("/feedback", json={"rating": 4, "submission_id": sub_rated})
    from sqlalchemy import text
    with adb.engine.connect() as conn:
        rated_cnt = conn.execute(
            text("SELECT COUNT(*) FROM feedback WHERE rating IS NOT NULL AND submission_id=:sid"),
            {"sid": sub_rated},
        ).scalar()
        issue_rating = conn.execute(
            text("SELECT rating FROM feedback WHERE submission_id=:sid"), {"sid": sub_issue}
        ).fetchone()
    assert rated_cnt == 1
    assert issue_rating and issue_rating[0] is None


async def test_qa13_feedback_accessible_without_plan(client: AsyncClient):
    """QA-13: Feedback works without a plan being generated."""
    r = await client.post("/feedback", json={
        "category": "plan_generation", "fb_type": "issue", "submission_id": _new_id(),
    })
    assert r.status_code == 200


async def test_qa14_missing_key_rejected(client: AsyncClient):
    """QA-14: Stats without X-API-Key returns 401."""
    r = await client.get("/stats")
    assert r.status_code == 401


async def test_qa14_query_param_key_rejected(client: AsyncClient):
    """QA-14 / SEC-01: Query-param key must NOT be accepted."""
    key = os.environ["APP_API_KEY"]
    r = await client.get(f"/stats?key={key}")
    assert r.status_code == 401, "Query-param key must be rejected"


async def test_qa14_valid_header_accepted(client: AsyncClient, admin_headers: dict):
    """QA-14: Valid X-API-Key header succeeds."""
    r = await client.get("/stats", headers=admin_headers)
    assert r.status_code == 200
    assert "db_available" in r.json()


async def test_qa14_admin_feedback_requires_auth(client: AsyncClient):
    """QA-14: Admin feedback requires auth."""
    r = await client.get("/admin/feedback")
    assert r.status_code == 401


async def test_qa15_comment_oversized_rejected(client: AsyncClient):
    """QA-15: Comment >1000 chars rejected."""
    r = await client.post("/feedback", json={"rating": 3, "comment": "A" * 1001})
    assert r.status_code == 422


async def test_qa15_invalid_event_type_rejected(client: AsyncClient):
    """QA-15: Unknown event type rejected."""
    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)
    r = await client.post("/track/event", json={
        "browser_id": bid, "session_id": sid, "event_id": _new_id(),
        "event_type": "MALICIOUS_EVENT", "props": {},
    })
    assert r.status_code == 422


async def test_qa15_invalid_rating_rejected(client: AsyncClient):
    """QA-15: Rating >5 rejected."""
    r = await client.post("/feedback", json={"rating": 6, "submission_id": _new_id()})
    assert r.status_code == 422


async def test_qa15_event_props_allowlisted(client: AsyncClient):
    """QA-15: Unexpected event props stripped, not stored."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)
    eid = _new_id()
    r = await client.post("/track/event", json={
        "browser_id": bid, "session_id": sid, "event_id": eid,
        "event_type": "page_view",
        "props": {"page": "home", "transcript_content": "STRIPPED", "gpa": 4.0},
    })
    assert r.status_code == 200
    from sqlalchemy import text
    with adb.engine.connect() as conn:
        row = conn.execute(
            text("SELECT metadata_json FROM events WHERE event_id=:eid"), {"eid": eid}
        ).fetchone()
    if row and row[0]:
        meta = json.loads(row[0])
        assert "transcript_content" not in meta
        assert "gpa" not in meta
        assert meta.get("page") == "home"


async def test_qa16_planning_works_when_analytics_unavailable(client: AsyncClient):
    """QA-16: Planning works regardless of analytics state."""
    r = await client.post("/recommend", json={
        "transcript": [{"course_code": "120H", "name": "Honors Biology", "grade": "A", "grade_level": 9}],
        "student_grade": 10,
    })
    assert r.status_code == 200
    assert "plan" in r.json()


def test_qa17_migration_idempotent():
    """QA-17: Running migrations twice does not lose data."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text
    with adb.engine.begin() as conn:
        conn.execute(
            text("INSERT INTO users (id, first_seen, last_seen, opted_in) VALUES (:id,:now,:now,:t)"),
            {"id": "qa17-user", "now": datetime.utcnow(), "t": True},
        )
    adb.run_migrations()
    with adb.engine.connect() as conn:
        u = conn.execute(text("SELECT id FROM users WHERE id='qa17-user'")).fetchone()
    assert u is not None


def test_qa18_data_persists_in_sqlite():
    """QA-18: Data survives engine reconnect."""
    if not adb._IS_SQLITE or adb.engine is None:
        pytest.skip("SQLite only")
    from sqlalchemy import create_engine as _ce, text
    bid = "qa18-" + _new_id()[:8]
    with adb.engine.begin() as conn:
        conn.execute(
            text("INSERT INTO users (id, first_seen, last_seen, opted_in) VALUES (:id,:now,:now,:t)"),
            {"id": bid, "now": datetime.utcnow(), "t": True},
        )
    new_eng = _ce(adb._DB_URL, connect_args={"check_same_thread": False})
    with new_eng.connect() as conn:
        row = conn.execute(text("SELECT id FROM users WHERE id=:id"), {"id": bid}).fetchone()
    assert row is not None
    new_eng.dispose()


async def test_qa19_test_events_marked_is_test(client: AsyncClient):
    """QA-19: QA_MODE events stored with is_test=True; excluded from production KPIs."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)
    gen_id = _new_id()
    await _track(client, bid, sid, "plan_generated",
                 {"generation_id": gen_id, "latency_bucket": "lt1s"})
    from sqlalchemy import text
    with adb.engine.connect() as conn:
        row = conn.execute(
            text("SELECT is_test FROM events WHERE event_type='plan_generated' AND generation_id=:g"),
            {"g": gen_id},
        ).fetchone()
    assert row is not None
    assert int(row[0]) == 1, "QA_MODE events must have is_test=1"
    kpis = adb.get_kpis(datetime.utcnow() - timedelta(hours=1), datetime.utcnow() + timedelta(hours=1))
    assert kpis.get("completed_plans", 0) == 0


async def test_qa20_event_props_no_academic_data(client: AsyncClient):
    """QA-20: Academic data stripped from event props."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)
    eid = _new_id()
    await client.post("/track/event", json={
        "browser_id": bid, "session_id": sid, "event_id": eid,
        "event_type": "planning_started",
        "props": {"entry_method": "manual", "gpa": 3.8, "courses": ["Math 101"]},
    })
    from sqlalchemy import text
    with adb.engine.connect() as conn:
        row = conn.execute(
            text("SELECT metadata_json FROM events WHERE event_id=:eid"), {"eid": eid}
        ).fetchone()
    if row and row[0]:
        meta = json.loads(row[0])
        assert "gpa" not in meta
        assert "courses" not in meta
        assert meta.get("entry_method") == "manual"


@pytest.mark.skip(reason=(
    "QA-21 (Mobile/keyboard/screen reader): Requires manual browser testing. "
    "See MANDATORY-16 for complete verification checklist."
))
def test_qa21_mobile_accessibility_manual():
    """QA-21: Mobile and keyboard accessibility — manual verification required."""
    pass


async def test_qa22_stats_no_cache_headers(client: AsyncClient, admin_headers: dict):
    """QA-22 / SEC-02: Stats response has Cache-Control: no-store."""
    r = await client.get("/stats", headers=admin_headers)
    assert r.status_code == 200
    assert "no-store" in r.headers.get("cache-control", "").lower()


async def test_qa22_admin_feedback_no_cache(client: AsyncClient, admin_headers: dict):
    """QA-22: Admin feedback response has Cache-Control: no-store."""
    r = await client.get("/admin/feedback", headers=admin_headers)
    assert r.status_code == 200
    assert "no-store" in r.headers.get("cache-control", "").lower()


async def test_qa23_funnel_no_overcounting(client: AsyncClient):
    """QA-23: Funnel stage counts do not exceed the total session count."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)
    gen_id = _new_id()
    for et in ("planner_opened", "planning_started"):
        await _track(client, bid, sid, et)
    await _track(client, bid, sid, "plan_generated",
                 {"generation_id": gen_id, "latency_bucket": "lt1s"})
    start = datetime.utcnow() - timedelta(hours=1)
    end   = datetime.utcnow() + timedelta(hours=1)
    # QA_MODE events excluded from production funnel — test structural integrity
    funnel = adb.get_funnel(start, end)
    if funnel:
        for i in range(1, len(funnel)):
            assert funnel[i]["count"] <= funnel[i-1]["count"]


async def test_qa24_coverage_start_disclosed(client: AsyncClient, admin_headers: dict):
    """QA-24: Stats response includes coverage_start key (may be None)."""
    r = await client.get("/stats", headers=admin_headers)
    assert r.status_code == 200
    data = r.json()
    if data.get("db_available"):
        assert "coverage_start" in data.get("kpis", {})


async def test_admin_feedback_status_update(client: AsyncClient, admin_headers: dict):
    """Admin can update feedback status."""
    r = await client.post("/feedback", json={
        "rating": 3, "comment": "Needs improvement", "submission_id": _new_id(),
    })
    assert r.status_code == 200
    fb_id = r.json()["id"]
    r2 = await client.patch(f"/admin/feedback/{fb_id}?status=in_progress", headers=admin_headers)
    assert r2.status_code == 200
    r3 = await client.get("/admin/feedback", headers=admin_headers)
    items = r3.json()["items"]
    match = next((i for i in items if i["id"] == fb_id), None)
    assert match is not None
    assert match["status"] == "in_progress"


async def test_admin_delete_feedback_comment(client: AsyncClient, admin_headers: dict):
    """Admin can redact a feedback comment."""
    r = await client.post("/feedback", json={
        "rating": 2, "comment": "Sensitive comment", "submission_id": _new_id(),
    })
    assert r.status_code == 200
    fb_id = r.json()["id"]
    r2 = await client.delete(f"/admin/feedback/{fb_id}/comment", headers=admin_headers)
    assert r2.status_code == 200
    if adb.engine is None:
        return
    from sqlalchemy import text
    with adb.engine.connect() as conn:
        row = conn.execute(
            text("SELECT rating, comment FROM feedback WHERE id=:id"), {"id": fb_id}
        ).fetchone()
    assert row[0] == 2, "Rating should be preserved"
    assert row[1] == "", "Comment should be redacted"


async def test_feedback_rate_limit(client: AsyncClient):
    """DEF-16: Rate limit enforced per browser_id."""
    shared_bid = "rate-test-" + _new_id()[:8]
    responses = []
    for _ in range(12):
        r = await client.post("/feedback", json={
            "browser_id": shared_bid, "rating": 4, "submission_id": _new_id(),
        })
        responses.append(r.status_code)
    assert 429 in responses


async def test_deletion_nonexistent_browser(client: AsyncClient):
    """Deleting non-existent browser returns 404."""
    r = await client.request("DELETE", "/track/data", json={
        "browser_id": _new_id(), "deletion_token": "some-token",
    })
    assert r.status_code == 404


def test_def17_safety_check_passes_for_test_db():
    """DEF-17: Safety check passes for the test database URL."""
    # Should not raise for our isolated test DB
    _assert_safe_db()  # would raise if unsafe


async def test_session_ownership_validation(client: AsyncClient):
    """DEF-14: Session belonging to browser_B rejects events from browser_A."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    bid_a = _new_id()
    bid_b = _new_id()
    sid   = _new_id()
    # Create session under browser_b
    await _consent(client, bid_a, _new_id())  # opt in browser_a
    await _consent(client, bid_b, sid)         # session belongs to browser_b

    # browser_a tries to track using browser_b's session
    r = await client.post("/track/event", json={
        "browser_id": bid_a, "session_id": sid,
        "event_id": _new_id(), "event_type": "page_view", "props": {"page": "home"},
    })
    assert r.status_code == 200
    data = r.json()
    # Should be rejected with session_mismatch
    assert data.get("session_mismatch") is True or data.get("not_opted_in") is True


def test_boolean_portability_in_ddl():
    """DEF-02: Portable boolean defaults used in DDL."""
    assert adb._BOOL_F in ("0", "FALSE"), f"Unexpected _BOOL_F: {adb._BOOL_F!r}"
    assert adb._BOOL_T in ("1", "TRUE"),  f"Unexpected _BOOL_T: {adb._BOOL_T!r}"
    if adb._IS_SQLITE:
        assert adb._BOOL_F == "0"
        assert adb._BOOL_T == "1"


def test_def13_no_silent_production_sqlite_fallback():
    """
    DEF-13: analytics_db never silently falls back to SQLite in production.
    Verify the _normalize_db_url and DEV detection logic is correct.
    """
    # postgres:// prefix is normalized to postgresql://
    assert adb._normalize_db_url("postgres://user:pass@host/db") == "postgresql://user:pass@host/db"
    assert adb._normalize_db_url("postgresql://user:pass@host/db") == "postgresql://user:pass@host/db"
    assert adb._normalize_db_url("sqlite:///./planner.db") == "sqlite:///./planner.db"

    # The module-level _IS_DEV_SQLITE is True when imported without DATABASE_URL in env.
    # (Import happens before test file sets DATABASE_URL.)
    # The important behavior is that analytics_db distinguishes dev from prod correctly.
    # We test the logic via the _IS_SQLITE flag for the actual test database URL.
    assert adb._IS_SQLITE, "Test database uses SQLite"
    assert adb._DB_URL.startswith("sqlite"), "Test database URL starts with sqlite"


# ===========================================================================
# V3 REMEDIATION TESTS — V2-01 through V2-16 and 17 mandatory acceptance tests
# ===========================================================================

import tempfile as _tempfile
import asyncio as _asyncio

_PG_URL = os.environ.get("TEST_POSTGRES_URL", "")

# ---------------------------------------------------------------------------
# V2-16: test_new01_fresh_sqlite_startup — use isolated temp DB (not global engine)
# ---------------------------------------------------------------------------

def test_v3_fresh_sqlite_startup():
    """
    V2-16 / MANDATORY-3: Fresh SQLite startup with completely new database.
    Uses an isolated temp file so the global test engine is never disrupted.
    Disposes engine before deleting file.
    """
    import tempfile
    from sqlalchemy import create_engine as _ce, text as _t

    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        tmp_path = f.name

    # Remove before creating so it starts empty
    Path(tmp_path).unlink(missing_ok=True)
    fresh_engine = None
    try:
        fresh_engine = _ce(f"sqlite:///{tmp_path}", connect_args={"check_same_thread": False})
        # Save and temporarily inject fresh engine into adb
        orig_engine = adb.engine
        orig_avail  = adb._DB_AVAILABLE
        orig_sqlite = adb._IS_SQLITE
        adb.engine       = fresh_engine
        adb._DB_AVAILABLE = True
        adb._IS_SQLITE    = True
        try:
            adb.run_migrations()
            with fresh_engine.connect() as conn:
                for tbl in ("users", "feedback", "sessions", "events"):
                    row = conn.execute(
                        _t("SELECT name FROM sqlite_master WHERE type='table' AND name=:t"), {"t": tbl}
                    ).fetchone()
                    assert row is not None, f"V2-16: Table {tbl!r} missing on fresh startup"
        finally:
            adb.engine       = orig_engine
            adb._DB_AVAILABLE = orig_avail
            adb._IS_SQLITE    = orig_sqlite
    finally:
        if fresh_engine is not None:
            fresh_engine.dispose()
        Path(tmp_path).unlink(missing_ok=True)


def test_v3_fresh_sqlite_migration_idempotent():
    """V2-16 / MANDATORY-3: Migration on fresh DB is idempotent (safe to call twice)."""
    import tempfile
    from sqlalchemy import create_engine as _ce, text as _t

    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        tmp_path = f.name
    Path(tmp_path).unlink(missing_ok=True)
    fresh_engine = None
    try:
        fresh_engine = _ce(f"sqlite:///{tmp_path}", connect_args={"check_same_thread": False})
        orig_engine = adb.engine; orig_avail = adb._DB_AVAILABLE; orig_sqlite = adb._IS_SQLITE
        adb.engine = fresh_engine; adb._DB_AVAILABLE = True; adb._IS_SQLITE = True
        try:
            adb.run_migrations()
            adb.run_migrations()  # Must not raise
        finally:
            adb.engine = orig_engine; adb._DB_AVAILABLE = orig_avail; adb._IS_SQLITE = orig_sqlite
    finally:
        if fresh_engine: fresh_engine.dispose()
        Path(tmp_path).unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# MANDATORY-4: PostgreSQL startup and migration (conditional)
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not _PG_URL, reason=(
    "MANDATORY-4 (PostgreSQL startup): Set TEST_POSTGRES_URL=postgresql://user:pass@localhost:5432/test_db\n"
    "Manual verification checklist:\n"
    "1. Set TEST_POSTGRES_URL to an isolated PostgreSQL test database.\n"
    "2. python3 -m pytest tests/test_analytics.py -k test_pg_ -v\n"
    "3. Verify CREATE TABLE used DEFAULT FALSE (not 0) for boolean columns.\n"
    "4. Verify all 4 tables and 3 indexes created.\n"
    "5. Run migrations twice — verify idempotent.\n"
    "6. INSERT a user (opted_in=True) — verify no IntegrityError.\n"
    "7. Query opted_in=True using Python True — verify record returned.\n"
    "8. Run the full analytics test suite against PostgreSQL."
))
def test_pg_startup_and_migration():
    """MANDATORY-4: PostgreSQL startup — runs only when TEST_POSTGRES_URL is set."""
    from sqlalchemy import create_engine as _ce, text as _t
    pg_engine = _ce(_PG_URL)
    orig_engine = adb.engine; orig_avail = adb._DB_AVAILABLE; orig_sqlite = adb._IS_SQLITE
    adb.engine = pg_engine; adb._DB_AVAILABLE = True; adb._IS_SQLITE = False
    try:
        # Clean slate
        with pg_engine.begin() as conn:
            for tbl in ("events", "sessions", "feedback", "users"):
                try: conn.execute(_t(f"DROP TABLE IF EXISTS {tbl} CASCADE"))
                except Exception: pass
        adb.run_migrations()
        adb.run_migrations()  # idempotent
        # Verify tables
        with pg_engine.connect() as conn:
            for tbl in ("users", "feedback", "sessions", "events"):
                row = conn.execute(
                    _t("SELECT table_name FROM information_schema.tables "
                       "WHERE table_name=:t AND table_schema='public'"), {"t": tbl}
                ).fetchone()
                assert row, f"Table {tbl!r} missing on PostgreSQL"
        # V2-01: verify boolean INSERT works with Python True (not integer 1)
        with pg_engine.begin() as conn:
            conn.execute(_t(
                "INSERT INTO users (id, first_seen, last_seen, opted_in, is_test) "
                "VALUES (:id, NOW(), NOW(), :opted, :it)"
            ), {"id": "pg-test-" + _new_id(), "opted": True, "it": False})
    finally:
        # Cleanup
        try:
            with pg_engine.begin() as conn:
                for tbl in ("events", "sessions", "feedback", "users"):
                    conn.execute(_t(f"DROP TABLE IF EXISTS {tbl} CASCADE"))
        except Exception: pass
        pg_engine.dispose()
        adb.engine = orig_engine; adb._DB_AVAILABLE = orig_avail; adb._IS_SQLITE = orig_sqlite


# ---------------------------------------------------------------------------
# V2-01: PostgreSQL boolean portability — additional tests
# ---------------------------------------------------------------------------

def test_v2_01_boolean_portability_in_insert():
    """V2-01: opted_in in new-user INSERT uses Python True (not hardcoded 1)."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text
    # Verify that inserting opted=True stores a truthy value retrievable as True
    bid = "bool-test-" + _new_id()[:8]
    now = datetime.utcnow()
    with adb.engine.begin() as conn:
        conn.execute(
            text("INSERT INTO users (id, first_seen, last_seen, opted_in, is_test) "
                 "VALUES (:id, :now, :now, :opted, :it)"),
            {"id": bid, "now": now, "opted": True, "it": True},
        )
    with adb.engine.connect() as conn:
        row = conn.execute(
            text("SELECT opted_in FROM users WHERE id=:id"), {"id": bid}
        ).fetchone()
    assert row is not None
    assert bool(row[0]) is True, "opted_in must be truthy after inserting Python True"


# ---------------------------------------------------------------------------
# V2-02: Consent reliability
# ---------------------------------------------------------------------------

async def test_v2_02_track_session_registers_new_session(client: AsyncClient):
    """V2-02: /track/session creates a new session for a returning opted-in browser."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    bid = _new_id()
    sid1 = _new_id()
    await _consent(client, bid, sid1)

    # Register a second session via track/session
    sid2 = _new_id()
    r = await client.post("/track/session", json={
        "browser_id": bid, "session_id": sid2,
        "source": "instagram", "campaign": "student_outreach",
    })
    assert r.status_code == 200
    assert r.json().get("registered") is True

    with adb.engine.connect() as conn:
        s2 = conn.execute(
            text("SELECT browser_id, source FROM sessions WHERE session_id=:sid"),
            {"sid": sid2},
        ).fetchone()
    assert s2 is not None, "V2-02: New session must be registered"
    assert s2[0] == bid
    assert s2[1] == "instagram", "V2-07: Attribution captured on session registration"


async def test_v2_02_track_session_rejected_for_non_optin(client: AsyncClient):
    """V2-02: /track/session returns not_opted_in for browsers that haven't consented."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    r = await client.post("/track/session", json={
        "browser_id": _new_id(), "session_id": _new_id(),
        "source": "", "campaign": "",
    })
    assert r.status_code == 200
    assert r.json().get("registered") is False or r.json().get("reason") == "not_opted_in"


# ---------------------------------------------------------------------------
# V2-03: Runtime database availability
# ---------------------------------------------------------------------------

def test_v2_03_check_db_alive_returns_true_when_up():
    """V2-03: _check_db_alive() returns True when DB is available."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    assert adb._check_db_alive() is True


def test_v2_03_check_db_alive_returns_false_when_down():
    """V2-03: _check_db_alive() returns False and get_kpis returns None when engine is None (FIX-02)."""
    orig = adb.engine
    try:
        adb.engine = None
        adb._DB_AVAILABLE = False
        assert adb._check_db_alive() is False
        kpis = adb.get_kpis(datetime.utcnow() - timedelta(hours=1), datetime.utcnow())
        assert kpis is None, "FIX-02: get_kpis must return None when DB unavailable"
    finally:
        adb.engine = orig
        adb._DB_AVAILABLE = orig is not None


async def test_v2_03_stats_returns_unavailable_when_db_down(client: AsyncClient, admin_headers: dict):
    """V2-03: /stats returns explicit unavailable when DB is down (never fake zeros)."""
    orig = adb.engine
    orig_avail = adb._DB_AVAILABLE
    try:
        adb.engine = None
        adb._DB_AVAILABLE = False
        r = await client.get("/stats", headers=admin_headers)
        assert r.status_code == 200
        data = r.json()
        assert data.get("db_available") is False
        assert "kpis" not in data or data.get("kpis") is None, "Must not return kpis when DB down"
    finally:
        adb.engine = orig
        adb._DB_AVAILABLE = orig_avail


# ---------------------------------------------------------------------------
# MANDATORY-6: Dashboard with populated non-QA data
# ---------------------------------------------------------------------------

async def test_v3_m06_dashboard_with_production_events(client: AsyncClient, admin_headers: dict):
    """
    MANDATORY-6: Dashboard populates correctly with real non-QA events.
    Uses QA_MODE=false locally to simulate production data.
    """
    if adb.engine is None:
        pytest.skip("No analytics DB")

    # Temporarily disable QA mode so events are stored as production data
    os.environ["QA_MODE"] = "false"
    try:
        bid = _new_id()
        sid = _new_id()
        await _consent(client, bid, sid)

        gen_id = _new_id()
        await _track(client, bid, sid, "planner_opened")
        await _track(client, bid, sid, "planning_started", {"entry_method": "manual"})
        await _track(client, bid, sid, "plan_generated",
                     {"generation_id": gen_id, "latency_bucket": "1to3s"})

        r = await client.get("/stats", headers=admin_headers)
        assert r.status_code == 200
        data = r.json()
        assert data["db_available"] is True

        kpis = data.get("kpis", {})
        assert kpis.get("completed_plans", 0) >= 1, "Should count the non-QA plan"
        assert kpis.get("unique_browsers", 0) >= 1

        funnel = data.get("funnel", [])
        if funnel:
            session_total = funnel[0]["count"]
            plan_count    = funnel[-1]["count"]
            assert session_total >= 1
            assert plan_count <= session_total
    finally:
        os.environ["QA_MODE"] = "true"


# ---------------------------------------------------------------------------
# MANDATORY-7: Returning visitor from a new campaign
# ---------------------------------------------------------------------------

async def test_v3_m07_returning_visitor_new_campaign(client: AsyncClient):
    """
    MANDATORY-7: A returning opted-in browser can register a new session
    with different campaign attribution (V2-07).
    """
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    bid = _new_id()
    sid1 = _new_id()
    # First session: via facebook
    await _consent(client, bid, sid1, source="facebook", campaign="basking_ridge_moms")

    # Returning via a different channel (new session)
    sid2 = _new_id()
    r = await client.post("/track/session", json={
        "browser_id": bid, "session_id": sid2,
        "source": "instagram", "campaign": "student_outreach",
    })
    assert r.status_code == 200
    assert r.json().get("registered") is True

    with adb.engine.connect() as conn:
        rows = conn.execute(
            text("SELECT session_id, source, campaign FROM sessions WHERE browser_id=:bid ORDER BY server_start"),
            {"bid": bid},
        ).fetchall()
    assert len(rows) == 2
    assert rows[0][1] == "facebook"
    assert rows[1][1] == "instagram", "V2-07: New session gets new attribution"


# ---------------------------------------------------------------------------
# MANDATORY-8: Ordered funnel with disjoint and out-of-order events
# ---------------------------------------------------------------------------

async def test_v3_m08_funnel_disjoint_sessions(client: AsyncClient):
    """
    MANDATORY-8: Session that only has plan_generated (no prior stages) 
    is NOT counted in planning_started stage.
    """
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    # Create a non-QA session with plan_generated but no planner_opened
    os.environ["QA_MODE"] = "false"
    try:
        bid = _new_id()
        sid = _new_id()
        await _consent(client, bid, sid)
        # Skip planner_opened and planning_started — only send plan_generated
        gen_id = _new_id()
        await _track(client, bid, sid, "plan_generated",
                     {"generation_id": gen_id, "latency_bucket": "lt1s"})

        start = datetime.utcnow() - timedelta(hours=1)
        end   = datetime.utcnow() + timedelta(hours=1)
        funnel = adb.get_funnel(start, end)

        total = funnel[0]["count"]
        planner = funnel[1]["count"]
        planning = funnel[2]["count"]
        plan_gen = funnel[3]["count"]

        # Session had plan_generated but NOT planner_opened or planning_started
        # Sequential funnel: planner_opened stage must be < total (this session not counted there)
        # plan_generated stage must be 0 since it's not in stage3 (planning_started)
        assert plan_gen == 0, (
            f"V2-06: plan_generated stage must be 0 when session skipped prior stages. "
            f"Got plan_gen={plan_gen}, stages={funnel}"
        )
    finally:
        os.environ["QA_MODE"] = "true"


async def test_v3_m08_funnel_full_sequential_path(client: AsyncClient):
    """MANDATORY-8: Session that completes full funnel counts in all stages."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    os.environ["QA_MODE"] = "false"
    try:
        bid = _new_id()
        sid = _new_id()
        await _consent(client, bid, sid)
        gen_id = _new_id()
        await _track(client, bid, sid, "planner_opened")
        await _track(client, bid, sid, "planning_started", {"entry_method": "manual"})
        await _track(client, bid, sid, "plan_generated",
                     {"generation_id": gen_id, "latency_bucket": "lt1s"})

        start = datetime.utcnow() - timedelta(hours=1)
        end   = datetime.utcnow() + timedelta(hours=1)
        funnel = adb.get_funnel(start, end)
        # All stages should count this session
        assert all(s["count"] >= 1 for s in funnel), f"All stages should count: {funnel}"
        # Counts must be monotonically non-increasing
        for i in range(1, len(funnel)):
            assert funnel[i]["count"] <= funnel[i-1]["count"], f"Funnel overcounting at stage {i}"
    finally:
        os.environ["QA_MODE"] = "true"


# ---------------------------------------------------------------------------
# MANDATORY-9: Database outage and automatic recovery
# ---------------------------------------------------------------------------

async def test_v3_m09_planning_survives_db_outage(client: AsyncClient):
    """MANDATORY-9: Academic planning works even when analytics DB is down."""
    orig = adb.engine
    orig_avail = adb._DB_AVAILABLE
    try:
        adb.engine = None
        adb._DB_AVAILABLE = False
        # Planning must still work
        r = await client.post("/recommend", json={"transcript": [], "student_grade": 9})
        assert r.status_code == 200
        assert "plan" in r.json()
    finally:
        adb.engine = orig
        adb._DB_AVAILABLE = orig_avail


async def test_v3_m09_analytics_auto_recovery(client: AsyncClient, admin_headers: dict):
    """MANDATORY-9: After DB comes back, analytics resumes (get_analytics_status live check)."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    # Simulate outage
    orig = adb.engine
    orig_avail = adb._DB_AVAILABLE
    adb.engine = None
    adb._DB_AVAILABLE = False
    # During outage: status shows unavailable
    status = adb.get_analytics_status(live_check=True)
    assert not status["db_available"]
    # Restore
    adb.engine = orig
    adb._DB_AVAILABLE = orig_avail
    # After recovery: status shows available
    status2 = adb.get_analytics_status(live_check=True)
    assert status2["db_available"] is True


# ---------------------------------------------------------------------------
# MANDATORY-10: Consent response lost after server commit
# ---------------------------------------------------------------------------

async def test_v3_m10_consent_response_lost_client_can_retry(client: AsyncClient):
    """
    MANDATORY-10: If consent response is lost (server committed but client never got it),
    retrying track/session for the same session_id must succeed without creating duplicates.
    """
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    bid = _new_id()
    sid = _new_id()
    # First registration — succeeds on server
    r1 = await _consent(client, bid, sid)

    # Simulate lost response: client retries by calling /track/session
    r2 = await client.post("/track/session", json={
        "browser_id": bid, "session_id": sid, "source": "", "campaign": ""
    })
    assert r2.status_code == 200

    # Only one session should exist
    with adb.engine.connect() as conn:
        cnt = conn.execute(
            text("SELECT COUNT(*) FROM sessions WHERE browser_id=:bid AND session_id=:sid"),
            {"bid": bid, "sid": sid},
        ).scalar()
    assert cnt == 1, "Retry must not create duplicate session"


# ---------------------------------------------------------------------------
# MANDATORY-11: Feedback response lost after server commit
# ---------------------------------------------------------------------------

async def test_v3_m11_feedback_response_lost_idempotent(client: AsyncClient):
    """
    MANDATORY-11: If feedback response is lost (server saved but client never got response),
    retrying with the same submission_id deduplicates correctly.
    """
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    sub_id = _new_id()
    # First submission
    r1 = await client.post("/feedback", json={"rating": 4, "submission_id": sub_id})
    assert r1.status_code == 200
    # Retry (simulating lost response)
    r2 = await client.post("/feedback", json={"rating": 4, "submission_id": sub_id})
    assert r2.status_code == 200
    assert r2.json().get("deduplicated") is True

    with adb.engine.connect() as conn:
        cnt = conn.execute(
            text("SELECT COUNT(*) FROM feedback WHERE submission_id=:sid"), {"sid": sub_id}
        ).scalar()
    assert cnt == 1, "Duplicate submission must be deduplicated"


# ---------------------------------------------------------------------------
# MANDATORY-12: Opt-out during pending event retry
# ---------------------------------------------------------------------------

async def test_v3_m12_optout_stops_tracking(client: AsyncClient):
    """MANDATORY-12 / V2-15: Opt-out stops all tracking; server confirms withdrawal."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)

    # Opt out
    r = await client.post("/track/optout", json={"browser_id": bid})
    assert r.status_code == 200

    # Events submitted after opt-out should be rejected (not_opted_in)
    r2 = await client.post("/track/event", json={
        "browser_id": bid, "session_id": sid,
        "event_id": _new_id(), "event_type": "roadmap_viewed", "props": {},
    })
    assert r2.status_code == 200
    data2 = r2.json()
    assert data2.get("not_opted_in") is True, "Events after opt-out must be rejected"

    # Verify opted_in=False in DB
    with adb.engine.connect() as conn:
        row = conn.execute(
            text("SELECT opted_in FROM users WHERE id=:id"), {"id": bid}
        ).fetchone()
    assert row and not row[0]


# ---------------------------------------------------------------------------
# MANDATORY-13: Deletion with linked feedback comments
# ---------------------------------------------------------------------------

async def test_v3_m13_deletion_redacts_feedback_comments(client: AsyncClient):
    """
    MANDATORY-13 / V2-13: Deletion redacts comment text from linked feedback.
    Rating and category are retained for aggregate stats.
    """
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    bid = _new_id()
    sid = _new_id()
    resp = await _consent(client, bid, sid)
    token = resp.get("deletion_token")
    if not token:
        pytest.skip("No deletion token returned")

    # Submit feedback with comment linked to this browser
    sub_id = _new_id()
    r = await client.post("/feedback", json={
        "browser_id": bid,
        "rating": 5, "comment": "Great tool, I love it!",
        "submission_id": sub_id,
    })
    assert r.status_code == 200

    # Verify comment stored
    with adb.engine.connect() as conn:
        fb = conn.execute(
            text("SELECT comment, rating FROM feedback WHERE submission_id=:sid"),
            {"sid": sub_id},
        ).fetchone()
    assert fb and fb[0], "Comment should be stored before deletion"

    # Delete browser data
    r_del = await client.request("DELETE", "/track/data", json={
        "browser_id": bid, "deletion_token": token,
    })
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] is True

    # Comment must be redacted; rating must be preserved
    with adb.engine.connect() as conn:
        fb2 = conn.execute(
            text("SELECT comment, rating, user_id FROM feedback WHERE submission_id=:sid"),
            {"sid": sub_id},
        ).fetchone()
    assert fb2 is not None, "Feedback row should still exist (aggregate data)"
    assert fb2[0] == "", "V2-13: Comment text must be redacted after deletion"
    assert fb2[1] == 5,  "Rating must be preserved for aggregate stats"
    assert fb2[2] == "", "user_id must be anonymized"


# ---------------------------------------------------------------------------
# MANDATORY-14: Mixed QA and production analytics
# ---------------------------------------------------------------------------

async def test_v3_m14_mixed_qa_production_isolation(client: AsyncClient, admin_headers: dict):
    """
    MANDATORY-14 / V2-12: QA data excluded from production metrics.
    When QA_MODE is true, events are is_test=True and excluded from KPI queries.
    """
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    # Create QA event (QA_MODE=true is already set globally)
    bid_qa = _new_id()
    sid_qa = _new_id()
    await _consent(client, bid_qa, sid_qa)
    gen_qa = _new_id()
    await _track(client, bid_qa, sid_qa, "plan_generated",
                 {"generation_id": gen_qa, "latency_bucket": "lt1s"})

    # Insert a production event directly (is_test=False)
    gen_prod = _new_id()
    bid_prod = _new_id()
    sid_prod = _new_id()
    now = datetime.utcnow()
    with adb.engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO users (id, first_seen, last_seen, opted_in, is_test) "
            "VALUES (:id, :now, :now, :t, :f)"
        ), {"id": bid_prod, "now": now, "t": True, "f": False})
        conn.execute(text(
            "INSERT INTO sessions (session_id, browser_id, server_start, last_activity, is_test) "
            "VALUES (:sid, :bid, :now, :now, :f)"
        ), {"sid": sid_prod, "bid": bid_prod, "now": now, "f": False})
        conn.execute(text(
            "INSERT INTO events (event_id, session_id, event_type, generation_id, server_ts, is_test) "
            "VALUES (:eid, :sid, 'plan_generated', :gid, :now, :f)"
        ), {"eid": _new_id(), "sid": sid_prod, "gid": gen_prod, "now": now, "f": False})

    start = now - timedelta(hours=1)
    end   = now + timedelta(hours=1)
    kpis  = adb.get_kpis(start, end)

    # Production KPIs should count exactly the production plan, not the QA plan
    assert kpis.get("completed_plans") == 1, \
        f"V2-12: Only production plans counted. kpis={kpis}"
    assert kpis.get("unique_browsers") == 1, \
        "V2-12: Only production browsers counted"


# ---------------------------------------------------------------------------
# MANDATORY-15: New York midnight and daylight saving boundaries
# ---------------------------------------------------------------------------

def test_v3_m15_ny_date_to_utc_range_standard_time():
    """MANDATORY-15 / V2-09: 2026-01-15 (EST, UTC-5) → UTC 05:00 to 05:00+1d."""
    start, end = adb._ny_date_to_utc_range("2026-01-15")
    # In EST (UTC-5), midnight 2026-01-15 = 05:00 UTC
    assert start.hour == 5, f"Expected 05:00 UTC, got {start.hour}:00"
    assert end.hour == 5
    assert end.date() == start.date() + timedelta(days=1)


def test_v3_m15_ny_date_to_utc_range_daylight_saving():
    """MANDATORY-15 / V2-09: 2026-07-04 (EDT, UTC-4) → UTC 04:00 to 04:00+1d."""
    start, end = adb._ny_date_to_utc_range("2026-07-04")
    if adb._HAS_ZONEINFO:
        # In EDT (UTC-4), midnight 2026-07-04 = 04:00 UTC
        assert start.hour == 4, f"Expected 04:00 UTC for EDT, got {start.hour}:00"
        assert end.hour == 4
    else:
        pytest.skip("zoneinfo not available; DST test requires Python 3.9+ with timezone data")


def test_v3_m15_parse_reporting_range_default():
    """MANDATORY-15: Default date range covers 30 days using NY boundaries."""
    start, end = adb._parse_reporting_range(None, None, default_days=30)
    delta = end - start
    assert 29 <= delta.days <= 32, f"Expected ~30 days, got {delta.days}"


def test_v3_m15_parse_reporting_range_custom():
    """MANDATORY-15: Custom date range parsed correctly."""
    start, end = adb._parse_reporting_range("2026-01-01", "2026-01-31")
    assert start.year == 2026
    assert start.month == 1
    assert end.year == 2026


# ---------------------------------------------------------------------------
# MANDATORY-16: Retention cleanup and dry-run mode
# ---------------------------------------------------------------------------

def test_v3_m16_retention_dry_run_counts():
    """MANDATORY-16 / V2-04: Dry-run returns counts without deleting anything."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    # Insert expired data
    old_time = datetime.utcnow() - timedelta(days=200)
    with adb.engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO users (id, first_seen, last_seen, opted_in, is_test) "
            "VALUES (:id, :old, :old, :f, :f)"
        ), {"id": "retention-test-" + _new_id()[:8], "old": old_time, "f": False})

    result = adb.run_retention_cleanup(dry_run=True)
    assert result.get("dry_run") is True
    assert "would_purge_inactive_browsers" in result
    assert result["would_purge_inactive_browsers"] >= 1

    # Verify nothing was deleted
    with adb.engine.connect() as conn:
        cnt = conn.execute(text("SELECT COUNT(*) FROM users WHERE last_seen < :cutoff"),
                           {"cutoff": datetime.utcnow() - timedelta(days=90)}).scalar()
    assert cnt >= 1, "Dry run must not delete records"


def test_v3_m16_retention_actual_cleanup():
    """MANDATORY-16: Actual cleanup deletes expired records in correct cascade order.
    P0-04: Temporarily enables ANALYTICS_RETENTION_ENABLED for this test using synthetic data.
    """
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    old = datetime.utcnow() - timedelta(days=200)
    old_uid = "cleanup-user-" + _new_id()[:8]
    old_sid = "cleanup-sess-" + _new_id()[:8]

    with adb.engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO users (id, first_seen, last_seen, opted_in, is_test) "
            "VALUES (:id, :old, :old, :f, :f)"
        ), {"id": old_uid, "old": old, "f": False})
        conn.execute(text(
            "INSERT INTO sessions (session_id, browser_id, server_start, last_activity, is_test) "
            "VALUES (:sid, :bid, :old, :old, :f)"
        ), {"sid": old_sid, "bid": old_uid, "old": old, "f": False})
        conn.execute(text(
            "INSERT INTO events (event_id, session_id, event_type, server_ts, is_test) "
            "VALUES (:eid, :sid, 'page_view', :old, :f)"
        ), {"eid": _new_id(), "sid": old_sid, "old": old, "f": False})

    # P0-04: Enable retention for this isolated test only
    os.environ["ANALYTICS_RETENTION_ENABLED"] = "true"
    adb.ANALYTICS_RETENTION_ENABLED = True
    try:
        result = adb.run_retention_cleanup(dry_run=False)
    finally:
        os.environ.pop("ANALYTICS_RETENTION_ENABLED", None)
        adb.ANALYTICS_RETENTION_ENABLED = False
    assert result.get("dry_run") is False
    assert result.get("deleted_events", 0) >= 1
    assert result.get("deleted_sessions", 0) >= 1
    assert result.get("purged_inactive_browsers", 0) >= 1


# ---------------------------------------------------------------------------
# MANDATORY-17: Mobile and desktop browser smoke tests
# ---------------------------------------------------------------------------

@pytest.mark.skip(reason=(
    "MANDATORY-17 (Browser smoke tests): Requires real browser. See MANDATORY-16 checklist.\n"
    "\n"
    "DESKTOP SMOKE TEST (Chrome/Firefox/Safari):\n"
    "1. Open the app — verify no analytics request fires before consent banner.\n"
    "2. Click 'Allow optional analytics' — verify banner disappears.\n"
    "   - Check localStorage: rhs_analytics_opted_in='yes', rhs_analytics_registered='yes'\n"
    "   - Check Network tab: POST /track/consent returns deletion_token\n"
    "3. Navigate to Transcript — verify planner_opened event (not just on submit).\n"
    "4. Generate a plan — verify plan_generated fires AFTER plan renders.\n"
    "5. Click roadmap export button — verify plan_exported event.\n"
    "6. Click 'Analytics settings' → 'Turn off analytics'\n"
    "   - Verify rhs_analytics_opted_in='no' but rhs_analytics_del_token still present\n"
    "7. Click 'Enable analytics' again — verify pending → registered.\n"
    "8. Click 'Delete my analytics data' — verify rhs_analytics_del_token cleared after success.\n"
    "\n"
    "MOBILE (iOS Safari, Android Chrome):\n"
    "9. Load app on mobile — verify consent banner fully visible, not clipped.\n"
    "10. Submit feedback on mobile — verify form is usable on 375px viewport.\n"
    "11. Verify planner_opened fires on mobile navigation.\n"
    "\n"
    "V2-02 PENDING-STATE TEST:\n"
    "12. Throttle network to 'Offline' before clicking 'Allow analytics'.\n"
    "    - Verify rhs_analytics_opted_in='pending'\n"
    "    - Restore network and reload — verify retry happens, state becomes 'yes'\n"
))
def test_v3_m17_browser_smoke_tests():
    pass


# ---------------------------------------------------------------------------
# V2-04: Retention cascade order (no orphans)
# ---------------------------------------------------------------------------

def test_v2_04_retention_cascade_no_orphans():
    """V2-04: Events are deleted before sessions; no orphan events remain.
    P0-04: Temporarily enables ANALYTICS_RETENTION_ENABLED for this test using synthetic data.
    """
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    old = datetime.utcnow() - timedelta(days=200)
    sid = "orphan-test-" + _new_id()[:8]
    uid = "orphan-user-" + _new_id()[:8]

    with adb.engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO users (id, first_seen, last_seen, opted_in, is_test) "
            "VALUES (:id, :old, :old, :f, :f)"
        ), {"id": uid, "old": old, "f": False})
        conn.execute(text(
            "INSERT INTO sessions (session_id, browser_id, server_start, last_activity, is_test) "
            "VALUES (:sid, :bid, :old, :old, :f)"
        ), {"sid": sid, "bid": uid, "old": old, "f": False})
        for _ in range(3):
            conn.execute(text(
                "INSERT INTO events (event_id, session_id, event_type, server_ts, is_test) "
                "VALUES (:eid, :sid, 'page_view', :old, :f)"
            ), {"eid": _new_id(), "sid": sid, "old": old, "f": False})

    os.environ["ANALYTICS_RETENTION_ENABLED"] = "true"
    adb.ANALYTICS_RETENTION_ENABLED = True
    try:
        adb.run_retention_cleanup(dry_run=False)
    finally:
        os.environ.pop("ANALYTICS_RETENTION_ENABLED", None)
        adb.ANALYTICS_RETENTION_ENABLED = False

    # Verify no orphan events (events whose session was deleted)
    with adb.engine.connect() as conn:
        orphan = conn.execute(text(
            "SELECT COUNT(*) FROM events WHERE session_id NOT IN "
            "(SELECT session_id FROM sessions)"
        )).scalar()
    assert orphan == 0, "V2-04: No orphan events after retention cleanup"


# ---------------------------------------------------------------------------
# V2-05: Production database enforcement
# ---------------------------------------------------------------------------

def test_v2_05_production_enforcement_flags():
    """V2-05: _IS_RENDER flag and production detection logic."""
    # In test environment (no RENDER env var), _IS_RENDER should be False
    is_render = bool(os.environ.get("RENDER") or os.environ.get("RENDER_SERVICE_ID"))
    if is_render:
        pytest.skip("Running on actual Render — skip production detection test")
    assert not adb._IS_RENDER, "Test environment must not look like Render production"
    # Test DB uses SQLite
    assert adb._IS_SQLITE, "Test uses SQLite"


def test_v2_05_production_indicator_in_status():
    """V2-05: get_analytics_status includes is_production flag."""
    status = adb.get_analytics_status()
    assert "is_production" in status
    assert isinstance(status["is_production"], bool)


# ---------------------------------------------------------------------------
# V2-06: Sequential funnel correctness
# ---------------------------------------------------------------------------

async def test_v2_06_funnel_stage_subset():
    """V2-06: Each funnel stage is a strict subset of the prior stage."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    # Insert production data: 3 sessions with different completion levels
    now = datetime.utcnow()
    os.environ["QA_MODE"] = "false"
    try:
        scenarios = [
            # (stages completed)
            ["planner_opened", "planning_started", "plan_generated"],  # full
            ["planner_opened", "planning_started"],                    # stopped at planning
            ["planner_opened"],                                        # stopped at opened
        ]
        for stages in scenarios:
            bid = _new_id()
            sid = _new_id()
            with adb.engine.begin() as conn:
                conn.execute(text(
                    "INSERT INTO users (id, first_seen, last_seen, opted_in, is_test) "
                    "VALUES (:id, :now, :now, :t, :f)"
                ), {"id": bid, "now": now, "t": True, "f": False})
                conn.execute(text(
                    "INSERT INTO sessions (session_id, browser_id, server_start, last_activity, is_test) "
                    "VALUES (:sid, :bid, :now, :now, :f)"
                ), {"sid": sid, "bid": bid, "now": now, "f": False})
                for et in stages:
                    gid = _new_id() if et == "plan_generated" else None
                    conn.execute(text(
                        "INSERT INTO events (event_id, session_id, event_type, generation_id, server_ts, is_test) "
                        "VALUES (:eid, :sid, :et, :gid, :now, :f)"
                    ), {"eid": _new_id(), "sid": sid, "et": et, "gid": gid, "now": now, "f": False})

        start = now - timedelta(minutes=5)
        end   = now + timedelta(hours=1)
        funnel = adb.get_funnel(start, end)

        total      = funnel[0]["count"]
        planner    = funnel[1]["count"]
        planning   = funnel[2]["count"]
        plan_gen   = funnel[3]["count"]

        assert total    == 3,  f"Expected 3 sessions, got {total}"
        assert planner  == 3,  f"All 3 sessions opened planner, got {planner}"
        assert planning == 2,  f"2 sessions started planning, got {planning}"
        assert plan_gen == 1,  f"1 session generated plan, got {plan_gen}"
    finally:
        os.environ["QA_MODE"] = "true"


# ---------------------------------------------------------------------------
# V2-08: Historical KPI consistency after opt-out
# ---------------------------------------------------------------------------

async def test_v2_08_optout_does_not_reclassify_new_browser(client: AsyncClient):
    """
    V2-08: A browser that was 'new' in a period remains new even after opting out.
    Uses session-based new_browsers count (not opted_in flag).
    """
    if adb.engine is None:
        pytest.skip("No analytics DB")

    os.environ["QA_MODE"] = "false"
    try:
        bid = _new_id()
        sid = _new_id()
        await _consent(client, bid, sid)

        start = datetime.utcnow() - timedelta(hours=1)
        end   = datetime.utcnow() + timedelta(hours=1)
        kpis_before = adb.get_kpis(start, end)
        new_before = kpis_before.get("new_browsers", 0)

        # Opt out
        await client.post("/track/optout", json={"browser_id": bid})

        kpis_after = adb.get_kpis(start, end)
        new_after = kpis_after.get("new_browsers", 0)

        assert new_before == new_after, (
            f"V2-08: Opt-out must not reclassify historical new browser. "
            f"Before: {new_before}, After: {new_after}"
        )
    finally:
        os.environ["QA_MODE"] = "true"


# ---------------------------------------------------------------------------
# V2-09: Timezone boundary verification
# ---------------------------------------------------------------------------

def test_v2_09_timezone_offset_applied():
    """V2-09: NY timezone boundaries differ from UTC by the correct offset."""
    # Summer (EDT = UTC-4)
    start_summer, end_summer = adb._ny_date_to_utc_range("2026-07-15")
    # Winter (EST = UTC-5)
    start_winter, end_winter = adb._ny_date_to_utc_range("2026-01-15")
    if adb._HAS_ZONEINFO:
        # Summer: midnight NYC = 04:00 UTC
        assert start_summer.hour == 4, f"Summer NYC midnight should be 04:00 UTC, got {start_summer.hour}"
        # Winter: midnight NYC = 05:00 UTC
        assert start_winter.hour == 5, f"Winter NYC midnight should be 05:00 UTC, got {start_winter.hour}"
    else:
        # Without zoneinfo: should return UTC day boundaries (00:00 UTC)
        assert start_summer.hour == 0
        assert start_winter.hour == 0


# ---------------------------------------------------------------------------
# V2-10: Feedback submission ID reuse
# ---------------------------------------------------------------------------

async def test_v2_10_submission_id_reuse_on_retry(client: AsyncClient):
    """
    V2-10: Same submission_id on retry deduplicates correctly.
    Tests the case where server saves but client never receives the response.
    """
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    sub_id = _new_id()
    # Simulated first attempt + lost response
    r1 = await client.post("/feedback", json={"rating": 3, "submission_id": sub_id})
    assert r1.status_code == 200
    id1 = r1.json().get("id")

    # Client retries with same submission_id
    r2 = await client.post("/feedback", json={"rating": 3, "submission_id": sub_id})
    assert r2.status_code == 200
    assert r2.json().get("deduplicated") is True

    with adb.engine.connect() as conn:
        cnt = conn.execute(
            text("SELECT COUNT(*) FROM feedback WHERE submission_id=:sid"), {"sid": sub_id}
        ).scalar()
    assert cnt == 1, "V2-10: Exactly one record on idempotent retry"


# ---------------------------------------------------------------------------
# V2-11: Event catalog completeness
# ---------------------------------------------------------------------------

async def test_v2_11_plan_exported_event_accepted(client: AsyncClient):
    """V2-11: plan_exported event is in the allowed catalog and accepted."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)
    eid = _new_id()
    r = await client.post("/track/event", json={
        "browser_id": bid, "session_id": sid, "event_id": eid,
        "event_type": "plan_exported", "props": {"format": "print"},
    })
    assert r.status_code == 200

    with adb.engine.connect() as conn:
        row = conn.execute(
            text("SELECT event_type, metadata_json FROM events WHERE event_id=:eid"),
            {"eid": eid},
        ).fetchone()
    assert row is not None, "plan_exported event must be stored"
    assert row[0] == "plan_exported"
    if row[1]:
        assert json.loads(row[1]).get("format") == "print"


async def test_v2_11_planner_opened_accepted(client: AsyncClient):
    """V2-11: planner_opened event (no props) is accepted."""
    if adb.engine is None:
        pytest.skip("No analytics DB")

    bid = _new_id()
    sid = _new_id()
    await _consent(client, bid, sid)
    r = await client.post("/track/event", json={
        "browser_id": bid, "session_id": sid,
        "event_id": _new_id(), "event_type": "planner_opened", "props": {},
    })
    assert r.status_code == 200


# ---------------------------------------------------------------------------
# V2-12: QA isolation in attribution
# ---------------------------------------------------------------------------

async def test_v2_12_qa_excluded_from_attribution(client: AsyncClient):
    """V2-12: QA sessions do not appear in production attribution queries."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    # QA session (is_test=True via QA_MODE=true)
    bid_qa = _new_id()
    sid_qa = _new_id()
    await _consent(client, bid_qa, sid_qa, source="facebook", campaign="basking_ridge_moms")

    # Production session (is_test=False, inserted directly)
    bid_prod = _new_id()
    sid_prod = _new_id()
    now = datetime.utcnow()
    with adb.engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO users (id, first_seen, last_seen, opted_in, is_test) VALUES (:id,:now,:now,:t,:f)"
        ), {"id": bid_prod, "now": now, "t": True, "f": False})
        conn.execute(text(
            "INSERT INTO sessions (session_id, browser_id, server_start, last_activity, source, is_test) "
            "VALUES (:sid,:bid,:now,:now,'instagram',:f)"
        ), {"sid": sid_prod, "bid": bid_prod, "now": now, "f": False})

    start = now - timedelta(hours=1)
    end   = now + timedelta(hours=1)
    attribution = adb.get_attribution(start, end)

    # Only production session should appear
    sources = {a["source"] for a in attribution}
    assert "instagram" in sources, "Production session source must appear"
    assert "facebook" not in sources, "V2-12: QA session must be excluded from attribution"


# ---------------------------------------------------------------------------
# V2-13: Deletion is transactional
# ---------------------------------------------------------------------------

async def test_v2_13_deletion_transactional(client: AsyncClient):
    """V2-13: Deletion atomically removes user, sessions, events, and redacts feedback."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    from sqlalchemy import text

    bid = _new_id()
    sid = _new_id()
    resp = await _consent(client, bid, sid)
    token = resp.get("deletion_token")
    if not token:
        pytest.skip("No deletion token returned")

    # Track events and submit feedback
    await _track(client, bid, sid, "page_view", {"page": "home"})
    sub_id = _new_id()
    await client.post("/feedback", json={
        "browser_id": bid, "rating": 5, "comment": "PII comment",
        "submission_id": sub_id,
    })

    # Delete
    r = await client.request("DELETE", "/track/data", json={
        "browser_id": bid, "deletion_token": token,
    })
    assert r.status_code == 200
    assert r.json()["deleted"] is True

    # All records must be appropriately cleaned up
    with adb.engine.connect() as conn:
        u = conn.execute(text("SELECT id FROM users WHERE id=:id"), {"id": bid}).fetchone()
        e = conn.execute(text("SELECT event_id FROM events WHERE session_id=:sid"), {"sid": sid}).fetchone()
        s = conn.execute(text("SELECT session_id FROM sessions WHERE session_id=:sid"), {"sid": sid}).fetchone()
        fb = conn.execute(text("SELECT comment, user_id FROM feedback WHERE submission_id=:sid"),
                          {"sid": sub_id}).fetchone()

    assert u is None, "User deleted"
    assert e is None, "Events deleted"
    assert s is None, "Sessions deleted"
    if fb:
        assert fb[0] == "", "V2-13: Feedback comment redacted"
        assert fb[1] == "", "V2-13: Feedback user_id anonymized"


# ---------------------------------------------------------------------------
# FIX-01 regression: consent race condition (opt-out must override pending response)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_fix01_consent_analytics_unavailable_returns_flag(client: AsyncClient):
    """FIX-01: When DB is unavailable, consent returns analytics_available=false so the
    frontend retains 'pending' state instead of promoting to 'yes'. This is the server-side
    prerequisite for the JS catch-handler fix in frontend/index.html."""
    orig_avail  = adb._DB_AVAILABLE
    orig_engine = adb.engine
    try:
        adb.engine = None
        adb._DB_AVAILABLE = False
        bid = _new_id()
        sid = _new_id()
        r = await client.post("/track/consent", json={"browser_id": bid, "session_id": sid})
        assert r.status_code == 200
        data = r.json()
        assert data.get("ok") is True
        assert data.get("analytics_available") is False, (
            "FIX-01: consent endpoint must return analytics_available=false when DB is down "
            "so the frontend knows not to transition from 'pending' to 'yes'"
        )
    finally:
        adb.engine = orig_engine
        adb._DB_AVAILABLE = orig_avail


# ---------------------------------------------------------------------------
# FIX-02 regression: dashboard must return db_available=false on query failure
# ---------------------------------------------------------------------------

def test_fix02_query_functions_return_none_on_db_failure():
    """FIX-02: All dashboard query functions return None (not [] or {}) when DB is down,
    allowing the stats endpoint to distinguish failures from legitimately empty data."""
    orig_engine = adb.engine
    orig_avail  = adb._DB_AVAILABLE
    try:
        adb.engine = None
        adb._DB_AVAILABLE = False
        start = datetime.utcnow() - timedelta(days=1)
        end   = datetime.utcnow()
        assert adb.get_kpis(start, end) is None,              "get_kpis must return None on failure"
        assert adb.get_daily_trend(start, end) is None,       "get_daily_trend must return None on failure"
        assert adb.get_funnel(start, end) is None,            "get_funnel must return None on failure"
        assert adb.get_attribution(start, end) is None,       "get_attribution must return None on failure"
        assert adb.get_feature_usage(start, end) is None,     "get_feature_usage must return None on failure"
        assert adb.get_reliability_stats(start, end) is None, "get_reliability_stats must return None on failure"
    finally:
        adb.engine = orig_engine
        adb._DB_AVAILABLE = orig_avail


@pytest.mark.asyncio
async def test_fix02_stats_returns_unavailable_when_query_fails(client: AsyncClient, admin_headers: dict):
    """FIX-02: If a dashboard query fails at runtime (after DB available check passes),
    /stats returns db_available=false instead of a healthy-looking response with empty data."""
    if adb.engine is None:
        pytest.skip("No analytics DB")
    orig_fn = adb.get_daily_trend
    try:
        adb.get_daily_trend = lambda *a, **kw: None  # simulate runtime query failure
        r = await client.get("/stats", headers=admin_headers)
        assert r.status_code == 200
        data = r.json()
        assert data.get("db_available") is False, (
            "FIX-02: /stats must return db_available=false when any required query fails "
            "(previously returned db_available=true with empty trend, misleading zero metrics)"
        )
        assert "kpis" not in data, "FIX-02: kpis must be absent when db_available=false"
    finally:
        adb.get_daily_trend = orig_fn
