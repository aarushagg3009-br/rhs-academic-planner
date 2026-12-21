"""
Tests for the /parse-transcript WAMS Grade-8 path.

The Claude call is MOCKED (httpx.post is monkeypatched) so these run with no
network and no Claude API key — they exercise only our normalization/validation
logic on a canned "Claude" response.
"""
import json

import httpx
import pytest

import recommender_api


def _mock_claude(courses: list[dict], monkeypatch):
    """Patch httpx.post so /parse-transcript gets `courses` back as Claude output."""
    payload = {"content": [{"text": json.dumps(courses)}]}

    class _Resp:
        status_code = 200

        def json(self):
            return payload

    def _fake_post(*args, **kwargs):
        return _Resp()

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(recommender_api.httpx, "post", _fake_post)


# Genuinely valid synthetic PDF accepted by pypdf: header + xref + startxref + %%EOF.
# Content is irrelevant — the provider is monkeypatched and returns synthetic JSON.
_MIN_PDF_B64 = (
    "JVBERi0xLjQKMSAwIG9iago8PC9UeXBlIC9DYXRhbG9nIC9QYWdlcyAyIDAgUj4+CmVuZG9iagoy"
    "IDAgb2JqCjw8L1R5cGUgL1BhZ2VzIC9LaWRzIFtdIC9Db3VudCAwPj4KZW5kb2JqCnhyZWYKMCAz"
    "CjAwMDAwMDAwMDAgNjU1MzUgZiAKMDAwMDAwMDAwOSAwMDAwMCBuIAowMDAwMDAwMDU4IDAwMDAw"
    "IG4gCnRyYWlsZXIKPDwvU2l6ZSAzIC9Sb290IDEgMCBSPj4Kc3RhcnR4cmVmCjExMAolJUVPRg=="
)
_BODY = {"files": [{"name": "wams.pdf", "data": _MIN_PDF_B64}]}


def _by_code(result):
    return {c["course_code"]: c for c in result["courses"]}


@pytest.mark.asyncio
async def test_courses_grade8_endpoint(client):
    r = await client.get("/courses/grade8")
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) == 34
    by_code = {c["course_code"]: c for c in rows}
    # Leading zeros preserved in the WAMS school code exposed to the datalist.
    assert "081" in by_code and by_code["081"]["planner_code"] == "FR_8"
    assert "084B" in by_code and by_code["084B"]["planner_code"] == "MS-SP8B"
    assert all(8 in c["grade_levels"] for c in rows)


@pytest.mark.asyncio
async def test_drops_grade_6_and_7_keeps_grade_8(client, monkeypatch):
    _mock_claude([
        {"course_code": "280", "name": "Math 06",     "grade": "A", "grade_level": 6, "credits": 0},
        {"course_code": "480", "name": "English 07",   "grade": "B", "grade_level": 7, "credits": 0},
        {"course_code": "480", "name": "English 08",   "grade": "A-", "grade_level": 8, "credits": 0},
        {"course_code": "581", "name": "Algebra I-08", "grade": "A", "grade_level": 8, "credits": 0},
    ], monkeypatch)

    r = await client.post("/parse-transcript", json=_BODY)
    assert r.status_code == 200
    data = r.json()
    grade_levels = {c["grade_level"] for c in data["courses"]}
    assert grade_levels == {8}, "Grade 6/7 records must be ignored entirely"
    codes = _by_code(data)
    # Displayed code is the WAMS school code; the planner code is carried alongside.
    assert "480" in codes and codes["480"]["planner_code"] == "ENG8"
    assert "581" in codes and codes["581"]["planner_code"] == "ALGEBRA_I_8"


@pytest.mark.asyncio
async def test_distinct_courses_not_merged(client, monkeypatch):
    _mock_claude([
        {"course_code": "480",  "name": "English 08",          "grade": "A", "grade_level": 8, "credits": 0},
        {"course_code": "380",  "name": "Language Arts 08",     "grade": "A", "grade_level": 8, "credits": 0},
        {"course_code": "581",  "name": "Algebra I-08",         "grade": "A", "grade_level": 8, "credits": 0},
        {"course_code": "583",  "name": "Accelerated Algebra I","grade": "B", "grade_level": 8, "credits": 0},
        {"course_code": "084",  "name": "Spanish 08",           "grade": "A", "grade_level": 8, "credits": 0},
        {"course_code": "084B", "name": "Spanish 1B",           "grade": "A", "grade_level": 8, "credits": 0},
    ], monkeypatch)

    r = await client.post("/parse-transcript", json=_BODY)
    courses = r.json()["courses"]
    codes = {c["course_code"] for c in courses}
    planners = {c.get("planner_code") for c in courses}
    # WAMS school codes stay distinct...
    for expected in ("480", "380", "581", "583", "084", "084B"):
        assert expected in codes, f"{expected} should remain a distinct course"
    # ...and so do their planner equivalents (no two collapse together).
    for expected in ("ENG8", "LA8", "ALGEBRA_I_8", "MS-ALG-ACC", "SPAN_8", "MS-SP8B"):
        assert expected in planners, f"{expected} should remain distinct"
    assert len(codes) == 6, "no two Grade-8 courses should collapse together"


@pytest.mark.asyncio
async def test_leading_zeros_preserved_in_wams_code(client, monkeypatch):
    _mock_claude([
        {"course_code": "081", "name": "French 08", "grade": "A", "grade_level": 8, "credits": 0},
    ], monkeypatch)

    r = await client.post("/parse-transcript", json=_BODY)
    c = r.json()["courses"][0]
    assert c["wams_code"] == "081", "leading zero must be preserved"
    assert c["course_code"] == "081", "displayed code is the WAMS school code"
    assert c["planner_code"] == "FR_8"


@pytest.mark.asyncio
async def test_matched_no_placement_warns_but_keeps(client, monkeypatch):
    # Italian 08 (082) now maps to ITALIAN_8 — it has a Ridge placement equivalent.
    # Verify it is kept, matched, and carries the ITALIAN_8 planner code.
    _mock_claude([
        {"course_code": "082", "name": "Italian 08", "grade": "A", "grade_level": 8, "credits": 0},
    ], monkeypatch)

    r = await client.post("/parse-transcript", json=_BODY)
    data = r.json()
    assert any(c["course_code"] == "082" for c in data["courses"]), "kept as history"
    # 082 now has a planner code (ITALIAN_8); no wams_no_placement warning expected.
    c082 = next(c for c in data["courses"] if c["course_code"] == "082")
    assert c082.get("planner_code") == "ITALIAN_8"


@pytest.mark.asyncio
async def test_geometry_08_maps_to_honors_geometry(client, monkeypatch):
    # Geometry 08 (584) now confers the Honors Geometry route (MS-GEO-8),
    # unlocking Honors Algebra II — no longer a dead-end history record.
    _mock_claude([
        {"course_code": "584", "name": "Geometry 08", "grade": "B-", "grade_level": 8, "credits": 0},
    ], monkeypatch)

    r = await client.post("/parse-transcript", json=_BODY)
    c = next(x for x in r.json()["courses"] if x["course_code"] == "584")
    assert c["planner_code"] == "MS-GEO-8"
    assert not any(wn["type"] == "wams_no_placement" for wn in r.json().get("warnings", []))


@pytest.mark.asyncio
async def test_unmatched_course_not_discarded(client, monkeypatch):
    _mock_claude([
        {"course_code": "", "name": "Mystery Club", "grade": "P", "grade_level": 8, "credits": 0},
    ], monkeypatch)

    r = await client.post("/parse-transcript", json=_BODY)
    data = r.json()
    assert any("Mystery Club" in (c.get("name") or "") for c in data["courses"]), \
        "unidentified Grade-8 records must be kept for correction, not dropped"
    assert any(wn["type"] == "unmatched_course" for wn in data.get("warnings", []))


@pytest.mark.asyncio
async def test_in_progress_grade_8_allowed(client, monkeypatch):
    # Current 8th-grader mid-year: top grade level is 8, blank grade = in progress.
    _mock_claude([
        {"course_code": "480", "name": "English 08",   "grade": "A", "grade_level": 8, "credits": 0},
        {"course_code": "581", "name": "Algebra I-08", "grade": "",  "grade_level": 8, "credits": 0},
    ], monkeypatch)

    r = await client.post("/parse-transcript", json=_BODY)
    assert r.status_code == 200
    data = r.json()
    alg = next(c for c in data["courses"] if c["course_code"] == "581")
    assert alg.get("status") == "in_progress"
    # A blank grade on the current year must not be flagged as a missing-grade error.
    assert not any(wn["type"] == "missing_grade" and "Algebra" in wn["message"]
                   for wn in data.get("warnings", []))


@pytest.mark.asyncio
async def test_mp_grade_is_provisional_not_final(client, monkeypatch):
    # Current 8th-grader: only MP1 posted. MP1 must stay separate from the final
    # grade and be used for projected placement only (status in_progress).
    _mock_claude([
        {"course_code": "583", "name": "Accelerated Algebra I", "grade": "",
         "mp_grades": ["B-", "", "", ""], "grade_level": 8, "credits": 0},
    ], monkeypatch)

    r = await client.post("/parse-transcript", json=_BODY)
    c = next(x for x in r.json()["courses"] if x["course_code"] == "583")
    assert c["mp_grades"] == ["B-", "", "", ""]
    assert c["provisional_grade"] is True
    assert c["status"] == "in_progress"
    assert c["grade"] == "B-"           # provisional grade available for projection
    assert c["planner_code"] == "MS-ALG-ACC"
    assert any(wn["type"] == "provisional_placement" for wn in r.json().get("warnings", []))


@pytest.mark.asyncio
async def test_incomplete_grade_flagged_not_failing(client, monkeypatch):
    # An Incomplete 'I' with no posted grade must be flagged, never treated as F.
    _mock_claude([
        {"course_code": "780", "name": "Science 08", "grade": "",
         "mp_grades": ["I", "", "", ""], "grade_level": 8, "credits": 0},
    ], monkeypatch)

    r = await client.post("/parse-transcript", json=_BODY)
    data = r.json()
    sci = next(x for x in data["courses"] if x["course_code"] == "780")
    assert sci["grade"] == ""                  # 'I' is not a usable grade
    assert sci.get("provisional_grade") is not True
    assert any(wn["type"] == "incomplete_grade" for wn in data.get("warnings", []))
    assert not any(wn["type"] == "f_credits_earned" for wn in data.get("warnings", []))


@pytest.mark.asyncio
async def test_duplicate_grade8_row_merged(client, monkeypatch):
    # WAMS-06: an exact duplicate Math 08 row is deduplicated to one.
    _mock_claude([
        {"course_code": "580", "name": "Math 08", "grade": "",
         "mp_grades": ["B", "", "", ""], "grade_level": 8, "credits": 0},
        {"course_code": "580", "name": "Math 08", "grade": "",
         "mp_grades": ["B", "", "", ""], "grade_level": 8, "credits": 0},
    ], monkeypatch)

    r = await client.post("/parse-transcript", json=_BODY)
    data = r.json()
    math_rows = [c for c in data["courses"] if c["course_code"] == "580"]
    assert len(math_rows) == 1, "exact duplicate Math 08 should be merged to one row"
    assert any(wn["type"] == "exact_duplicate" for wn in data.get("warnings", []))
