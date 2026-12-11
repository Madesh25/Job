"""P19 / F25-17 (4 Dec, DEV on Cloud Run): SmartRecruiters job pages answer HTTP 400 to the
bot, so their open check never worked; three sites gave ConnectError. SmartRecruiters jobs
are checked through its public postings API, and a ConnectError page is tried once more."""

from datetime import date

from jobengine import http
from jobengine.apply import link
from jobengine.bot_state import FakeBotState
from jobengine.screen.runner import job_row
from jobengine.track import expired_check

TODAY = date(2026, 12, 4)
SR = "https://jobs.smartrecruiters.com/Visa/744000099999999-devops-engineer"


def no_page(url):
    raise AssertionError(f"the SmartRecruiters page is not opened: {url}")


def test_a_gone_posting_is_closed_and_a_live_one_open():
    asked = []

    def gone(url):
        asked.append(url)
        raise http.HttpError("GET failed: HTTP 404", 404)

    why = link.closed_reason(SR, no_page, TODAY, get_json=gone)
    assert why == "its SmartRecruiters posting is gone (HTTP 404)"
    assert asked == ["https://api.smartrecruiters.com/v1/companies/Visa/postings/744000099999999"]
    assert link.closed_reason(SR, no_page, TODAY, get_json=lambda u: {"id": "x"}) is None

    def busy(url):
        raise http.HttpError("GET failed: HTTP 500", 500)

    assert link.closed_reason(SR, no_page, TODAY, get_json=busy) is None  # not checked


def test_a_connect_error_page_is_tried_once_more():
    tries = {}

    def page(url):
        tries[url] = tries.get(url, 0) + 1
        if tries[url] == 1:
            raise http.HttpError(f"GET {url} failed: ConnectError")
        raise http.HttpError("GET failed: HTTP 404", status=404)

    row = job_row("cgi", {"Company": "CGI", "Role": "DevOps", "URL": "https://careers.cgi.com/1",
                          "Status": "Screened", "Screen verdict": "Apply"})
    cfg = {**expired_check.DEFAULTS, "workers": 1}
    result = expired_check.after_fetch([row], page, TODAY, FakeBotState(), cfg,
                                       lambda pid, props: None)
    assert tries["https://careers.cgi.com/1"] == 2
    assert [r.page_id for r, _why in result.closed] == ["cgi"]
