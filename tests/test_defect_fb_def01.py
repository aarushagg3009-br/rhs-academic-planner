"""
Regression tests for FB-DEF-01: feedback forms share submission state.

After a successful submission through either the inline form or the modal,
the other form must also be locked out and no second POST should be possible
in the same page session.
"""
from pathlib import Path

import pytest


HTML_PATH = Path(__file__).resolve().parents[1] / "frontend" / "index.html"


@pytest.fixture(scope="module")
def html():
    return HTML_PATH.read_text()


# ---------------------------------------------------------------------------
# Shared state variables
# ---------------------------------------------------------------------------

def test_fb_def01_shared_submitted_flag_declared(html):
    """_feedbackSubmitted must be declared as a shared variable (not form-local)."""
    assert "let _feedbackSubmitted" in html, (
        "FB-DEF-01: _feedbackSubmitted not declared — shared submission flag is missing."
    )


def test_fb_def01_shared_inflight_flag_declared(html):
    """_feedbackInFlight must be declared as a shared in-flight guard."""
    assert "let _feedbackInFlight" in html, (
        "FB-DEF-01: _feedbackInFlight not declared — shared in-flight guard is missing."
    )


def test_fb_def01_no_independent_fmsubmitted(html):
    """The old independent fmSubmitted flag must be removed."""
    assert "let fmSubmitted" not in html, (
        "FB-DEF-01: let fmSubmitted still present — modal has its own independent state "
        "which breaks cross-form locking."
    )


# ---------------------------------------------------------------------------
# Shared success handler
# ---------------------------------------------------------------------------

def test_fb_def01_apply_feedback_success_function_exists(html):
    """_applyFeedbackSuccess() must exist as the single success path for both forms."""
    assert "function _applyFeedbackSuccess()" in html, (
        "FB-DEF-01: _applyFeedbackSuccess() not found — unified success handler is missing."
    )


def test_fb_def01_success_handler_sets_submitted_flag(html):
    """_applyFeedbackSuccess must set _feedbackSubmitted = true."""
    fn_start = html.find("function _applyFeedbackSuccess()")
    fn_end   = html.find("\n  function ", fn_start + 1)
    fn_body  = html[fn_start:fn_end] if fn_end > fn_start else html[fn_start:]
    assert "_feedbackSubmitted = true" in fn_body, (
        "FB-DEF-01: _applyFeedbackSuccess does not set _feedbackSubmitted = true."
    )


def test_fb_def01_success_handler_hides_inline_button(html):
    """_applyFeedbackSuccess must hide the inline feedback-btn to show success state."""
    fn_start = html.find("function _applyFeedbackSuccess()")
    fn_end   = html.find("\n  function ", fn_start + 1)
    fn_body  = html[fn_start:fn_end] if fn_end > fn_start else html[fn_start:]
    assert "feedback-btn" in fn_body, (
        "FB-DEF-01: _applyFeedbackSuccess does not update the inline feedback-btn."
    )


def test_fb_def01_success_handler_hides_modal_button(html):
    """_applyFeedbackSuccess must hide the modal fm-submit-btn to show success state."""
    fn_start = html.find("function _applyFeedbackSuccess()")
    fn_end   = html.find("\n  function ", fn_start + 1)
    fn_body  = html[fn_start:fn_end] if fn_end > fn_start else html[fn_start:]
    assert "fm-submit-btn" in fn_body, (
        "FB-DEF-01: _applyFeedbackSuccess does not update the modal fm-submit-btn."
    )


def test_fb_def01_success_handler_updates_both_msg_divs(html):
    """_applyFeedbackSuccess must write success messages to both feedback-msg and fm-msg."""
    fn_start = html.find("function _applyFeedbackSuccess()")
    fn_end   = html.find("\n  function ", fn_start + 1)
    fn_body  = html[fn_start:fn_end] if fn_end > fn_start else html[fn_start:]
    assert "feedback-msg" in fn_body, (
        "FB-DEF-01: _applyFeedbackSuccess does not update inline feedback-msg."
    )
    assert "fm-msg" in fn_body, (
        "FB-DEF-01: _applyFeedbackSuccess does not update modal fm-msg."
    )


# ---------------------------------------------------------------------------
# Scenario A: modal submission followed by inline submission
# _feedbackSubmitted is set by modal → inline submitFeedback() must bail out
# ---------------------------------------------------------------------------

def test_fb_def01_inline_submit_checks_shared_submitted_flag(html):
    """submitFeedback() must check _feedbackSubmitted before proceeding."""
    fn_start = html.find("async function submitFeedback()")
    fn_end   = html.find("\n  ", html.find("\n  async function submitFeedbackModal", fn_start))
    fn_body  = html[fn_start:fn_end] if fn_end > fn_start else html[fn_start:fn_start + 600]
    assert "_feedbackSubmitted" in fn_body, (
        "FB-DEF-01: submitFeedback() does not check _feedbackSubmitted — "
        "inline form accepts a second submission after modal already succeeded."
    )


def test_fb_def01_inline_submit_calls_apply_success(html):
    """submitFeedback() must call _applyFeedbackSuccess() on success (not update its own UI only)."""
    fn_start = html.find("async function submitFeedback()")
    fn_end   = html.find("\n  async function submitFeedbackModal", fn_start)
    fn_body  = html[fn_start:fn_end] if fn_end > fn_start else html[fn_start:]
    assert "_applyFeedbackSuccess()" in fn_body, (
        "FB-DEF-01: submitFeedback() does not call _applyFeedbackSuccess() — "
        "inline success does not lock the modal form."
    )


# ---------------------------------------------------------------------------
# Scenario B: inline submission followed by modal submission
# _feedbackSubmitted is set by inline → submitFeedbackModal() must bail out
# ---------------------------------------------------------------------------

def test_fb_def01_modal_submit_checks_shared_submitted_flag(html):
    """submitFeedbackModal() must check _feedbackSubmitted before proceeding."""
    fn_start = html.find("async function submitFeedbackModal()")
    fn_end   = html.find("\n  function showErr", fn_start)
    fn_body  = html[fn_start:fn_end] if fn_end > fn_start else html[fn_start:fn_start + 600]
    assert "_feedbackSubmitted" in fn_body, (
        "FB-DEF-01: submitFeedbackModal() does not check _feedbackSubmitted — "
        "modal form accepts a second submission after inline already succeeded."
    )


def test_fb_def01_modal_submit_calls_apply_success(html):
    """submitFeedbackModal() must call _applyFeedbackSuccess() on success."""
    fn_start = html.find("async function submitFeedbackModal()")
    fn_end   = html.find("\n  function showErr", fn_start)
    fn_body  = html[fn_start:fn_end] if fn_end > fn_start else html[fn_start:]
    assert "_applyFeedbackSuccess()" in fn_body, (
        "FB-DEF-01: submitFeedbackModal() does not call _applyFeedbackSuccess() — "
        "modal success does not lock the inline form."
    )


# ---------------------------------------------------------------------------
# Scenario C: rapid double-click — exactly one POST
# _feedbackInFlight set before fetch; both functions check it at entry
# ---------------------------------------------------------------------------

def test_fb_def01_inline_submit_checks_inflight_flag(html):
    """submitFeedback() must gate on _feedbackInFlight to block concurrent POSTs."""
    fn_start = html.find("async function submitFeedback()")
    fn_end   = html.find("\n  async function submitFeedbackModal", fn_start)
    fn_body  = html[fn_start:fn_end] if fn_end > fn_start else html[fn_start:]
    assert "_feedbackInFlight" in fn_body, (
        "FB-DEF-01: submitFeedback() does not check _feedbackInFlight — "
        "rapid double-click can fire two simultaneous POSTs."
    )


def test_fb_def01_modal_submit_checks_inflight_flag(html):
    """submitFeedbackModal() must gate on _feedbackInFlight to block concurrent POSTs."""
    fn_start = html.find("async function submitFeedbackModal()")
    fn_end   = html.find("\n  function showErr", fn_start)
    fn_body  = html[fn_start:fn_end] if fn_end > fn_start else html[fn_start:]
    assert "_feedbackInFlight" in fn_body, (
        "FB-DEF-01: submitFeedbackModal() does not check _feedbackInFlight — "
        "concurrent cross-form submission can fire two POSTs."
    )


def test_fb_def01_inflight_set_before_fetch_inline(html):
    """submitFeedback() must set _feedbackInFlight = true before the fetch call."""
    fn_start = html.find("async function submitFeedback()")
    fn_end   = html.find("\n  async function submitFeedbackModal", fn_start)
    fn_body  = html[fn_start:fn_end] if fn_end > fn_start else html[fn_start:]
    inflight_pos = fn_body.find("_feedbackInFlight = true")
    fetch_pos    = fn_body.find("await fetch(")
    assert inflight_pos != -1, "FB-DEF-01: _feedbackInFlight = true not set in submitFeedback()."
    assert inflight_pos < fetch_pos, (
        "FB-DEF-01: submitFeedback() sets _feedbackInFlight after the fetch — race condition."
    )


def test_fb_def01_inflight_set_before_fetch_modal(html):
    """submitFeedbackModal() must set _feedbackInFlight = true before the fetch call."""
    fn_start = html.find("async function submitFeedbackModal()")
    fn_end   = html.find("\n  function showErr", fn_start)
    fn_body  = html[fn_start:fn_end] if fn_end > fn_start else html[fn_start:]
    inflight_pos = fn_body.find("_feedbackInFlight = true")
    fetch_pos    = fn_body.find("await fetch(")
    assert inflight_pos != -1, "FB-DEF-01: _feedbackInFlight = true not set in submitFeedbackModal()."
    assert inflight_pos < fetch_pos, (
        "FB-DEF-01: submitFeedbackModal() sets _feedbackInFlight after the fetch — race condition."
    )


# ---------------------------------------------------------------------------
# Scenario D: network failure followed by successful retry
# catch blocks must reset _feedbackInFlight so the user can try again
# ---------------------------------------------------------------------------

def test_fb_def01_inflight_reset_on_failure_inline(html):
    """submitFeedback() catch block must reset _feedbackInFlight = false to allow retry."""
    fn_start = html.find("async function submitFeedback()")
    fn_end   = html.find("\n  async function submitFeedbackModal", fn_start)
    fn_body  = html[fn_start:fn_end] if fn_end > fn_start else html[fn_start:]
    catch_pos  = fn_body.find("} catch")
    reset_pos  = fn_body.find("_feedbackInFlight = false", catch_pos)
    assert catch_pos != -1, "FB-DEF-01: submitFeedback() has no catch block."
    assert reset_pos != -1, (
        "FB-DEF-01: submitFeedback() catch does not reset _feedbackInFlight = false — "
        "a network failure permanently locks the form, preventing retry."
    )


def test_fb_def01_inflight_reset_on_failure_modal(html):
    """submitFeedbackModal() catch block must reset _feedbackInFlight = false to allow retry."""
    fn_start = html.find("async function submitFeedbackModal()")
    fn_end   = html.find("\n  function showErr", fn_start)
    fn_body  = html[fn_start:fn_end] if fn_end > fn_start else html[fn_start:]
    catch_pos  = fn_body.find("} catch")
    reset_pos  = fn_body.find("_feedbackInFlight = false", catch_pos)
    assert catch_pos != -1, "FB-DEF-01: submitFeedbackModal() has no catch block."
    assert reset_pos != -1, (
        "FB-DEF-01: submitFeedbackModal() catch does not reset _feedbackInFlight = false — "
        "a network failure permanently locks the modal, preventing retry."
    )


def test_fb_def01_submitted_flag_not_reset_on_failure_inline(html):
    """_feedbackSubmitted must NOT be reset on failure — only in-flight guard resets."""
    fn_start = html.find("async function submitFeedback()")
    fn_end   = html.find("\n  async function submitFeedbackModal", fn_start)
    fn_body  = html[fn_start:fn_end] if fn_end > fn_start else html[fn_start:]
    catch_start = fn_body.find("} catch")
    catch_body  = fn_body[catch_start:]
    # _feedbackSubmitted = true only appears in _applyFeedbackSuccess, never in catch
    assert "_feedbackSubmitted = true" not in catch_body, (
        "FB-DEF-01: submitFeedback() catch erroneously sets _feedbackSubmitted = true."
    )
    # Also must not _reset_ it on failure (would re-enable after a successful submission)
    assert "_feedbackSubmitted = false" not in catch_body, (
        "FB-DEF-01: submitFeedback() catch resets _feedbackSubmitted — "
        "this would let a user resubmit after a previous session's success + a transient failure."
    )


# ---------------------------------------------------------------------------
# Plan-regeneration resets both forms
# ---------------------------------------------------------------------------

def test_fb_def01_plan_reset_clears_shared_flags(html):
    """When a new plan is generated, both _feedbackSubmitted and _feedbackInFlight must reset."""
    assert "_feedbackSubmitted = false" in html, (
        "FB-DEF-01: plan-generation reset does not clear _feedbackSubmitted — "
        "new plan would inherit the submitted state from the previous plan."
    )
    assert "_feedbackInFlight  = false" in html or "_feedbackInFlight = false" in html, (
        "FB-DEF-01: plan-generation reset does not clear _feedbackInFlight."
    )


def test_fb_def01_open_modal_checks_shared_flag(html):
    """openFeedbackModal() must branch on _feedbackSubmitted, not the removed fmSubmitted."""
    fn_start = html.find("function openFeedbackModal()")
    fn_end   = html.find("\n  function closeFeedbackModal", fn_start)
    fn_body  = html[fn_start:fn_end] if fn_end > fn_start else html[fn_start:]
    assert "_feedbackSubmitted" in fn_body, (
        "FB-DEF-01: openFeedbackModal() does not check _feedbackSubmitted — "
        "modal resets its UI even after a successful inline submission."
    )
    assert "fmSubmitted" not in fn_body, (
        "FB-DEF-01: openFeedbackModal() still references the removed fmSubmitted variable."
    )
