"""Per-sub-test verification for WAMS 02, 03, 05 (the second batch)."""
from __future__ import annotations

import base64
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

from recommender_api import parse_transcript, ParseTranscriptRequest  # noqa: E402
from qa.qa_regression import run_fixture  # noqa: E402

SUITE = ROOT / "sample_transcripts" / "WAMS_grade8_regression_suite"
_results: list[tuple[str, bool, str]] = []


def chk(tid, ok, detail=""):
    _results.append((tid, bool(ok), detail))


def parse(pdf):
    data = base64.standard_b64encode((SUITE / pdf).read_bytes()).decode()
    return parse_transcript(ParseTranscriptRequest(files=[{"name": pdf, "data": data}]))


def row(cs, code):
    return next((c for c in cs if str(c.get("course_code", "")).upper() == code), None)


def plan_for(cs):
    tx = [{"course_code": c["course_code"], "name": c.get("name", ""), "grade": c.get("grade", ""),
           "grade_level": 8, "status": c.get("status", "completed"), "credits": 0} for c in cs]
    return run_fixture({"student_grade": 9, "target_tier": "top20_30"}, tx)


def elig(pl, slot="math"):
    return {r["course_code"] for r in pl["plan"]["grade_9"][slot] if r["eligible"]}


def wams_02():
    cs = parse("WAMS_02_completed.pdf")["courses"]
    chk("WAMS-02-01", {c["grade_level"] for c in cs} == {8} and len(cs) == 10, f"{len(cs)}")
    a = row(cs, "581")
    chk("WAMS-02-02", a and a["grade"] == "A" and "algebra i" in a["name"].lower(), str(a and (a["course_code"], a["grade"])))
    sp = row(cs, "084B")
    chk("WAMS-02-04", sp and "spanish 1b" in sp["name"].lower() and sp["course_code"] == "084B", str(sp and sp["course_code"]))
    pl = plan_for(cs)
    e = elig(pl)
    # 02-07: final A → Honors(304H), Enriched(3045), CP(3040) all eligible
    chk("WAMS-02-07", {"304H", "3045", "3040"} <= e, f"elig={sorted(e)}")
    chk("WAMS-02-05", pl["credits"]["earned"] == 0.0, f"earned={pl['credits']['earned']}")


def wams_03():
    cs = parse("WAMS_03_completed.pdf")["courses"]
    chk("WAMS-03-01", {c["grade_level"] for c in cs} == {8} and len(cs) == 10, f"{len(cs)}")
    g = row(cs, "584")
    chk("WAMS-03-02", g and g["grade"] == "B-" and "geometry" in g["name"].lower(), str(g and (g["course_code"], g["grade"])))
    fr = row(cs, "081")
    chk("WAMS-03-04", fr and "french" in fr["name"].lower() and fr["course_code"] == "081", str(fr and fr["course_code"]))
    pl = plan_for(cs)
    e = elig(pl)
    # 03-07: Geometry 08 final B- → Honors Algebra II (306H) eligible
    chk("WAMS-03-07", "306H" in e, f"math_elig={sorted(e)}")
    chk("WAMS-03-05", pl["credits"]["earned"] == 0.0, f"earned={pl['credits']['earned']}")


def wams_05():
    res = parse("WAMS_05_current.pdf")
    cs = res["courses"]
    chk("WAMS-05-01", {c["grade_level"] for c in cs} == {8} and len(cs) == 11, f"{len(cs)}")
    a = row(cs, "581")
    chk("WAMS-05-02", a and a.get("mp_grades", [""])[0] == "C" and a.get("status") == "in_progress"
        and a.get("provisional_grade") is True, str(a and (a["course_code"], a.get("mp_grades"), a.get("status"))))
    lat = row(cs, "083")
    chk("WAMS-05-04", lat and "latin" in lat["name"].lower() and lat["course_code"] == "083", str(lat and lat["course_code"]))
    pl = plan_for(cs)
    e = elig(pl)
    # 05-07: at MP1 C, repeat Algebra I (3020 present), no confirmed Geometry placement
    chk("WAMS-05-07", "3020" in e and not ({"304H", "3040", "3045"} & e), f"math_elig={sorted(e)}")
    chk("WAMS-05-05", pl["credits"]["earned"] == 0.0, f"earned={pl['credits']['earned']}")


def main():
    wams_02(); wams_03(); wams_05()
    npass = sum(1 for _, ok, _ in _results if ok)
    for tid, ok, detail in _results:
        print(f"  [{'PASS' if ok else 'FAIL'}] {tid}  {detail if not ok else ''}")
    print(f"\n==== {npass}/{len(_results)} PASS ====")
    return 0 if npass == len(_results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
