"""Independent regression and release gates; synthetic data only; no external API."""
import json
import pytest
from fastapi.testclient import TestClient
from evaluator import evaluate
from transcript_analysis import rhs_gpa, hs_credits
from recommender import check_graduation
import recommender_api as api

@pytest.fixture
def http():
    return TestClient(api.app, raise_server_exceptions=False)

def row(code, grade="A", year=9, **kw):
    return dict(course_code=code, name="", grade=grade, grade_level=year, status=kw.pop("status","completed"), **kw)

def post(http, rows=(), grade=12, **kwargs):
    return http.post("/recommend",json={"student_grade":grade,"transcript":list(rows),**kwargs})

def grad(rules, rows, category):
    return next(r for r in check_graduation(rules,{},rows) if r["requirement"]==category)

# Independent RHS POS p.11 quality point table; one case per grade & rigor.
@pytest.mark.parametrize("level,points",[
    ("CP",[4.33,4,3.67,3.33,3,2.67,2.33,2,1.67,1.33,1,.67,0]),
    ("Honors",[5,4.67,4.33,4,3.67,3.33,3,2.67,2.33,2,1.67,1.33,0]),
    ("AP",[5.33,5,4.67,4.33,4,3.67,3.33,3,2.67,2.33,2,1.67,0]),
    ("Enriched",[4.33,4,3.67,3.33,3,2.67,2.33,2,1.67,1.33,1,.67,0]),
])
@pytest.mark.parametrize("idx,letter,base",list(zip(range(13),"A+ A A- B+ B B- C+ C C- D+ D D- E".split(),[4.33,4,3.67,3.33,3,2.67,2.33,2,1.67,1.33,1,.67,0])))
def test_gpa_points_table(level,points,idx,letter,base):
    result=rhs_gpa([row("X",letter,level=level,credits=5)])
    assert result["weighted"]==pytest.approx(points[idx],abs=.001)
    assert result["unweighted"]==pytest.approx(base,abs=.001)

@pytest.mark.parametrize("code,grade,year,status,earned,pending",[
    ("2100","D-",9,"completed",5,0),("2100","D",9,"completed",5,0),
    ("2100","E",9,"completed",0,0),("2100","F",9,"completed",0,0),
    ("2100","",9,"completed",0,0),("2100","A",9,"in_progress",0,5),
    ("2100","",9,"in_progress",0,5),("581","A",8,"completed",0,0),
    ("2525","P",10,"completed",2.5,0),("2525","E",10,"completed",0,0),
])
def test_api_earned_and_pending(http,code,grade,year,status,earned,pending):
    r=post(http,[row(code,grade,year,status=status)])
    assert r.status_code==200
    a=r.json()["transcript_analysis"]
    assert (a["hs_credits_earned"],a["hs_credits_in_progress"])==(earned,pending)

@pytest.mark.parametrize("code,credits", [("PE9-1",1.25),("PE10-2",1.25),("HLTH11",1.25),("ZZZ",0),("PEFAKE",0)])
def test_graduation_total_reconciles_transcript(http,code,credits):
    r=post(http,[row(code,credits=credits)])
    assert r.status_code==200
    a=r.json()
    # isolate completed history from future projected plan using direct graduation engine
    enriched=api._enrich_for_analysis(row(code,credits=credits))
    assert grad(api._rules,[enriched],"Total Credits")["earned"]==a["transcript_analysis"]["hs_credits_earned"]

@pytest.mark.parametrize("grade",[9,10,11,12])
@pytest.mark.parametrize("tier",["state_flagship","ivy_top10","community_college"])
def test_plan_years_and_valid_selected_courses(http,merged_rules,grade,tier):
    r=post(http,grade=grade,target_tier=tier)
    assert r.status_code==200
    plan=r.json()["plan"]
    assert set(plan)=={f"grade_{g}" for g in range(grade,13)}
    catalog={c["course_code"]:c for c in merged_rules["courses"]}
    for y,slots in plan.items():
        picks=[v[0] for v in slots.values() if v]
        assert len({c["course_code"] for c in picks})==len(picks)
        assert all(c["eligible"] and int(y.split("_")[-1]) in catalog[c["course_code"]]["grade_levels"] for c in picks)
        cap={9:0,10:2}.get(int(y.split("_")[-1]),999)
        assert sum(c["level"]=="AP" for c in picks)<=cap

@pytest.mark.parametrize("code",["2100","210H","2200","220H","2300","230H","230A","2402","240H","242A"])
def test_english_elective_does_not_substitute_required_english(rules,code):
    rr=grad(rules,[row(code,year=10),row("2525",year=10)],"English")
    assert rr["earned"]==5

@pytest.mark.parametrize("codes,req,met",[
    ("120C 130C 140C","Science",True),("120C 130C 132A","Science",False),
    ("5100 5200 5320","Social Studies",True),("5100 5200 5553","Social Studies",False),
    ("6101","Financial Literacy",True),("548A","Financial Literacy",False),
    ("7402","Visual / Performing Arts",True),("7445","Visual / Performing Arts",False),
    ("3020 3040 3060","Mathematics",True),("3020 3040","Mathematics",False),
    ("2100 2200 2300 2402","English",True),("2100 2200 2300","English",False),
])
def test_graduation_requirements(rules,codes,req,met):
    rows=[row(c,year=9+i) for i,c in enumerate(codes.split())]
    assert (grad(rules,rows,req)["status"]=="met")==met

@pytest.mark.parametrize("code",["2100","210H","120C","120H","2525","6101"])
def test_failed_and_middle_school_never_earn(http,code):
    r=post(http,[row(code,"E",9),row("581","A",8)])
    assert r.status_code==200 and r.json()["transcript_analysis"]["hs_credits_earned"]==0

@pytest.mark.parametrize("grade",[6,7,8,13,0,-1])
def test_invalid_entering_grade(http,grade):
    assert post(http,grade=grade).status_code==422

@pytest.mark.parametrize("grade",["Z","A++","<script>","4.0","A/B","NaN"])
def test_invalid_letter_grade(http,grade):
    assert post(http,[row("2100",grade)]).status_code==422

@pytest.mark.parametrize("year",[6,7,13,0])
def test_invalid_transcript_year(http,year):
    assert post(http,[row("2100",year=year)]).status_code==422

@pytest.mark.parametrize("code",[" ","\t","\n"])
def test_whitespace_only_course_code_rejected(http,code):
    assert post(http,[row(code)]).status_code==422

@pytest.mark.parametrize("code",["UNKNOWN","PEFAKE","HLTH99","<script>alert(1)</script>"])
def test_unknown_codes_cannot_earn_credits(http,code):
    r=post(http,[row(code,credits=500)])
    assert r.status_code==422 or (r.status_code==200 and r.json()["transcript_analysis"]["hs_credits_earned"]==0)

@pytest.mark.parametrize("value",[-1,-500])
def test_negative_credits_rejected(http,value):
    assert post(http,[row("2100",credits=value)]).status_code==422

@pytest.mark.parametrize("token",["NaN","Infinity","-Infinity"])
def test_nonfinite_credits_rejected_without_500(http,token):
    r=post(http,[row("2100",credits=token)])
    assert r.status_code==422

@pytest.mark.parametrize("code",["PE9-1","PE10-2","HLTH11"])
def test_single_marking_period_credit_cap(http,code):
    r=post(http,[row(code,credits=5)])
    assert r.status_code==422 or (r.status_code==200 and r.json()["transcript_analysis"]["hs_credits_earned"]<=1.25)

@pytest.mark.parametrize("year",[9,10,11,12])
def test_pe_year_credit_not_double_counted(http,year):
    rows=[row(f"PE{year}","A",year,credits=5)]+[row(f"PE{year}-{q}","A",year,credits=1.25) for q in range(1,5)]
    r=post(http,rows)
    assert r.status_code==422 or (r.status_code==200 and r.json()["transcript_analysis"]["hs_credits_earned"]<=5)

@pytest.mark.parametrize("code",["2100","210H","120C","7402"])
def test_provisional_flag_not_final_credit(http,code):
    r=post(http,[row(code,provisional_grade=True)])
    assert r.status_code==422 or (r.status_code==200 and r.json()["transcript_analysis"]["hs_credits_earned"]==0)

@pytest.mark.parametrize("before,after",[("B","A"),("A","C-"),("","B-")])
def test_midyear_grade_edit_still_provisional(http,before,after):
    for grade in [before,after]:
        r=post(http,[row("2100",grade,status="in_progress")],grade=10)
        assert r.status_code==200
        a=r.json()["transcript_analysis"]
        assert a["hs_credits_earned"]==0 and a["hs_credits_in_progress"]==5
        assert a["rhs_gpa"]["weighted"] is None

# Local service abuse gates; all Claude calls intercepted, even if app lacks validation.
@pytest.mark.parametrize("data",["not-base64","", "bm90IGEgcGRm","A"*100])
def test_parser_rejects_invalid_pdf_before_provider(http,monkeypatch,data):
    calls=[]
    monkeypatch.setenv("ANTHROPIC_API_KEY","synthetic-test-key")
    def stub(*a,**k):
        calls.append(1)
        raise RuntimeError("provider must not be called on invalid upload")
    monkeypatch.setattr(api.httpx,"post",stub)
    r=http.post("/parse-transcript",json={"files":[{"name":"fake.pdf","data":data}]})
    assert r.status_code in (400,413,415,422) and not calls

def test_stats_denies_when_secret_unset(http,monkeypatch):
    monkeypatch.setattr(api,"_APP_API_KEY","")
    assert http.get("/stats").status_code in (401,403,503)

@pytest.mark.parametrize("key",[None,"wrong",""])
def test_stats_denies_wrong_key(http,monkeypatch,key):
    monkeypatch.setattr(api,"_APP_API_KEY","synthetic-key")
    headers={} if key is None else {"X-API-Key":key}
    assert http.get("/stats",headers=headers).status_code==401

@pytest.mark.parametrize("body",[{"rating":0},{"rating":6},{"rating":3,"comment":"x"*1001},{"rating":3,"user_id":"x"*65}])
def test_feedback_validation(http,body):
    assert http.post("/feedback",json=body).status_code==422

@pytest.mark.parametrize("code",["no-such-course","0000","foobar"])
def test_unknown_evaluate_404(http,code):
    assert http.post("/evaluate/"+code,json={"student_grade":9,"transcript":[]}).status_code==404

@pytest.mark.parametrize("language,stem",[("spanish","44"),("french","41"),("latin","43"),("asl","49"),("italian","46")])
def test_preferred_language_selected(http,language,stem):
    r=post(http,grade=9,preferred_language=language)
    assert r.status_code==200
    assert r.json()["plan"]["grade_9"]["world_language"][0]["course_code"].startswith(stem)

@pytest.mark.parametrize("language",["spanish","french","latin","asl"])
def test_full_and_filtered_plan_honor_same_preference(http,language):
    body={"student_grade":9,"preferred_language":language}
    a=http.post("/recommend",json=body).json()["plan"]["grade_9"]["world_language"][0]["course_code"]
    b=http.post("/recommend/full",json=body).json()["grade_9"]["world_language"]
    assert a==next(c["course_code"] for c in b if c["eligible"])

@pytest.mark.parametrize("course",["250A","540A","378A","120A","130A","140A","312A"])
def test_grade9_ap_disallowed(rules,course):
    assert not evaluate(rules,[],course,9)["eligible"]

@pytest.mark.parametrize("code,year", [("240H",9),("210H",12),("532H",9),("740H",9),("310A",10)])
def test_out_of_grade_course_blocked(rules,code,year):
    assert not evaluate(rules,[],code,year)["eligible"]

# Current selection should not be silently ignored by the full alternative endpoint.
@pytest.mark.parametrize("code",["2100","210H"])
def test_full_endpoint_honors_locked_english(http,code):
    body={"student_grade":9,"transcript":[row("480","A",8)],"selections":{"grade_9":{"english":code}}}
    regular=http.post("/recommend",json=body)
    full=http.post("/recommend/full",json=body)
    assert regular.status_code==full.status_code==200
    expected=regular.json()["plan"]["grade_9"]["english"][0]["course_code"]
    assert next(c["course_code"] for c in full.json()["grade_9"]["english"] if c["eligible"])==expected==code

@pytest.mark.parametrize("code",["NOTACOURSE","250A","240H"])
def test_invalid_lock_not_silently_accepted(http,code):
    r=post(http,grade=9,selections={"grade_9":{"english":code}})
    # Require rejection or an explicit selection warning (not silent substitution).
    assert r.status_code in (400,422) or (r.status_code==200 and bool(r.json().get("selection_warnings")))

@pytest.mark.parametrize("codes",["3020 3040", "3020 3045","3040 304H"])
def test_mathematics_repeated_level_no_extra_credit(http,codes):
    a,b=codes.split()
    # only geometry variants are repeats; Algebra I then geometry is legitimate.
    r=post(http,[row(a,year=9),row(b,year=10)])
    assert r.status_code==200 or r.status_code==422
    if a=="3020":
        assert r.status_code==200 and r.json()["transcript_analysis"]["hs_credits_earned"]==10
    else:
        assert r.status_code==422 or r.json()["transcript_analysis"]["hs_credits_earned"]==5

@pytest.mark.parametrize("code",["3700","3780","378A","370H"])
def test_math_department_electives_count_math_graduation(rules,code):
    # RHS POS p.6: fifteen credits of courses listed under Mathematics.
    expected=next(c["credits"] for c in rules["courses"] if c["course_code"]==code)
    assert grad(rules,[row(code,year=11)],"Mathematics")["earned"]==expected
