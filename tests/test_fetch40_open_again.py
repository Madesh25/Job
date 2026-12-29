"""FETCH-40 part B (28 Dec): Sony's Kubernetes Platform Engineer is on the company's own board
and /fetch saw it, but the row stayed Expired. And its URL field held two links joined with
" or ". Made-up company "Dune Games"."""

from datetime import timedelta

import pytest
from test_runner import TODAY, S

from jobengine import http
from jobengine.bot_state import FakeBotState
from jobengine.notion_repo import FakeJobsRepo, single_link
from jobengine.screen import backlog, waiting
from jobengine.screen.runner import job_row
from jobengine.sweep import reopen
from jobengine.sweep.models import RawPosting, SourceResult
from jobengine.sweep.normalize import dedupe_key
from jobengine.sweep.runner import fake_deps, run_sweep

ROLE = "Kubernetes Platform Engineer (Controllers)"
BOARD = "https://job-boards.greenhouse.io/dunegames/jobs/6191600004"
OLD = "https://www.linkedin.com/jobs/view/4012345678"
TEXT = "You run Kubernetes controllers for our platform in Dublin with Go and Terraform. " * 15


def saved(**extra):
    return {"page_id": "sony", "Company": "Dune Games", "Role": ROLE, "City": "Dublin",
            "Country": "Ireland", "Board": "LinkedIn", "URL": OLD, "Status": "Expired",
            "Skip reason": "Expired", "Screen verdict": "Unscreened", "Times seen": 1,
            "First seen": TODAY - timedelta(days=30), "Posted date": TODAY - timedelta(days=30),
            "Posting IDs": "gmail:linkedin-4012345678", "body": [],
            "Dedupe key": dedupe_key("Dune Games", ROLE, "Dublin", "Ireland"), **extra}


def posting(title=ROLE, source="ats", url=BOARD):
    return RawPosting(source=source, board="Company site", title=title, company="Dune Games",
                      location_text="Dublin, Ireland", url=url, posting_id="6191600004",
                      posted_date=TODAY - timedelta(days=30), description=TEXT)


def sweep(row, *postings, state=None, page=None):
    repo = FakeJobsRepo([row])
    state = state or FakeBotState()
    deps = fake_deps(S, repo=repo)
    deps.page = page or (lambda url: (url, "<html>open, apply now</html>"))
    deps.ats = lambda companies, keep, st=None: SourceResult(name="ats", postings=list(postings))
    deps.freehire = lambda: SourceResult(name="freehire", postings=list(postings))
    name = postings[0].source if postings else "ats"
    summary = run_sweep(S, deps, TODAY, sources=(name,), state=state)
    return summary, repo.rows["sony"], state


def test_a_job_open_on_the_companys_board_comes_back():
    summary, row, state = sweep(saved(), posting())
    assert (row["Status"], row["Skip reason"], row["URL"]) == ("New", "", BOARD)
    assert f"Also posted at: {OLD}" in row["body"]
    assert summary.reopened == [f"Dune Games, {ROLE} (Dublin)"] and summary.new == 0
    assert "Open again on the company's own board, back on your list: 1" in summary.short_text()
    assert ROLE in summary.friendly_text()
    assert "sony" in waiting.described(state)  # it holds its text: the next /screen takes it


@pytest.mark.parametrize("text", [TEXT, "Short text only."])
def test_the_clean_up_of_old_jobs_leaves_it_while_the_board_lists_it(text):
    """Before, a job with a short text would expire and come back every day."""
    from dataclasses import replace

    from test_review_one_at_a_time import make_desk

    listing = replace(posting(), description=text)
    _s, row, state = sweep(saved(), listing)
    d = make_desk()
    d.state = state
    d.repo.rows.clear()
    d.repo.rows["sony"] = row
    old = backlog.to_expire([job_row("sony", row)], TODAY)
    assert [r.page_id for r in old] == ["sony"]  # by its age alone it would go
    d.today = lambda: TODAY
    d.jd_backlog_tick()
    assert row["Status"] == "New"
    # gone from the board for more than a week: the usual rule counts again
    later = TODAY + timedelta(days=reopen.LISTED_DAYS + 1)
    assert reopen.still_listed(state, TODAY) == {"sony"}
    assert reopen.still_listed(state, later) == set()
    reopen.note_listed(state, [], ["sony"], TODAY + timedelta(days=5))  # still on the board
    assert reopen.still_listed(state, later) == {"sony"}


@pytest.mark.parametrize("verdict", ["Apply high", "Needs review"])
def test_a_screened_job_comes_back_as_screened(verdict):
    _s, row, _state = sweep(saved(**{"Screen verdict": verdict}), posting())
    assert row["Status"] == "Screened" and row["Screen verdict"] == verdict


def test_a_passed_end_date_is_cleared_and_a_later_one_stays():
    past = TODAY - timedelta(days=2)
    assert sweep(saved(Expires=past), posting())[1]["Expires"] == ""
    later = TODAY + timedelta(days=9)
    assert sweep(saved(Expires=later), posting())[1]["Expires"] == later


@pytest.mark.parametrize("change", [
    {"Status": "Declined"},  # you said no
    {"Status": "Declined", "Skip reason": "Other"},
    {"Skip reason": None},  # you set Expired in Notion yourself
    {"Screen verdict": "Skip"},
    {"Applied date": TODAY - timedelta(days=5)},
    {"Status": "Rejected", "Skip reason": None}])
def test_your_own_decisions_stay(change):
    before = saved(**change)
    summary, row, _state = sweep(dict(before), posting())
    assert (row["Status"], row["Skip reason"]) == (before["Status"], before["Skip reason"])
    assert summary.reopened == []


def test_a_job_you_marked_expired_yourself_stays():
    from test_review_one_at_a_time import make_desk

    d = make_desk()
    d.tap("xe:pl-clean")
    assert reopen.expired_by_you(d.state) == {"plclean"}
    state = FakeBotState()
    reopen.note_expired_by_you(state, "sony", TODAY)
    summary, row, _state = sweep(saved(), posting(), state=state)
    assert row["Status"] == "Expired" and summary.reopened == []


@pytest.mark.parametrize("other", [
    posting(source="freehire"),  # a copy elsewhere says nothing about the company's board
    posting(title="Senior " + ROLE), posting(title="Kubernetes Platform Engineer")])
def test_another_source_or_title_does_not_bring_it_back(other):
    summary, row, _state = sweep(saved(), other)
    assert row["Status"] == "Expired" and summary.reopened == []


def test_the_same_job_twice_on_the_board_is_named_once():
    twice = posting(url=BOARD + "?gh_src=x")
    summary, row, _state = sweep(saved(), posting(), twice)
    assert len(summary.reopened) == 1 and row["URL"] == BOARD


def test_the_sony_row():
    """The row as it is in Notion: screened, Expired without a Skip reason, two links."""
    old = "https://boards.greenhouse.example/dune/jobs/7949603002"
    other = "https://jobs.dune.example/en/jobs/dublin/r-125374/"
    before = saved(**{"URL": f"{old} or {other}", "Skip reason": None,
                      "Screen verdict": "Apply low", "Posting IDs": "gmail:1, ats:6191600004"})
    summary, row, _state = sweep(before, posting())
    assert (row["Status"], row["URL"]) == ("Screened", BOARD) and len(summary.reopened) == 1
    assert row["body"] == [f"Also posted at: {old}", f"Also posted at: {other}"]
    # the board did not answer in this /fetch: nothing is lost, the next one brings it back
    summary, row, _state = sweep(dict(before))
    assert row["Status"] == "Expired" and row["URL"] == before["URL"]


# --------------------------------------------------------------------- one link in a field

A, B = "https://closed.example/1", "https://open.example/2"


def page(url):
    if url == A:
        raise http.HttpError("HTTP 404", 404)
    return url, "<html>open, apply now</html>"


@pytest.mark.parametrize("field, keep, others", [
    (f"{A} or {B}", B, [A]), (f"{B} or {A}", B, [A]),
    (f"{OLD} or {B}", B, [OLD]),  # LinkedIn is never opened
    (f"{A}, {A}x", f"{A}x", [A])])
def test_two_links_in_a_saved_row_become_the_one_that_opens(field, keep, others):
    opened = []

    def watch(url):
        opened.append(url)
        return page(url)

    _s, row, _state = sweep(saved(Status="Screened", URL=field), page=watch)
    assert row["URL"] == keep and not any("linkedin" in u for u in opened)
    assert [b for b in row["body"] if b.startswith("Also posted at")] == [
        f"Also posted at: {o}" for o in others]


def test_none_opens_the_first_stays_and_one_link_is_not_touched():
    def closed(url):
        raise http.HttpError("HTTP 404", 404)

    assert sweep(saved(Status="Declined", URL=f"{A} or {B}"), page=closed)[1]["URL"] == A
    query = "https://x.example/jobs?q=a%20or%20b&next=1"
    row = sweep(saved(Status="Declined", URL=query))[1]
    assert row["URL"] == query and not row["body"]


def test_no_write_puts_two_links_in_the_field():
    assert single_link(f"{A} or {B}") == A and single_link(A) == A
    assert single_link("https://x.example/?u=https://y.example/1") == (
        "https://x.example/?u=https://y.example/1")
