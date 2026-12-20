"""Independent QA intake; copy into tests/ in the RHS repository, then run:
python -m pytest -q tests/test_independent_intake.py
No real Claude calls; all API cases use in-process ASGI and synthetic rows.
"""
import pytest
from fastapi.testclient import TestClient
from recommender_api import app
from recommender import build_slate
from transcript_analysis import rhs_gpa

# Source: WAMS POS 2026–27 pp. 10–11; RHS POS pp. 33–34.
# Check presence/absence, not an arbitrary recommender ranking.
@pytest.mark.parametrize("code,name,grade,required,forbidden",[
 ("580","Math 08","A",{"3020"},{"304H","3045","3040"}),
 ("581","Algebra I - 08","C",{"3020"},{"304H","3045","3040"}),
 ("581","Algebra I - 08","C+",{"3040"},{"304H","3045"}),
 ("581","Algebra I - 08","B-",{"3045","3040"},{"304H"}),
 ("581","Algebra I - 08","B",{"3045","3040"},{"304H"}),
 ("581","Algebra I - 08","A-",{"3045","3040"},{"304H"}),
 ("581","Algebra I - 08","A",{"304H"},set()),
 ("581","Algebra I - 08","A+",{"304H"},set()),
 ("583","Accelerated Algebra I","C-",set(),{"3045","304H"}),
 ("583","Accelerated Algebra I","C",{"3045"},{"304H"}),
 ("583","Accelerated Algebra I","C+",{"3045"},{"304H"}),
 ("583","Accelerated Algebra I","B-",{"304H","3045"},set()),
 ("583","Accelerated Algebra I","B",{"304H","3045"},set()),
 ("584","Geometry 08","C-",set(),{"3020","306H"}),
 ("584","Geometry 08","C",set(),{"3020","306H"}),
 ("584","Geometry 08","C+",set(),{"3020","306H"}),
 ("584","Geometry 08","B-",{"306H"},{"3020"}),
 ("584","Geometry 08","B",{"306H"},{"3020"}),
])
def test_grade8_placement(rules, code, name, grade, required, forbidden):
    row=dict(course_code=code,name=name,grade=grade,grade_level=8,status="completed")
    eligible={x.course_code for x in build_slate(rules,[row],9,[],"state_flagship")["math"] if x.eligible}
    if code == "584" and grade in {"C-","C","C+"}:
        assert eligible & {"3040","304H"}, f"Geometry repeat route missing; actual: {eligible}"
    assert required <= eligible and not forbidden & eligible, f"Required: {required}; forbidden: {forbidden}; actual: {eligible}"

BASE=dict(course_code="210H",name="Honors English 9",grade="A",grade_level=9,credits=5)

def recommend(rows):
    return TestClient(app).post("/recommend",json={"student_grade":10,"transcript":rows})

def test_identical_duplicate_does_not_double_credit():
    r=recommend([BASE,BASE])
    assert r.status_code == 422 or (r.status_code==200 and r.json()["transcript_analysis"]["hs_credits_earned"]==5)

@pytest.mark.parametrize("credits",[-5,500])
def test_invalid_credit_override(credits):
    r=recommend([{**BASE,"credits":credits}])
    assert r.status_code==422 or (r.status_code==200 and r.json()["transcript_analysis"]["hs_credits_earned"]==5)

def test_blank_final_grade_does_not_earn_credit():
    r=recommend([{**BASE,"grade":""}])
    assert r.status_code==422 or (r.status_code==200 and r.json()["transcript_analysis"]["hs_credits_earned"]==0)

def test_conflicting_duplicate_rejected():
    assert recommend([BASE,{**BASE,"grade":"B"}]).status_code==422

def test_in_progress_remains_pending():
    a=recommend([{**BASE,"status":"in_progress"}]).json()["transcript_analysis"]
    assert a["hs_credits_earned"]==0 and a["hs_credits_in_progress"]==5 and a["rhs_gpa"]["weighted"] is None

def test_official_rhs_gpa_example():
    # RHS POS p.11: worked example, 109.545 points / 32.25 credits = 3.397.
    rows=[("Honors Biology","B",6,"Honors"),("Literary Experience 9","B-",5,"CP"),
          ("Honors Geometry","B-",5,"Honors"),("Latin I","A-",5,"CP"),
          ("Global History 2","B",5,"CP"),("Art Explorer","A-",2.5,"CP"),
          ("Intro to Computer Graphics","A",2.5,"CP"),("Health","A",1.25,"CP"),
          ("Physical Education","A",3.75,"CP")]
    a=rhs_gpa([dict(name=n,grade=g,credits=c,level=l,grade_level=9) for n,g,c,l in rows])
    assert a["weighted"]==3.397 and a["denominator"]==32.25
