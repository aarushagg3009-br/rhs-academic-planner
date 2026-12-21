"""Independent RHS release probes. Copy to tests/ and run from project root.
Requires the supplied catalog overlay in catalog_patch/ (or RHS_OVERLAY_PATH).
No live Claude/provider calls. Do not use a real database URL.
"""
import base64
import pytest
from fastapi.testclient import TestClient
import recommender_api as api

@pytest.fixture
def http():
    return TestClient(api.app,raise_server_exceptions=False)

def row(code, year=9, grade="A", **kw):
    return {"course_code":code,"grade_level":year,"grade":grade,**kw}

def recommend(http, rows, grade=10, endpoint="/recommend", **kwargs):
    return http.post(endpoint,json={"student_grade":grade,"transcript":rows,**kwargs})

def earned(response):
    return response.json()["transcript_analysis"]["hs_credits_earned"]

@pytest.mark.parametrize("code",["2531","7415"])
def test_manual_elective_is_returned_in_saved_plan(http,code):
    """HTTP 200 alone does not prove an elective lock survived."""
    r=recommend(http,[row("2100")],selections={"grade_10":{"elective_1":code}})
    assert r.status_code==200
    codes=[c["course_code"] for c in r.json()["plan"]["grade_10"]["elective_1"]]
    assert code in codes, f"Requested {code}; actual plan {codes}"

@pytest.mark.parametrize("codes,limit",[
    (["7464","7464_2.0"],6),
    (["7464_2.0","7464_4.0"],4),
    (["7464","7464_2.0","7464_4.0"],6),
])
def test_mutually_exclusive_credit_variants_not_double_counted(http,codes,limit):
    r=recommend(http,[row(c) for c in codes])
    assert r.status_code==422 or (r.status_code==200 and earned(r)<=limit), (
        f"{codes}: HTTP {r.status_code}, earned={earned(r) if r.status_code==200 else 'n/a'}; maximum {limit}")

def test_unknown_course_weight_not_silently_assumed_cp(http):
    """7448 is published CP/AP; require explicit confirmation for weighted GPA."""
    r=recommend(http,[row("7448")])
    if r.status_code==422:return
    assert r.status_code==200
    analysis=r.json()["transcript_analysis"]
    # A valid alternative is an explicit unresolved-weighting status, with
    # the affected record excluded from official weighted GPA until resolved.
    assert analysis["rhs_gpa"]["weighted"] is None, analysis["rhs_gpa"]

def test_malformed_pdf_with_all_markers_never_calls_provider(http,monkeypatch):
    calls=[]
    monkeypatch.setenv("ANTHROPIC_API_KEY","test-only")
    class Response:
        status_code=200
        def json(self):return {"content":[{"text":"[]"}]}
    def stub(*a,**kw):
        calls.append(1)
        return Response()
    monkeypatch.setattr(api.httpx,"post",stub)
    garbage=b"%PDF-1.7\nnot a PDF endobj\n%%EOF"
    r=http.post("/parse-transcript",json={"files":[{"name":"fake.pdf","data":base64.b64encode(garbage).decode()}]})
    assert r.status_code in (400,415,422) and not calls, (r.status_code,len(calls))

def test_future_inprogress_does_not_change_plan_or_credits(http):
    baseline=recommend(http,[],grade=9)
    future=recommend(http,[row("3020",10,status="in_progress")],grade=9)
    assert baseline.status_code==future.status_code==200
    assert earned(future)==0
    a=baseline.json()["plan"]["grade_9"]["math"]
    b=future.json()["plan"]["grade_9"]["math"]
    assert [x["course_code"] for x in a]==[x["course_code"] for x in b]

def test_catalog_only_completed_elective_earns_published_credit(http):
    r=recommend(http,[row("7415")])
    assert r.status_code==200 and earned(r)==2.5

@pytest.mark.parametrize("year,eligible_code,blocked_code",[(2026,"4146","4148"),(2027,"4148","4146")])
def test_rotation_enforced_in_full_plan_when_year_provided(http,year,eligible_code,blocked_code):
    r=recommend(http,[row("4130",10)],grade=11,endpoint="/recommend/full",
                school_year_start=year,preferred_language="french")
    assert r.status_code==200
    courses={x["course_code"]:x for x in r.json()["grade_11"]["world_language"]}
    assert courses[eligible_code]["eligible"] and not courses[blocked_code]["eligible"]

def test_noncredit_senior_pathway_no_gpa(http):
    r=recommend(http,[row("0276",11,grade="P")],grade=12)
    assert r.status_code==200 and earned(r)==0
    assert r.json()["transcript_analysis"]["rhs_gpa"]["weighted"] is None
