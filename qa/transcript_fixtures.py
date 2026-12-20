"""
transcript_fixtures.py
Load predefined synthetic transcripts from JSON or CSV for QA / regression
testing — no AI-based PDF parsing required.

Fixture formats
---------------
JSON (full control, supports assertions):
    {
      "name": "T31 midyear",
      "student_grade": 11,
      "target_tier": "ivy_top10",
      "career_tracks": ["computer_science"],
      "preferred_language": "spanish",
      "selections": {"grade_11": {"math": "3070"}},
      "courses": [
        {"course_code":"120H","name":"Honors Biology","grade":"A",
         "grade_level":9,"status":"completed","credits":6,"exam_taken":false}
      ],
      "expect": {                     # optional — all keys optional
        "hs_credits_earned": 72,
        "rhs_gpa_weighted": 3.968,
        "rhs_gpa_unweighted": 3.329,
        "latest_completed_grade": 10,
        "planning_start_grade": 11,
        "eligible": {"grade_11": {"science": "140A"}},     # top eligible per slot
        "not_eligible": {"grade_11": {"science": ["130A"]}},
        "graduation": {"Science": "met", "Financial Literacy": "not_met"}
      }
    }

CSV (quick course lists — header row required):
    course_code,name,grade,grade_level,status,exam_taken,credits
    120H,Honors Biology,A,9,completed,false,6
  A companion "# key: value" comment line or sidecar <file>.meta.json can set
  student_grade / target_tier / etc.; otherwise sensible defaults are used.
"""
from __future__ import annotations

import csv
import json
import io
from pathlib import Path

_DEFAULT_PROFILE = {
    "student_grade": None,          # inferred from latest grade level if None
    "target_tier": "state_flagship",
    "career_tracks": [],
    "preferred_language": None,
    "selections": None,
}

_TRUE = {"1", "true", "yes", "y", "taken", "t"}


def _coerce_course(row: dict) -> dict:
    out = {
        "course_code": str(row.get("course_code", "")).strip().upper(),
        "name": str(row.get("name", "")).strip(),
        "grade": str(row.get("grade", "")).strip().upper(),
    }
    try:
        out["grade_level"] = int(row.get("grade_level") or 9)
    except (TypeError, ValueError):
        out["grade_level"] = 9
    status = str(row.get("status", "completed")).strip().lower()
    out["status"] = "in_progress" if status == "in_progress" else "completed"
    exam = row.get("exam_taken")
    out["exam_taken"] = str(exam).strip().lower() in _TRUE if exam not in (None, "") else False
    cr = row.get("credits")
    try:
        out["credits"] = float(cr) if cr not in (None, "") else None
    except (TypeError, ValueError):
        out["credits"] = None
    return out


def load_csv(text: str) -> list[dict]:
    """Parse CSV transcript text into a list of course dicts."""
    # Drop leading comment lines (starting with #) before the header.
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    reader = csv.DictReader(io.StringIO("\n".join(lines)))
    return [_coerce_course(r) for r in reader if (r.get("course_code") or "").strip()]


def _csv_meta(text: str) -> dict:
    """Extract '# key: value' comment lines from CSV as profile overrides."""
    meta = {}
    for ln in text.splitlines():
        s = ln.strip()
        if s.startswith("#") and ":" in s:
            k, _, v = s[1:].partition(":")
            meta[k.strip()] = v.strip()
    return meta


def load_fixture(path: str | Path) -> tuple[dict, list[dict], dict]:
    """
    Load a fixture file. Returns (profile, courses, expect).

    profile keys: student_grade, target_tier, career_tracks,
                  preferred_language, selections
    """
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    profile = dict(_DEFAULT_PROFILE)
    expect: dict = {}

    if path.suffix.lower() == ".json":
        data = json.loads(text)
        courses = [_coerce_course(c) for c in data.get("courses", [])]
        for k in profile:
            if k in data:
                profile[k] = data[k]
        profile["name"] = data.get("name", path.stem)
        expect = data.get("expect", {}) or {}
    else:  # CSV
        courses = load_csv(text)
        meta = _csv_meta(text)
        # sidecar <file>.meta.json
        sidecar = path.with_suffix(".meta.json")
        if sidecar.exists():
            meta.update(json.loads(sidecar.read_text(encoding="utf-8")))
        if "student_grade" in meta:
            profile["student_grade"] = int(meta["student_grade"])
        for k in ("target_tier", "preferred_language"):
            if k in meta:
                profile[k] = meta[k]
        if "career_tracks" in meta:
            profile["career_tracks"] = [t.strip() for t in str(meta["career_tracks"]).split("|") if t.strip()]
        profile["name"] = meta.get("name", path.stem)

    # Infer the planning grade if not given: one above the highest HS grade.
    if profile["student_grade"] is None:
        hs = [c["grade_level"] for c in courses if c["grade_level"] >= 9]
        profile["student_grade"] = min(max(hs, default=8) + 1, 12)

    return profile, courses, expect
