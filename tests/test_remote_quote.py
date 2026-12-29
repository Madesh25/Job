"""SCREEN-17 (23 Dec 12:29 IST, /screen on DEV): CMT.AI's Site Reliability Engineer in Dublin
(Greenhouse: location Dublin, Ireland; the word remote nowhere) was skipped as Fully remote by
gate 8 from "Flexible scheduling and work from home policy depending on role and
responsibilities", a benefit."""

import pytest
from test_gates import REF, TODAY, ext, row

from jobengine.bot_state import FakeBotState
from jobengine.notion_repo import FakeJobsRepo, notion_value
from jobengine.screen import runner
from jobengine.screen.gates import gate_remote, run_gates
from jobengine.screen.models import Quoted

CMT = ("Flexible scheduling and work from home policy depending on role and "
       "responsibilities")


def remote(quote):
    return ext(work_mode=Quoted(value="Remote", quote=quote))


@pytest.mark.parametrize("quote", [
    CMT,
    "Option to work remotely two days a week",
    "Remote work possible",
    "Home office allowance and remote working benefits",
    "We offer flexible working, including remote",
    "Work from home",  # says nothing about the job being remote
    "",
])
def test_a_remote_option_or_benefit_is_not_a_remote_job(quote):
    assert gate_remote(remote(quote), remote_ok=False) is None
    assert run_gates(row(), remote(quote), REF, [], TODAY, remote_ok=False) is None


@pytest.mark.parametrize("quote", [
    "This is a fully remote role",
    "This is a 100% remote role.",
    "Remote only",
    "This is a remote position.",
    "The role is remote",
    "Remote, Poland",
    "Location: Remote",
    "Praca w 100% zdalna",
])
def test_a_quote_that_says_the_job_is_remote_skips(quote):
    hit = gate_remote(remote(quote), remote_ok=False)
    assert hit is not None and hit.gate == 8 and hit.reason == "Fully remote"
    assert f'("{quote}")' in hit.detail  # the quote is in the note, so a wrong skip shows


def test_not_remote_and_office_words_keep_the_job():
    assert gate_remote(remote("This is not a fully remote role"), remote_ok=False) is None
    assert gate_remote(remote("Fully remote or hybrid from Warsaw"), remote_ok=False) is None
    assert gate_remote(remote("This is a fully remote role"), remote_ok=True) is None


def test_an_empty_select_clears_the_option():
    assert notion_value("select", None) == {"select": None}
    assert notion_value("select", "") == {"select": None}
    assert notion_value("select", "Skip") == {"select": {"name": "Skip"}}


def _rows():
    base = {"Company": "CMT.AI", "Role": "Site Reliability Engineer", "Country": "Ireland",
            "Board": "LinkedIn", "Dedupe key": "k", "body": []}
    return FakeJobsRepo([
        {**base, "page_id": "cmt", "City": "Dublin", "Status": "Screened",
         "Screen verdict": "Skip", "Skip reason": "Fully remote"},
        {**base, "page_id": "board-remote", "City": "Remote", "Status": "Screened",
         "Screen verdict": "Skip", "Skip reason": "Fully remote"},
        {**base, "page_id": "applied", "City": "Dublin", "Status": "Applied",
         "Screen verdict": "Skip", "Skip reason": "Fully remote"},
        {**base, "page_id": "dutch", "City": "Utrecht", "Status": "Screened",
         "Screen verdict": "Skip", "Skip reason": "Dutch required"},
    ])


class Deps:
    def __init__(self, repo, state, write=True):
        self.repo, self.state, self.write = repo, state, write


def test_jobs_skipped_as_fully_remote_are_screened_again_once():
    repo, state = _rows(), FakeBotState()
    again = runner.remote_rescreen(Deps(repo, state))
    assert [r.page_id for r in again] == ["cmt"]
    assert repo.rows["cmt"]["Screen verdict"] == "Unscreened"
    assert repo.rows["cmt"]["Skip reason"] == ""  # SCREEN-18: "" clears it in Notion
    assert repo.rows["cmt"]["Status"] == "Screened"
    for pid in ("board-remote", "applied", "dutch"):  # the board said Remote; past Screened
        assert repo.rows[pid]["Screen verdict"] == "Skip"
    assert runner.remote_rescreen(Deps(repo, state)) == []  # once
    assert runner.remote_rescreen(Deps(_rows(), FakeBotState(), write=False)) == []
