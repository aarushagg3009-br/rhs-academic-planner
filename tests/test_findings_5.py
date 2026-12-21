"""Regression tests for findings 5a (future-year in-progress) and 5b (PDF parser validation)."""
import base64
import json
import pytest
from fastapi.testclient import TestClient
import recommender_api as api
from evaluator import evaluate

# Genuinely valid synthetic PDF accepted by pypdf: header + xref + startxref + %%EOF.
_VALID_PDF_B64 = (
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

def rec(http, *rows, grade=9, **kw):
    return http.post("/recommend", json={"student_grade": grade, "transcript": list(rows), **kw})

# ---------------------------------------------------------------------------
# Finding 5a — future-year in-progress records must not satisfy prereqs
# ---------------------------------------------------------------------------

def test_future_inprogress_does_not_satisfy_prereq(rules):
    # Grade 10 in-progress Algebra I submitted by a student entering grade 9.
    # Must NOT satisfy the prerequisite for CP Geometry.
    result = evaluate(rules, [row("3020", 10, "A", status="in_progress")], "3040", 9)
    assert not result["eligible"], (
        "Grade 10 in-progress record must not satisfy grade-9 prereqs: "
        f"reasons={result['reasons']}"
    )

def test_future_inprogress_plan_starts_at_algebra(http):
    # With a future-year in-progress 3020, the recommender must still offer Algebra I
    # (not skip to Geometry) for a student entering grade 9.
    r = rec(http, row("3020", 10, "A", status="in_progress"))
    assert r.status_code == 200
    math_codes = [c["course_code"] for c in r.json()["plan"]["grade_9"]["math"]]
    assert "3020" in math_codes, f"Algebra I missing from grade-9 math; got {math_codes}"
    assert "3040" not in math_codes and "3045" not in math_codes and "304H" not in math_codes, (
        f"Geometry should not be recommended without completed Algebra I: {math_codes}"
    )

def test_future_inprogress_earns_no_credit(http):
    r = rec(http, row("3020", 10, "A", status="in_progress"))
    assert r.status_code == 200
    ta = r.json()["transcript_analysis"]
    assert ta["hs_credits_earned"] == 0 and ta["hs_credits_in_progress"] == 0

def test_future_inprogress_does_not_appear_in_gpa(http):
    r = rec(http, row("210H", 10, "A", status="in_progress"))
    assert r.status_code == 200
    assert r.json()["transcript_analysis"]["rhs_gpa"]["weighted"] is None

def test_current_year_inprogress_still_valid(http):
    # grade_level == student_grade, in_progress → legitimate midyear record.
    r = rec(http, row("210H", 9, "B", status="in_progress"), grade=9)
    assert r.status_code == 200
    ta = r.json()["transcript_analysis"]
    assert ta["hs_credits_in_progress"] == 5

def test_prior_year_completed_unaffected(http):
    r = rec(http, row("210H", 9), grade=10)
    assert r.status_code == 200
    assert r.json()["transcript_analysis"]["hs_credits_earned"] == 5.0

# ---------------------------------------------------------------------------
# Finding 5b — PDF parser validation rejects malformed documents
# ---------------------------------------------------------------------------

def _stub_provider(monkeypatch):
    """Monkeypatch httpx.post so provider is never called; raises if attempted."""
    calls = []
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-only")
    def stub(*a, **k):
        calls.append(1)
        raise RuntimeError("provider must not be called on invalid upload")
    monkeypatch.setattr(api.httpx, "post", stub)
    return calls

def test_malformed_pdf_header_and_eof_rejected(http, monkeypatch):
    # Has %PDF- header and %%EOF but no valid internal structure.
    calls = _stub_provider(monkeypatch)
    data = base64.b64encode(b"%PDF-1.7\nnot a PDF\n%%EOF").decode()
    r = http.post("/parse-transcript", json={"files": [{"name": "bad.pdf", "data": data}]})
    assert r.status_code in (400, 413, 415, 422), f"expected 4xx, got {r.status_code}"
    assert not calls, "provider must not be called for structurally invalid PDFs"

def test_truncated_pdf_rejected(http, monkeypatch):
    calls = _stub_provider(monkeypatch)
    data = base64.b64encode(b"%PDF-1.4\n1 0 obj\n").decode()
    r = http.post("/parse-transcript", json={"files": [{"name": "trunc.pdf", "data": data}]})
    assert r.status_code in (400, 413, 415, 422)
    assert not calls

def test_valid_synthetic_pdf_accepted(http, monkeypatch):
    """The genuinely valid synthetic PDF must pass validation and reach the provider."""
    calls = []
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-only")
    def stub(*a, **k):
        calls.append(1)
        class _R:
            status_code = 200
            def json(self): return {"content": [{"text": "[]"}]}
        return _R()
    monkeypatch.setattr(api.httpx, "post", stub)
    r = http.post("/parse-transcript", json={"files": [{"name": "ok.pdf", "data": _VALID_PDF_B64}]})
    assert r.status_code == 200
    assert calls, "valid PDF must reach the provider"

@pytest.mark.parametrize("content", [b"%PDF-\x00\x00garbage", b"%PDF-1.4\n" + b"x" * 100])
def test_garbage_body_rejected(http, monkeypatch, content):
    calls = _stub_provider(monkeypatch)
    data = base64.b64encode(content).decode()
    r = http.post("/parse-transcript", json={"files": [{"name": "g.pdf", "data": data}]})
    # Either rejected with 4xx or provider not called; either outcome is acceptable.
    assert r.status_code in (400, 413, 415, 422) or not calls
