"""AUTO-MON-06 (16 Dec, /runnow apply): queued Apple, Amazon and EY jobs ended with "send the
form's own link". Their form needs your own account: Apply by hand, no browser, counted as
blocked; a queued job with no form found says Apply by hand too."""

import pytest
from test_queue_skips import make, no_browser

from jobengine.apply import form_bot, form_review
from jobengine.screen.desk import account_site

APPLE = "https://jobs.apple.com/en-us/details/200688460/site-reliability-engineering"
AMAZON = "https://www.amazon.jobs/en/jobs/10583743/systems-engineer"
EY = "https://careers.ey.com/ey/job/Wroclaw-Azure-DevOps-Engineer/1234567/"


@pytest.mark.parametrize("env", ["dev", "local"])
@pytest.mark.parametrize("url,site", [(APPLE, "Apple"), (AMAZON, "Amazon"),
                                      (EY, "EY (SuccessFactors)")])
def test_a_site_that_needs_your_account_is_yours_without_a_browser(monkeypatch, url, site, env):
    monkeypatch.setattr(form_bot, "dry_run", no_browser)
    d, page_id = make(env=env, url=url)
    [reply] = d.dry_run_job(page_id, submit=True)
    assert reply.text.startswith("📝 Apply by hand: ")
    assert f"Why not by the bot: {site} needs your own account (no browser opened)." \
        in reply.text
    assert "send" not in reply.text
    assert d.repo.rows[page_id]["Status"] == "Resume built"
    assert form_review.tally_line(d.state).endswith(f"{site} 0/0/1.")


def test_which_sites_need_an_account():
    assert account_site(APPLE) == "Apple" and account_site(AMAZON) == "Amazon"
    assert account_site("https://career5.successfactors.eu/career?company=x") == "SuccessFactors"
    assert account_site("https://acme.taleo.net/careersection/2/jobdetail.ftl") == "Taleo"
    assert account_site("https://abc.fa.em2.oraclecloud.com/hcmUI/CandidateExperience/en/"
                        "sites/CX/job/1") == "Oracle Cloud HCM"
    assert account_site("https://abc.oraclecloud.com/other") == ""
    assert account_site("https://job-boards.greenhouse.io/acme/jobs/1") == ""
    assert account_site("https://notamazon.jobs/x") == ""


@pytest.mark.parametrize("stopped", [
    "no form fields found on this page (the form may be behind an Apply button or on another "
    "page: send its own link).",
    "this page has no application form: its fields (\"Choose language\") are not ones a job "
    "form asks (no name, email, phone or resume). It may be the job description: send the "
    "form's own link, /dryrun <job> <form link>."])
def test_a_queued_job_with_no_form_is_apply_by_hand(monkeypatch, stopped):
    url = "https://careers.example.com/job/123"
    monkeypatch.setattr(form_bot, "dry_run",
                        lambda *a, **k: form_bot.Result(url=a[1], stopped=stopped))
    d, page_id = make(url=url)
    d.get_page = lambda u: (u, "<html><body><h1>DevOps Engineer</h1></body></html>")
    [reply] = d.dry_run_job(page_id, submit=True)
    assert reply.text.startswith("📝 Apply by hand: ")
    assert "found no application form" in reply.text and "send" not in reply.text
    assert form_review.tally_line(d.state).endswith("careers.example.com 0/0/1.")


def test_a_dryrun_by_hand_still_says_to_send_the_link(monkeypatch):
    stopped = "no form fields found on this page (... send its own link)."
    monkeypatch.setattr(form_bot, "dry_run",
                        lambda *a, **k: form_bot.Result(url=a[1], stopped=stopped))
    d, page_id = make(url="https://careers.example.com/job/123")
    replies = d.dry_run_job(page_id)
    assert "send its own link" in replies[-1].text


@pytest.mark.parametrize("url,site", [(APPLE, "Apple"), (EY, "EY (SuccessFactors)")])
def test_a_dryrun_by_hand_of_a_sign_in_site_opens_no_browser(monkeypatch, url, site):
    """AUTO-MON-06 retest (21 Dec 13:28 IST): /dryrun of an Apple job opened the browser and
    said "send the form's own link"."""
    monkeypatch.setattr(form_bot, "dry_run", no_browser)
    d, page_id = make(url=url)
    [reply] = d.dry_run_job(page_id, started=True)
    assert f"Stopped: {site} needs your own account" in reply.text
    assert "send" not in reply.text.split("\n", 2)[2]
    assert form_review.tally_line(d.state).endswith(f"{site} 0/0/1.")
