"""AUTO-MON-03 A (16 Dec): the auto-apply queue opened a browser for Workday and SmartRecruiters
forms on Cloud Run, which refuse it ("Access is temporarily restricted"), and each ended as "no
form fields". They now go straight to Apply by hand with no browser; a closed job to Expired."""

import pytest
from test_telegram_bot import Clock, settings

from jobengine.apply import form_bot
from jobengine.screen import desk as desk_module
from jobengine.screen.desk import fake_desk, refusing_site
from jobengine.sweep.fakes import FAKE_TODAY

WORKDAY = "https://aptiv.wd5.myworkdayjobs.com/en-US/APTIV_CAREERS/job/Krakow/DevOps_R1"
SR = "https://jobs.smartrecruiters.com/BoschGroup/744000000000001-devops-engineer"


def make(env="dev", url=WORKDAY):
    s = settings().model_copy(update={"app_env": env})
    d = fake_desk(s, FAKE_TODAY, now=Clock())
    page_id = next(iter(d.repo.rows))
    d.repo.rows[page_id].update({"URL": url, "Status": "Resume built"})
    return d, page_id


def no_browser(*args, **kwargs):
    raise AssertionError("a browser was opened")


@pytest.mark.parametrize("url,site", [(WORKDAY, "Workday"), (SR, "SmartRecruiters")])
def test_a_site_that_refuses_cloud_run_is_yours_without_a_browser(monkeypatch, url, site):
    monkeypatch.setattr(form_bot, "dry_run", no_browser)
    d, page_id = make(url=url)
    [reply] = d.dry_run_job(page_id, submit=True)
    assert reply.text.startswith("📝 Apply by hand: ")
    assert f"Why not by the bot: {site} refuses the bot from Cloud Run (no browser opened)." \
        in reply.text
    assert d.repo.rows[page_id]["Status"] == "Resume built"  # yours to apply


def test_on_your_pc_the_form_is_tried():
    d, page_id = make(env="local")
    assert d._queue_skip(page_id, "Aptiv, DevOps", WORKDAY) is None


def test_a_closed_job_goes_to_expired_without_a_browser(monkeypatch):
    monkeypatch.setattr(form_bot, "dry_run", no_browser)
    d, page_id = make(url="https://jobs.example.com/job/123456")
    d.get_page = lambda url: (url, "<html><body><h1>This job is no longer available"
                                   "</h1></body></html>")
    [reply] = d.dry_run_job(page_id, submit=True)
    assert reply.text.startswith("Marked expired: ")
    assert 'the job page says "no longer available"' in reply.text
    row = d.repo.rows[page_id]
    assert (row["Status"], row["Skip reason"]) == ("Expired", "Expired")


def test_a_job_the_dry_run_finds_closed_goes_to_expired(monkeypatch):
    landed = "https://jobs.example.com/careers"
    monkeypatch.setattr(form_bot, "dry_run", lambda *a, **k: form_bot.Result(
        url=a[1], stopped=f"the job looks closed: its link now opens {landed} (not this job's "
                          "page). Nothing to fill."))
    d, page_id = make(url="https://jobs.example.com/job/123456")
    [reply] = d.dry_run_job(page_id, submit=True)
    assert reply.text.startswith("Marked expired: ")
    assert d.repo.rows[page_id]["Status"] == "Expired"


def test_a_dryrun_by_hand_never_marks_expired(monkeypatch):
    monkeypatch.setattr(form_bot, "dry_run", lambda *a, **k: form_bot.Result(
        url=a[1], stopped="the job looks closed: its link now opens x. Nothing to fill."))
    d, page_id = make(url="https://jobs.example.com/job/123456")
    d.dry_run_job(page_id)
    assert d.repo.rows[page_id]["Status"] == "Resume built"


def test_which_sites_refuse():
    assert refusing_site(WORKDAY) == "Workday"
    assert refusing_site(SR) == "SmartRecruiters"
    assert refusing_site("https://job-boards.greenhouse.io/acme/jobs/1") == ""
    assert refusing_site("https://notmyworkdayjobs.com/x") == ""
    assert desk_module.CLOSED_STOP == "the job looks closed"
