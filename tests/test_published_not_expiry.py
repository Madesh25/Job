"""SCREEN-14 (21 Dec, PSI Polska on JustJoin IT): "Published: 18.12.2026" was read as the
closing date, so a live job posted on 19 Dec was skipped as Expired 2026-12-18."""

from datetime import date

from test_extract import JD, raw
from test_gates import REF, ext, row

from jobengine.screen.extract import SYSTEM_PROMPT, check_quotes, request_text
from jobengine.screen.gates import real_expiry, run_gates
from jobengine.screen.models import Quoted, ScreenResult
from jobengine.screen.runner import plan_props

PUBLISHED = JD + "\nPublished: 18.12.2026"
APPLY_BY = JD + "\nApply by 18.12.2026"
TODAY = date(2026, 12, 21)


def test_a_published_date_is_no_expiry():
    found, dropped = check_quotes(
        raw(expires={"value": "2026-12-18", "quote": "Published: 18.12.2026"}), PUBLISHED)
    assert found.expires_date is None and "expires" in dropped


def test_a_stated_closing_date_still_is():
    found, _ = check_quotes(
        raw(expires={"value": "2026-12-18", "quote": "Apply by 18.12.2026"}), APPLY_BY)
    assert found.expires_date == date(2026, 12, 18)


def test_the_prompt_says_a_published_date_is_not_expires():
    assert '"Published"' in SYSTEM_PROMPT and "never expires" in SYSTEM_PROMPT


def test_an_expiry_before_the_job_was_posted_is_ignored():
    psi = row(posted_date=date(2026, 12, 19))
    old = ext(expires=Quoted(value="2026-12-18", quote="q"))
    assert run_gates(psi, old, REF, [], TODAY) is None
    assert run_gates(row(posted_date=date(2026, 12, 1)), old, REF, [], TODAY).reason == "Expired"
    assert real_expiry(row(first_seen=date(2026, 12, 18)), date(2026, 12, 18)) is None
    assert real_expiry(row(), date(2026, 12, 18)) == date(2026, 12, 18)


def test_screening_clears_an_expiry_before_the_posted_date():
    psi = row(posted_date=date(2026, 12, 19), expires=date(2026, 12, 18))
    result = ScreenResult(page_id="p1", verdict="Apply", extraction=ext(
        expires=Quoted(value="2026-12-18", quote="q")))
    assert plan_props(result, psi, ("New",), None)["Expires"] == ""


def test_line_breaks_written_as_br_split_the_requirements():
    text = ("Requirements:<br />- hands-on experience with a major cloud provider, preferably "
            "GCP<br />- experience with Infrastructure as Code tools")
    assert "<br" not in request_text("SRE", "PSI", "Poland", text)
    found, dropped = check_quotes(raw(mandatory_requirements=[
        {"text": "IaC", "terms": ["Terraform"], "kind": "tool",
         "quote": "experience with Infrastructure as Code tools"}]), text)
    assert "mandatory_requirements" not in dropped
