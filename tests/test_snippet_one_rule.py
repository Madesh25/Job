"""F27-08 (7 Dec, Full test 2 retest of F27-02): /screen all offered "4 (over the limit)" and
then screened 0, every time. /add had set those snippet-only jobs to Approved while they stayed
Unscreened, and /jd counted only New rows, so /screen kept offering them."""

from datetime import date

from jobengine.bot_state import FakeBotState
from jobengine.notion_repo import FakeJobsRepo
from jobengine.screen import waiting
from jobengine.screen.runner import waiting_for_jd, work_counts

TODAY = date(2026, 12, 7)


def repo():
    base = {"Screen verdict": "Unscreened", "Board": "Company site",
            "URL": "https://careers.acme.example/jobs/1"}
    return FakeJobsRepo([
        {"page_id": "added", "Company": "Acme", "Role": "SRE", "Status": "Approved", **base},
        {"page_id": "new", "Company": "Beta", "Role": "SRE", "Status": "New", **base},
        {"page_id": "gone", "Company": "Gamma", "Role": "SRE", "Status": "Expired", **base},
        {"page_id": "full", "Company": "Delta", "Role": "SRE", "Status": "New", **base},
    ])


def test_an_approved_job_without_a_description_waits_for_jd():
    state = FakeBotState()
    waiting.note(state, ["added", "new", "gone"], TODAY)
    jobs = repo()
    assert {r.page_id for r in waiting_for_jd(jobs, state)} == {"added", "new"}
    counts = work_counts(jobs, state)
    assert (counts.to_screen, counts.waiting_jd) == (1, 2)  # only "full" is left to screen


def test_a_noted_row_with_another_status_is_not_offered_to_screen():
    """FETCH-01 (9 Dec, final test): /status said "4 to screen" and /screen all screened 0:
    rows a screening run noted without a description (any Status) are not "to screen"."""
    jobs = FakeJobsRepo([
        {"page_id": "odd", "Company": "Acme", "Role": "SRE", "Status": "Resume built",
         "Screen verdict": "Unscreened", "Board": "NoFluffJobs",
         "URL": "https://nofluffjobs.com/pl/job/sre-acme"},
        {"page_id": "full", "Company": "Delta", "Role": "SRE", "Status": "New",
         "Screen verdict": "Unscreened", "Board": "Company site",
         "URL": "https://careers.delta.example/jobs/1"}])
    state = FakeBotState()
    assert work_counts(jobs, state).to_screen == 2
    waiting.note(state, ["odd"], TODAY)
    assert work_counts(jobs, state).to_screen == 1
