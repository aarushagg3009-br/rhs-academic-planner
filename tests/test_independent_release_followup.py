"""Follow-up independent regression gates for review(4).
Copy to tests/ and execute with pytest from repo root. Local synthetic data only.
No external provider requests: PDF tests intercept the provider.
"""
import base64
import re
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
import recommender_api as api

@pytest.fixture
def http():
    return TestClient(api.app, raise_server_exceptions=False)

def row(code, year, grade="A", **kw):
    return dict(course_code=code, grade_level=year, grade=grade, **kw)

def recommend(http, rows=(), grade=12, **kw):
    return http.post("/recommend", json={"student_grade":grade, "transcript":list(rows), **kw})

def credits(r):
    return r.json()["transcript_analysis"]["hs_credits_earned"]

def test_pe_full_year_implicit_credit_and_periods(http):
    rows=[row("PE9",9)]+[row(f"PE9-{i}",9,credits=1.25) for i in range(1,5)]
    r=recommend(http,rows)
    assert r.status_code==422 or (r.status_code==200 and credits(r)<=5)

def test_pe_code_year_consistency(http):
    r=recommend(http,[row("PE9-1",11,credits=1.25)])
    assert r.status_code==422 or (r.status_code==200 and credits(r)==0)

def test_pe_full_year_plus_health_cannot_exceed_year(http):
    r=recommend(http,[row("PE9",9,credits=5),row("HLTH9",9,credits=1.25)])
    assert r.status_code==422 or (r.status_code==200 and credits(r)<=5)

def test_credit_recovery_after_fail_then_two_passes(http):
    r=recommend(http,[row("3020",9,"E"),row("3020",10),row("3020",11)])
    assert r.status_code==422 or (r.status_code==200 and credits(r)==5)

@pytest.mark.parametrize("reverse",[False,True])
def test_recovery_input_order_independent(http,reverse):
    rows=[row("3020",9,"E"),row("3020",10)]
    if reverse: rows.reverse()
    r=recommend(http,rows)
    assert r.status_code==200 and credits(r)==5

def test_recovery_level_change(http):
    r=recommend(http,[row("304H",9,"E"),row("3040",10)])
    # Either support earned credit, or expose a dedicated counselor confirmation
    # workflow; generic duplicate rejection blocks legitimate credit recovery.
    assert r.status_code==200 and credits(r)==5

@pytest.mark.parametrize("selection",[
    {"grade_9":{"math":"2100"}},
    {"grade_10":{"math":"306H"}},
    {"grade_9":{"nonexistent_slot":"2100"}},
])
def test_invalid_or_ineligible_lock_has_explicit_warning(http,selection):
    grade=int(next(iter(selection)).split("_")[-1])
    r=recommend(http,grade=grade,selections=selection)
    assert r.status_code==422 or (r.status_code==200 and r.json().get("selection_warnings"))

@pytest.mark.parametrize("slotmap",["math",["2100"],42])
def test_malformed_nested_lock_no_server_error(http,slotmap):
    assert recommend(http,grade=9,selections={"grade_9":slotmap}).status_code==422

@pytest.mark.parametrize("content",[b"x",b"fake",b"%PDF-"])
def test_invalid_short_pdf_never_calls_provider(http,monkeypatch,content):
    calls=[]
    monkeypatch.setenv("ANTHROPIC_API_KEY","test-only")
    def stub(*a,**k):
        calls.append(1)
        raise RuntimeError("No provider permitted in this test")
    monkeypatch.setattr(api.httpx,"post",stub)
    r=http.post("/parse-transcript",json={"files":[{"name":"bad.pdf","data":base64.b64encode(content).decode()}]})
    assert r.status_code in (400,413,415,422) and not calls

def test_future_transcript_cannot_earn_credit(http):
    r=recommend(http,[row("2402",12)],grade=9)
    assert r.status_code==422 or (r.status_code==200 and credits(r)==0)

def test_italian_preference_backend(http):
    r=recommend(http,[row("082",8)],grade=9,preferred_language="italian")
    assert r.status_code==200
    assert r.json()["plan"]["grade_9"]["world_language"][0]["course_code"]=="462H"
    assert credits(r)==0

def test_italian_manual_preference_frontend_source():
    html=(Path(__file__).resolve().parents[1]/"frontend"/"index.html").read_text()
    dropdown=re.search(r'<select id="pref-language"[^>]*>(.*?)</select>',html,re.S)
    assert dropdown and re.search(r'value=["\']italian["\']',dropdown.group(1),re.I)

def test_italian_continue_frontend_source():
    html=(Path(__file__).resolve().parents[1]/"frontend"/"index.html").read_text()
    function=html.split("function refreshLangContinue()",1)[1].split("let pdfFiles",1)[0]
    assert "fams.add('italian')" in function or 'fams.add("italian")' in function
