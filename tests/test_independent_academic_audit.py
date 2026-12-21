"""Independent RHS academic audit. Copy into tests/; run pytest from repo root.
Sources: RHS POS 2026-27 pp.5-6, 21, 24, 30-31, 37, 43-44.
Synthetic records only; no Claude API calls. Grade/year examples deliberately
omit evidence of counselor-approved exceptions.
"""
import pytest
from evaluator import evaluate
from recommender import check_graduation
from recommender_api import app
from fastapi.testclient import TestClient

def row(code,grade,year=9,**kw):
    return dict(course_code=code,name="",grade=grade,grade_level=year,status="completed",**kw)

def eligible(rules,code,rows,year,schedule=None):
    return evaluate(rules,rows,code,year,current_schedule=schedule)["eligible"]

# QA-012: Italian is in RHS POS pp.43-44; Grade 8 course 082.
@pytest.mark.parametrize("code,grade,expected",[
    ("4620","D+",False),("4620","C-",True),("462H","B+",False),("462H","A-",True),("462H","A",True)])
def test_italian_placement(rules,code,grade,expected):
    assert eligible(rules,code,[row("082",grade,8)],9)==expected

@pytest.mark.parametrize("code",["4610","4620","462H","4630","463H","4650","4660","464H","466A"])
def test_italian_catalog_present(rules,code):
    assert code in {x["course_code"] for x in rules["courses"]}

# QA-013: AP Seminar, previous year's required English.
@pytest.mark.parametrize("code,grade,year,expected",[
    ("210H","C+",10,False),("210H","B-",10,True),("2100","A-",10,True),
    ("2200","A-",11,True),("230H","B-",12,True)])
def test_ap_seminar_previous_english(rules,code,grade,year,expected):
    assert eligible(rules,"250A",[row(code,grade,year-1)],year)==expected

def test_ap_seminar_older_grade_not_substitute(rules):
    assert not eligible(rules,"250A",[row("210H","A"),row("220H","C+",10)],11)

# QA-014: AP Research requires successful AP Seminar + exam + prior English.
@pytest.mark.parametrize("seminar,exam,english,grade,expected",[
    ("B",True,"220H","B-",True),("B",True,"2200","A-",True),
    ("B",True,"220H","C+",False),("B",True,"2200","B+",False),
    ("E",True,"2200","A-",False),("B",False,"220H","B-",False)])
def test_ap_research(rules,seminar,exam,english,grade,expected):
    assert eligible(rules,"260A",[row("250A",seminar,10,exam_taken=exam),row(english,grade,10)],11)==expected

# QA-015: p.21 primary science pathway. No alternate eligibility in grade 11.
@pytest.mark.parametrize("target",["120A","130A","132A"])
@pytest.mark.parametrize("bio,chem,grade,expected",[
    ("120M","130M","B+",False),("120M","130M","A-",True),
    ("120H","130H","B-",True),("120H","130H","C+",False)])
def test_ap_science_primary(rules,target,bio,chem,grade,expected):
    assert eligible(rules,target,[row(bio,"A",9),row(chem,grade,10)],11,["308H"])==expected

# QA-016: p.24 explicit alternate pathways.
@pytest.mark.parametrize("target,year,rows,schedule",[
    ("120A",12,[row("120C","A",9),row("130C","A",10)],[]),
    ("120A",12,[row("120M","B",9),row("130M","B",10)],[]),
    ("130A",12,[row("130C","A",10),row("140C","A",11)],["308H"]),
    ("132A",12,[row("120C","A",9),row("130C","B",10),row("140C","B",11)],[]),
    ("140A",10,[row("120H","A",9)],["130H","308H"]),
    ("142A",12,[row("140H","C",11)],["308H"]),
    ("144A",12,[row("142A","C",11)],["310A"]),
])
def test_ap_science_alternate(rules,target,year,rows,schedule):
    assert eligible(rules,target,rows,year,schedule)

def graduation(rules,rows,requirement):
    return next(x for x in check_graduation(rules,{},rows) if x["requirement"]==requirement)

# QA-017: same language in consecutive years, p.6 and p.37.
@pytest.mark.parametrize("rows,met",[
    ([row("4410","A",9),row("4110","A",10)],False),
    ([row("4410","A",9),row("4420","A",11)],False),
    ([row("4410","A",9),row("4420","A",10)],True),
])
def test_language_graduation(rules,rows,met):
    assert (graduation(rules,rows,"World Language")["status"]=="met")==met

# QA-018/019: total must not convert zero credits to five; include valid synthetic PE.
@pytest.mark.parametrize("rows,expected",[
    ([row("ZZZ","A",credits=0)],0),
    ([row("210H","A",credits=0)],0),
    ([row("PE9-1","A",credits=1.25)],1.25),
    ([row("210H","A",credits=5)],5),
])
def test_graduation_total_credit(rules,rows,expected):
    assert graduation(rules,rows,"Total Credits")["earned"]==expected

# QA-020: annual minimum, not just cumulative.
@pytest.mark.parametrize("annual,met",[
    ([5,5,5,0],False),([5,5,4,1],False),([3.75,3.75,3.75,3.75],True)])
def test_pe_annual_requirement(rules,annual,met):
    rows=[row("PE"+str(y),"A",y,credits=c) for y,c in zip(range(9,13),annual) if c]
    assert (graduation(rules,rows,"PE / Health")["status"]=="met")==met

# QA-021: no earning credit twice for the same course, p.5.
@pytest.mark.parametrize("first",["A","E"])
def test_repeat_course_one_earned_credit(first):
    rows=[row("210H",first,9,credits=5),row("210H","B",10,credits=5)]
    response=TestClient(app).post("/recommend",json={"student_grade":11,"transcript":rows})
    # Accept flag/reject or correct earned-credit total; preserve recovery from failure.
    assert (first=="A" and response.status_code==422) or (response.status_code==200 and response.json()["transcript_analysis"]["hs_credits_earned"]==5)
