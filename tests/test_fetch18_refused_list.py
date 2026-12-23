"""FETCH-18 step 1.5 (23 Dec, DEV): Bayer's Workday answered HTTP 429 in the same /fetch, but
the page said "not on Bayer's own job list (likely a ghost job)". A refused or unread list is
"could not be checked", and the job is looked up again at the next /fetch."""

from datetime import timedelta

from test_job_links import BOARDS, TEXT, TODAY, deps, row

from jobengine import http
from jobengine.bot_state import FakeBotState
from jobengine.sweep import job_links


def refusing_board():
    """Dune Data's Greenhouse board is found by its name, then its job list answers 429."""
    calls = []

    def get(url, params=None):
        if "greenhouse" in url and "dunedata" in url:
            calls.append(url)
            if len(calls) == 1:  # the board is found
                return {"jobs": [{"id": 1, "title": "Data Engineer", "content": TEXT,
                                  "absolute_url": "https://boards.greenhouse.io/dunedata/1",
                                  "location": {"name": "Amsterdam"},
                                  "updated_at": "2026-10-27"}]}
            raise http.HttpError("GET failed: HTTP 429", status=429)
        raise http.HttpError("GET failed: HTTP 404", status=404)
    return get


CAREERS = "https://careers.dunedata.com/jobs"
LIST = ("<html><body><h1>Dune Data careers</h1>"
        + "".join(f'<a href="/jobs/{i}">{t}</a>' for i, t in enumerate(
            ["Data Engineer", "Backend Developer", "Product Manager", "QA Engineer"]))
        + "</body></html>")


def test_a_refused_job_list_is_not_a_ghost_job_and_is_tried_again():
    state = FakeBotState()
    d = deps([row()], get=refusing_board(), state=state, pages={CAREERS: LIST},
             careers={job_links.company_key("Dune Data"): CAREERS})
    result = job_links.run(d, BOARDS)
    page = d.repo.rows["p0"]
    assert (result.not_yet, result.ghosts, result.unchecked, result.again) == (0, [], 1, 1)
    assert "likely a ghost job" not in page["body"][-1]
    assert "could not be checked (its job list did not answer the bot: Dune Data's job " \
           "board: HTTP 429)" in page["body"][-1]
    assert page["body"][-1].endswith("It is looked up again at the next /fetch.")
    assert "p0" not in state.get(job_links.KEY)["tried"]  # tried again next /fetch
    later = deps([row()], get=refusing_board(), state=state, pages={CAREERS: LIST},
                 careers={job_links.company_key("Dune Data"): CAREERS})
    later.repo, later.today = d.repo, TODAY + timedelta(days=1)
    assert job_links.run(later, BOARDS).tried == 1


def test_after_the_retries_it_waits_for_jd_still_not_a_ghost():
    state = FakeBotState()
    repo = None
    for day in range(job_links.RETRY_UNREAD + 1):
        d = deps([row()], get=refusing_board(), state=state)
        if repo is not None:
            d.repo = repo
        d.today = TODAY + timedelta(days=day)
        job_links.run(d, BOARDS)
        repo = d.repo
    last = repo.rows["p0"]["body"][-1]
    assert last.endswith("The job waits for /jd.") and "ghost" not in last
    assert repo.rows["p0"]["Screen verdict"] == "Unscreened"
