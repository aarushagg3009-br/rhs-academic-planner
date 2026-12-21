"""Validate the overlay and exercise new language rules using the existing evaluator.
Usage: python validate_catalog_overlay.py /path/to/academic-planner
Does not edit files, call Claude, start a server, or apply the overlay.
"""
import copy, hashlib, json, sys
from pathlib import Path
from collections import Counter

HERE = Path(__file__).resolve().parent
overlay = json.loads((HERE / "RHS_catalog_classification_2026-2027.json").read_text())
project = Path(sys.argv[1] if len(sys.argv)>1 else ".").resolve()
base_path = project / "RHS_POS_2026-2027_rules.json"
base = json.loads(base_path.read_text())
old = {c["course_code"]: c for c in base["courses"]}
existing = overlay["existing_course_updates"]
new = overlay["new_courses"]
variants = overlay["credit_variants"]
all_codes = [x["course_code"] for x in existing+new+variants]
checks=Counter()
def check(condition, group, message):
    if not condition:
        raise AssertionError(f"{group}: {message}")
    checks[group]+=1

check(len(all_codes)==len(set(all_codes)), "inventory", "duplicate codes")
check(len(all_codes)==overlay["summary"]["total_records_after_integration"],"inventory","summary mismatch")
check({x["course_code"] for x in existing}==set(old),"inventory","baseline code set differs; rebase overlay before applying")
if hashlib.sha256(base_path.read_bytes()).hexdigest()!=overlay["source"]["baseline_rules_sha256"]:
    print("WARNING: baseline rules hash differs; inspect existing rules and never overwrite subsequent changes.")
for e in existing:
    check(set(e)=={"course_code","metadata"},"inventory",f"existing record changes business rules: {e['course_code']}")
for c in new+variants:
    code=c["course_code"]
    check(c["credits"]>=0,"metadata",f"{code} invalid credit")
    check(c["level"] in ("CP","Honors","AP","Enriched",None),"metadata",f"{code} invalid level")
    check(c["grade_levels"] is None or set(c["grade_levels"])<=set(range(9,13)),"metadata",f"{code} invalid grade levels")
    check(c["validation_tier"] in ("full","partial","catalog_only"),"metadata",f"{code} invalid tier")
    check(c["source"]["pdf_page"] in range(1,73),"metadata",f"{code} source page")
    check(c["prerequisites"] is not None or c["recommendation_mode"]!="validated_pathway","safety",f"{code} unknown prereq auto recommended")
    if c["grading"]=="pass_fail":
        check(c["constraints"].get("excluded_from_gpa") is True,"safety",f"{code} pass/fail included in GPA")
    if c["validation_tier"]=="catalog_only":
        check(c["recommendation_mode"] in ("manual_only","placement_only"),"safety",f"{code} catalog-only auto recommendation")
    def walk(n):
        if n is None: return
        for k in n.get("course_codes",[]):
            check(k in set(all_codes),"references",f"{code} refers to missing course {k}")
        for q in n.get("conditions",[]): walk(q)
    walk(c["prerequisites"])
for c in variants:
    check(c["parent_course_code"] in all_codes,"references",f"{c['course_code']} missing parent code")
    check(c["credits"] in (2,4) and c["mutually_exclusive_with_parent_in_same_year"],"safety",f"{c['course_code']} invalid variant")
by_code={c["course_code"]:c for c in new}
check(by_code["6179"]["constraints"]["fulfills"]==[],"safety","Unified Leadership II incorrectly counts for career credit")
check(by_code["R6102"]["credits"]==2.5 and "financial_literacy" in by_code["R6102"]["constraints"]["fulfills"],"safety","summer financial literacy")
for c in new:
    if "rotation" in c:
        r=c["rotation"]
        check(r["anchor_school_year_start"]==2026 and r["anchor_cycle_label"]=="A","rotation_config",c["course_code"])
        check(c["constraints"]["biannual_parity"] == ("even" if r["cycle_label"]=="A" else "odd"),"rotation_config",c["course_code"])
for code in ("4412H","4422H","3034","2543","0276","0278","0279"):
    check(by_code[code]["recommendation_mode"]=="placement_only","safety",f"{code} is not ordinary selection")
# Exercise only the ten new language rule trees in isolation, without inserting
# catalog-only entries into the real planner. Test 9-12 is a temporary general
# age range for these evaluator unit checks, not a source-certified grade range.
sys.path.insert(0,str(project))
from evaluator import evaluate
rules=copy.deepcopy(base)
lang=[c for c in new if c["recommendation_mode"]=="validated_pathway"]
for c in lang:
    test_record={k:copy.deepcopy(c[k]) for k in ("course_code","name","department","level","credits","duration","prerequisites","constraints")}
    test_record["grade_levels"]=[9,10,11,12]
    rules["courses"].append(test_record)
grade_bounds={"C-":("D+","C-","C"),"B-":("C+","B-","B"),"A-":("B+","A-","A")}
for c in lang:
    code=c["course_code"]
    check(not evaluate(rules,[],code,12)["eligible"],"evaluator_boundaries",f"{code} no prereq history")
    node=c["prerequisites"]
    for branch in node.get("conditions",[node]):
        for prior in branch["course_codes"]:
            for mark,expected in zip(grade_bounds[branch["label"]],(False,True,True)):
                result=evaluate(rules,[{"course_code":prior,"grade_level":11,"grade":mark,"status":"completed"}],code,12)
                check(result["eligible"]==expected,"evaluator_boundaries",f"{code} prior {prior} {mark}: expected {expected}, got {result}")
# This runner validates configuration and evaluator rule trees, not runtime
# overlay integration, school-year rotation enforcement, scheduling or UI.
for k,n in checks.items(): print(f"{k}: {n} PASS")
print(f"TOTAL: {sum(checks.values())} PASS")
