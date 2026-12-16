"""APPLY-08 (15 Dec, /dryrun on Bosch, Aptiv, Keylane, New10, Egnyte): "no form fields found
... send its own link" when the site refused the bot or the job had closed, and Playwright's
raw call log for a link whose host does not exist. Each now gets its own plain reason."""

import pytest
from test_form_bot import VALUES, browser, settings

from jobengine.apply import form_bot

SR = "https://jobs.smartrecruiters.com/BoschGroup/744000000000001-devops-engineer"
WORKABLE = "https://apply.workable.com/keylane/j/8DFC2B6474/apply"
WORKDAY = "https://aptiv.wd5.myworkdayjobs.com/en-US/APTIV_CAREERS/job/Krakow/DevOps_R1"


@pytest.mark.parametrize("status,text", [
    (403, ""), (429, ""), (200, "access is temporarily restricted please try again later")])
def test_a_refusal_is_told_as_one(status, text):
    assert form_bot.refused(SR, status, text, "local") == (
        "the site refused the bot: apply on this one yourself.")
    assert form_bot.refused(SR, status, text, "dev") == (
        "the site refused the bot from Cloud Run: apply on this one yourself.")


def test_workday_says_why_and_that_you_apply_yourself():
    why = form_bot.refused(WORKDAY, 200, "", "dev")
    assert why.startswith("Workday does not show its form to the bot")
    assert why.endswith("apply on this one yourself.")


def test_an_ordinary_page_is_not_a_refusal():
    assert form_bot.refused("https://jobs.example.com/job/1", 200, "devops engineer in krakow",
                            "dev") == ""


def test_a_smartrecruiters_job_page_says_apply_yourself():
    """APPLY-08 retest (16 Dec): the job page link saved in Notion said "no form fields found
    ... send its own link", and the form's own link is refused too."""
    page = "https://jobs.smartrecruiters.com/BoschGroup/744000157445049"
    assert form_bot.refused(page, 200, "devops engineer in krakow", "dev") == (
        "SmartRecruiters does not show its form to the bot (its form refuses Cloud Run): apply "
        "on this one yourself.")
    assert form_bot.refused(page, 200, "devops engineer", "local").startswith(
        "SmartRecruiters did not show its form to the bot")
    assert form_bot.refused("https://notsmartrecruiters.com/x", 200, "", "dev") == ""


def test_a_closed_workable_job_is_known_by_its_address():
    assert form_bot.closed(WORKABLE, "https://apply.workable.com/keylane/")
    assert not form_bot.closed(WORKABLE, WORKABLE)
    # Only Workable's addresses: another site's /j/ path is not a job id.
    assert not form_bot.closed("https://jobs.example.com/j/8DFC2B6474/apply",
                               "https://jobs.example.com/")


@pytest.mark.parametrize("status,text,why", [
    (404, "", "the job looks closed: its page answers HTTP 404 (not found). Nothing to fill."),
    (200, "sorry, this job is no longer available",
     'the job looks closed: the page says "no longer available". Nothing to fill.'),
])
def test_a_closed_job_by_its_page(status, text, why):
    assert form_bot.gone("https://jobs.example.com/apply", "https://jobs.example.com/apply",
                         status, text) == why


def test_workable_current_openings_is_a_closed_job():
    assert form_bot.gone("https://apply.workable.com/new10/j/899A354D68/apply",
                         "https://apply.workable.com/new10/j/899A354D68/apply", 200,
                         "new10 current openings engineering") == (
        "the job looks closed: Workable shows the company's current openings instead of this "
        "job. Nothing to fill.")


def test_a_missing_host_is_one_plain_line():
    exc = RuntimeError("Page.goto: net::ERR_NAME_NOT_RESOLVED at https://egnyte.jobvite.com/j/x"
                       "\nCall log:\n  - navigating to \"https://egnyte.jobvite.com/j/x\"")
    assert form_bot.plain_error(exc, "https://egnyte.jobvite.com/j/x") == (
        "the link's address egnyte.jobvite.com does not exist (host not found): the link is "
        "wrong or old.")
    other = RuntimeError("Page.goto: Timeout 30000ms exceeded.\nCall log:\n  - navigating")
    assert form_bot.plain_error(other, "https://jobs.example.com/") == (
        "the page could not be read (Page.goto: Timeout 30000ms exceeded.)")


def _serve(pages):
    def prepare(context):
        def answer(route):
            status, body = pages.get(route.request.url, (404, "not found"))
            route.fulfill(status=status, body=body, content_type="text/html")
        context.route(lambda url: url in pages or "workable.com" in url
                      or "smartrecruiters.com" in url, answer)
    return prepare


@browser
def test_a_refused_page_says_apply_yourself(tmp_path, monkeypatch):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 100)
    monkeypatch.setattr(form_bot, "READ_MORE", 0)
    page = "<html><body><h1>Access is temporarily restricted</h1></body></html>"
    result = form_bot.dry_run(settings(), SR, VALUES, [], folder=tmp_path,
                              prepare=_serve({SR: (403, page)}))
    assert result.stopped == "the site refused the bot: apply on this one yourself."


@browser
def test_a_closed_workable_job_says_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 300)
    monkeypatch.setattr(form_bot, "READ_MORE", 0)
    openings = "https://apply.workable.com/keylane/"
    result = form_bot.dry_run(settings(), WORKABLE, VALUES, [], folder=tmp_path, prepare=_serve({
        WORKABLE: (200, f"<script>location.replace('{openings}')</script>"),
        openings: (200, "<html><body><h1>Current openings</h1><input aria-label='Search'>"
                        "</body></html>")}))
    assert result.stopped == (f"the job looks closed: its link now opens {openings} (not this "
                              "job's page). Nothing to fill.")


@browser
def test_a_host_that_does_not_exist_is_one_line(tmp_path, monkeypatch):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 100)
    url = "https://egnyte.jobvite.com/j/okF0Afwj"

    def prepare(context):
        context.route(lambda u: "egnyte.jobvite.com" in u,
                      lambda route: route.abort("namenotresolved"))

    result = form_bot.dry_run(settings(), url, VALUES, [], folder=tmp_path, prepare=prepare)
    assert result.stopped == ("the link's address egnyte.jobvite.com does not exist (host not "
                              "found): the link is wrong or old.")
    assert "Call log" not in result.stopped


@browser
def test_a_smartrecruiters_job_page_in_a_dry_run(tmp_path, monkeypatch):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 100)
    monkeypatch.setattr(form_bot, "READ_MORE", 0)
    page = "https://jobs.smartrecruiters.com/BoschGroup/744000157445049"
    body = ("<html><body><h1>DevOps Engineer</h1><p>Krakow</p>"
            "<button>I'm interested</button></body></html>")
    s = settings().model_copy(update={"app_env": "dev"})
    result = form_bot.dry_run(s, page, VALUES, [], folder=tmp_path,
                              prepare=_serve({page: (200, body)}))
    assert result.stopped.startswith("SmartRecruiters does not show its form to the bot")
