"""
Regression tests for findings 1–4.
No live Claude calls; mocked provider path uses a structurally valid synthetic PDF.
"""
import base64
import json
import pytest
from fastapi.testclient import TestClient
import recommender_api as api
from evaluator import evaluate
from recommender import check_graduation

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------
# Genuinely valid synthetic PDF accepted by pypdf: header + xref + startxref + %%EOF.
# Same fixture as test_findings_5.py _VALID_PDF_B64 (confirmed by pypdf.PdfReader).
_MIN_PDF_B64 = (
    "JVBERi0xLjQKMSAwIG9iago8PC9UeXBlIC9DYXRhbG9nIC9QYWdlcyAyIDAgUj4+CmVuZG9iagoy"
    "IDAgb2JqCjw8L1R5cGUgL1BhZ2VzIC9LaWRzIFtdIC9Db3VudCAwPj4KZW5kb2JqCnhyZWYKMCAz"
    "CjAwMDAwMDAwMDAgNjU1MzUgZiAKMDAwMDAwMDAwOSAwMDAwMCBuIAowMDAwMDAwMDU4IDAwMDAw"
    "IG4gCnRyYWlsZXIKPDwvU2l6ZSAzIC9Sb290IDEgMCBSPj4Kc3RhcnR4cmVmCjExMAolJUVPRg=="
)

@pytest.fixture
def http():
    return TestClient(api.app, raise_server_exceptions=False)

def row(code, yr, grade="A", **kw):
    return dict(course_code=code, grade_level=yr, grade=grade, **kw)

def rec(http, *rows, grade=12, **kw):
    return http.post("/recommend", json={"student_grade": grade, "transcript": list(rows), **kw})

def earned(r):
    return r.json()["transcript_analysis"]["hs_credits_earned"]

def gpa(r):
    return r.json()["transcript_analysis"]["rhs_gpa"]

# ---------------------------------------------------------------------------
# Finding 1 — Future-year academic records
# ---------------------------------------------------------------------------

def test_future_year_does_not_earn_credit(http):
    # A grade-12 course submitted by a student entering grade 9 must not earn credit.
    r = rec(http, row("210H", 12), grade=9)
    assert r.status_code == 200 and earned(r) == 0.0

def test_future_year_does_not_enter_gpa(http):
    r = rec(http, row("210H", 12, grade="A"), grade=9)
    assert r.status_code == 200 and gpa(r)["weighted"] is None

def test_future_year_does_not_count_graduation(rules, http):
    r = rec(http, row("304H", 12), grade=9)
    gc = {x["requirement"]: x for x in r.json()["graduation_check"]}
    assert gc["Mathematics"]["earned"] == 0

def test_future_year_does_not_satisfy_prereq(rules):
    # Honors Geometry taken in year 12 must not satisfy Honors Algebra II prereq
    # for a student who is only entering year 9.
    result = evaluate(rules, [row("304H", 12)], "306H", 9)
    assert not result["eligible"]

def test_current_year_in_progress_preserved(http):
    # A course in the current entering grade level with in_progress status is valid.
    r = rec(http, row("210H", 9, grade="B", status="in_progress"), grade=9)
    assert r.status_code == 200
    ta = r.json()["transcript_analysis"]
    assert ta["hs_credits_in_progress"] == 5
    assert ta["hs_credits_earned"] == 0

def test_prior_year_completed_preserved(http):
    # A legitimately completed prior-year course must still earn credit.
    r = rec(http, row("210H", 9), grade=10)
    assert r.status_code == 200 and earned(r) == 5.0

# ---------------------------------------------------------------------------
# Finding 2 — PE/Health annual reconciliation
# ---------------------------------------------------------------------------

def test_failed_pe_does_not_suppress_health(http):
    # PE9 grade E (fail) + HLTH9 grade A: Health must still earn 1.25 credits.
    r = rec(http, row("PE9", 9, "E", credits=5), row("HLTH9", 9, credits=1.25))
    assert r.status_code == 200 and earned(r) == 1.25

def test_pe_and_health_cap_at_five(http):
    # Passing PE9 (5cr) + HLTH9 (1.25cr) must not exceed 5 credits total.
    r = rec(http, row("PE9", 9, credits=5), row("HLTH9", 9, credits=1.25))
    assert r.status_code == 200 and earned(r) <= 5.0

def test_pe_periods_and_health_cap_at_five(http):
    # Four PE periods (1.25 each = 5) + Health (1.25) must cap at 5.
    rows = [row(f"PE9-{i}", 9, credits=1.25) for i in range(1, 5)]
    rows.append(row("HLTH9", 9, credits=1.25))
    r = rec(http, *rows)
    assert r.status_code == 200 and earned(r) <= 5.0

def test_failed_pe_period_still_allows_health(http):
    # A failed marking-period PE must not block Health credit.
    r = rec(http, row("PE9-1", 9, "E", credits=1.25), row("HLTH9", 9, credits=1.25))
    assert r.status_code == 200 and earned(r) == 1.25

# ---------------------------------------------------------------------------
# Finding 3 — Italian language continuation
# ---------------------------------------------------------------------------

def test_italian_wams_code_082_detected():
    html = open("frontend/index.html").read()
    fn = html.split("function refreshLangContinue()", 1)[1].split("let pdfFiles", 1)[0]
    # WAMS code 082 or the ITALIAN_8 planner code should trigger italian detection.
    assert "082" in fn or "ITALIAN_8" in fn

def test_italian_rhs_prefix_46_detected():
    html = open("frontend/index.html").read()
    fn = html.split("function refreshLangContinue()", 1)[1].split("let pdfFiles", 1)[0]
    assert "^46" in fn or "/46" in fn

def test_italian_in_lang_names():
    html = open("frontend/index.html").read()
    assert "italian" in html.lower() and "LANG_NAMES" in html
    idx = html.index("LANG_NAMES")
    snippet = html[idx: idx + 200]
    assert "italian" in snippet.lower()

# ---------------------------------------------------------------------------
# Finding 4 — PDF structural validation + valid synthetic PDFs in mocked tests
# ---------------------------------------------------------------------------

def test_structurally_invalid_pdf_rejected(http, monkeypatch):
    """Content with correct %PDF- header but no objects/%%EOF is rejected."""
    calls = []
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-only")
    def stub(*a, **k):
        calls.append(1)
        raise RuntimeError("provider must not be called")
    monkeypatch.setattr(api.httpx, "post", stub)
    # Only the header, no body structure.
    truncated = base64.b64encode(b"%PDF-1.0\n").decode()
    r = http.post("/parse-transcript", json={"files": [{"name": "bad.pdf", "data": truncated}]})
    assert r.status_code in (400, 413, 415, 422) and not calls

def test_valid_synthetic_pdf_reaches_provider(http, monkeypatch):
    """The minimal valid synthetic PDF must reach the (mocked) provider."""
    calls = []
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-only")
    def stub(*a, **k):
        calls.append(1)
        class _R:
            status_code = 200
            def json(self):
                return {"content": [{"text": "[]"}]}
        return _R()
    monkeypatch.setattr(api.httpx, "post", stub)
    r = http.post("/parse-transcript", json={"files": [{"name": "ok.pdf", "data": _MIN_PDF_B64}]})
    assert r.status_code == 200 and calls
