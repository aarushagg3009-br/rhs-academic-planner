"""
Unit tests for the WAMS Grade-8 catalog integration (wams_catalog.py).

Pure logic — no server, no network, no Claude API. Verifies code/name/alias
matching, leading-zero preservation, the Ridge placement mapping, and the
explicit no-merge rule (distinct Grade-8 courses must never collapse together).
"""
import wams_catalog as w


# --- Matching by school course code (leading zeros preserved) -----------------

def test_match_by_code_preserves_leading_zeros():
    assert w.match("081", None)["course_name"] == "FRENCH 08"
    assert w.match("084B", None)["course_name"] == "SPANISH 1B"
    # A code without its leading zero must NOT match a different course.
    assert w.match("81", None) is None


def test_match_by_canonical_name():
    assert w.match(None, "Accelerated Algebra I")["school_course_code"] == "583"


def test_match_by_alias():
    # Aliases resolve to the same canonical course.
    hit = w.match(None, "Algebra 1-08")
    assert hit is not None
    assert hit["school_course_code"] == "581"


def test_unidentified_record_returns_none():
    assert w.match("ZZZ", "Mystery Club") is None


# --- The explicit no-merge rule ----------------------------------------------

def test_english_and_language_arts_are_distinct():
    eng = w.normalize_record("480", "English 08")
    la = w.normalize_record("380", "Language Arts 08")
    assert eng["planner_code"] == "ENG8"
    assert la["planner_code"] == "LA8"
    assert eng["planner_code"] != la["planner_code"]


def test_algebra_and_accelerated_algebra_are_distinct():
    alg = w.normalize_record("581", "Algebra I-08")
    acc = w.normalize_record("583", "Accelerated Algebra I")
    assert alg["planner_code"] == "ALGEBRA_I_8"
    assert acc["planner_code"] == "MS-ALG-ACC"
    assert alg["planner_code"] != acc["planner_code"]


def test_spanish_08_and_spanish_1b_are_distinct():
    sp = w.normalize_record("084", "Spanish 08")
    sp1b = w.normalize_record("084B", "Spanish 1B")
    assert sp["planner_code"] == "SPAN_8"
    assert sp1b["planner_code"] == "MS-SP8B"
    assert sp["planner_code"] != sp1b["planner_code"]


# --- Placement mapping --------------------------------------------------------

def test_placement_codes_cover_core_subjects():
    expect = {
        "380": "LA8", "480": "ENG8", "580": "MS-MTH", "581": "ALGEBRA_I_8",
        "583": "MS-ALG-ACC", "584": "MS-GEO-8", "780": "SCI8", "880": "SS8",
        "081": "FR_8", "083": "LATIN_8", "084": "SPAN_8", "084B": "MS-SP8B", "685": "MS-PE",
    }
    for code, planner in expect.items():
        assert w.planner_code(code) == planner, code


def test_matched_but_unmapped_courses_keep_no_placement():
    # Italian 08 exists in the catalog but has no Ridge placement equivalent —
    # matched, yet planner_code is None (flagged, not merged). Geometry 08 (584),
    # by contrast, now maps to MS-GEO-8 (Honors Algebra II route).
    ita = w.normalize_record("082", "Italian 08")
    assert ita["matched"] is True and ita["planner_code"] is None
    geo = w.normalize_record("584", "Geometry 08")
    assert geo["matched"] is True and geo["planner_code"] == "MS-GEO-8"


# --- normalize_record contract ------------------------------------------------

def test_normalize_unmatched_keeps_input_for_correction():
    r = w.normalize_record("", "Mystery Club")
    assert r["matched"] is False
    assert r["planner_code"] is None
    assert r["canonical_name"] == "Mystery Club"   # never discarded


def test_normalize_prefers_code_over_name():
    # Code wins even when the name would match a different course.
    r = w.normalize_record("480", "Language Arts 08")
    assert r["wams_code"] == "480"
    assert r["planner_code"] == "ENG8"


# --- Suggestion list ----------------------------------------------------------

def test_grade8_courses_returns_full_catalog():
    rows = w.grade8_courses()
    assert len(rows) == 34
    # Every row carries a name and the fields the frontend datalist needs.
    for r in rows:
        assert r["name"]
        assert "planner_code" in r and "wams_code" in r and "aliases" in r


def test_is_middle_school_grade():
    assert w.is_middle_school_grade(8) is True
    assert w.is_middle_school_grade(6) is True
    assert w.is_middle_school_grade(9) is False
    assert w.is_middle_school_grade(None) is False
    assert w.is_middle_school_grade("nope") is False
