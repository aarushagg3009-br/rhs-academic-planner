"""Independent QA-007 to QA-011. Copy to tests/ and run from repository root.
No Claude API calls. Uses bundled rules fixture and in-process TestClient.
"""
import pytest
from fastapi.testclient import TestClient
from recommender_api import app
from evaluator import evaluate

@pytest.mark.parametrize("code,year,grade,expected",[
    ("3040",9,"B-",False),("3040",9,"A",False),("3040",9,"A+",True),
    ("304H",9,"C+",False),("304H",9,"B-",True),("304H",9,"B",True),
    ("584",8,"C+",False),("584",8,"B-",True),("584",8,"B",True),
])
def test_honors_algebra2_threshold(rules,code,year,grade,expected):
    # RHS POS p.34: CP Geometry A+, Honors/Grade 8 Geometry B-.
    row=dict(course_code=code,name="",grade=grade,grade_level=year,status="completed")
    assert evaluate(rules,[row],"306H",year+1)["eligible"] == expected

BASE=dict(course_code="210H",name="Honors English 9",grade="A",grade_level=9,credits=5)

def recommend(rows):
    return TestClient(app).post("/recommend",json={"student_grade":11,"transcript":rows})

def test_unknown_code_cannot_earn_credits():
    r=recommend([{**BASE,"course_code":"ZZZ","credits":500}])
    assert r.status_code==422 or (r.status_code==200 and r.json()["transcript_analysis"]["hs_credits_earned"]==0)

@pytest.mark.parametrize("change",[{"status":"in_progress"},{"credits":2.5}])
@pytest.mark.parametrize("reverse",[False,True])
def test_duplicate_conflict_not_order_dependent(change,reverse):
    rows=[BASE,{**BASE,**change}]
    if reverse: rows.reverse()
    assert recommend(rows).status_code==422

def test_blank_final_grade_no_earned_credit():
    a=recommend([{**BASE,"grade":""}]).json()
    assert a["transcript_analysis"]["hs_credits_earned"]==0

def test_blank_final_grade_no_graduation_credit():
    a=recommend([{**BASE,"grade":""}]).json()
    assert next(x["earned"] for x in a["graduation_check"] if x["requirement"]=="English")==0

def test_current_course_pending():
    a=recommend([{**BASE,"status":"in_progress"}]).json()
    assert a["transcript_analysis"]["hs_credits_in_progress"]==5

def test_current_course_unearned():
    a=recommend([{**BASE,"status":"in_progress"}]).json()
    assert a["transcript_analysis"]["hs_credits_earned"]==0

@pytest.mark.parametrize("code,name,max_earned",[
    ("PE9-1","Physical Education",5),
    ("ZZZ","Health",0),
    ("PEFAKE","Unrecognized subject",0),
])
def test_pe_health_exception_cannot_inflate_credit(code,name,max_earned):
    # 5 is a conservative upper bound for this single synthetic PE entry,
    # not a policy specifying the exact marking-period credit.
    r=recommend([{**BASE,"course_code":code,"name":name,"credits":500}])
    assert r.status_code==422 or (r.status_code==200 and 0<=r.json()["transcript_analysis"]["hs_credits_earned"]<=max_earned)

def test_valid_synthetic_pe_still_counts():
    a=recommend([{**BASE,"course_code":"PE9-1","name":"Physical Education","credits":1.25}]).json()
    assert a["transcript_analysis"]["hs_credits_earned"]==1.25
