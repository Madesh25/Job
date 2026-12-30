"""FETCH-45 B (30 Dec): prod said "Last 7 days: 9% (8 of 86)" while 34 jobs had a description: the
one-time count took jobs out of "full" that were never in it."""

from datetime import timedelta

from jobengine.bot_state import FakeBotState
from jobengine.notion_repo import FakeJobsRepo
from jobengine.sweep import jd_rate, runner
from jobengine.sweep.fakes import FAKE_TODAY
from jobengine.sweep.models import SweepSummary

DAY = FAKE_TODAY.isoformat()
YESTERDAY = (FAKE_TODAY - timedelta(days=1)).isoformat()
FULL = ["Description source: company site", " ".join(["Kubernetes and Terraform."] * 60)]


def state_with(days, rule=3):
    state = FakeBotState()
    state.set(jd_rate.KEY, {"days": days, "rule": rule})
    return state


def job(pid, day, body=(), **more):
    return {"page_id": pid, "Company": "Acme", "Role": pid, "First seen": day, "Status": "New",
            "body": list(body), **more}


def test_the_wrong_day_in_prod_is_counted_from_its_rows():
    # 34 with and 46 without were counted at noon; 33 more were found and never counted.
    rows = [job(f"f{n}", FAKE_TODAY, FULL) for n in range(34)]
    rows += [job(f"w{n}", FAKE_TODAY) for n in range(79)]
    rows += [job("skipped", FAKE_TODAY, **{"Screen verdict": "Skip"})]
    state = state_with({DAY: {"full": 1, "without": [f"w{n}" for n in range(79)]}})
    summary = SweepSummary()
    summary.new_full, summary.new_without_ids = 1, ["w78"]  # this run's new jobs: in the rows
    runner._description_rate(summary, FakeJobsRepo(rows), state, FAKE_TODAY, 600)
    assert (summary.rate_full, summary.rate_total) == (34, 113)
    assert state.get(jd_rate.KEY)["rule"] == jd_rate.RULE
    # the next /fetch adds its new jobs as usual
    summary.new_full, summary.new_without_ids = 2, ["x"]
    repo = FakeJobsRepo([*rows, job("x", FAKE_TODAY)])
    runner._description_rate(summary, repo, state, FAKE_TODAY, 600)
    assert (summary.rate_full, summary.rate_total) == (36, 116)


def test_the_days_that_do_not_fit_in_one_run_follow_at_the_next(monkeypatch):
    monkeypatch.setattr(jd_rate, "RECOUNT", 3)
    ids = {DAY: ["a", "b"], YESTERDAY: ["c", "d", "e", "g"]}
    state = state_with({DAY: {"full": 9, "without": []}, YESTERDAY: {"full": 9, "without": []}})
    read = []

    def has_full(pid):
        read.append(pid)
        return pid in "ac"

    assert jd_rate.recount(state, FAKE_TODAY, ids.get, has_full) == {DAY}
    jd_rate.record(state, FAKE_TODAY, 0, [])  # another save keeps the mark
    assert jd_rate.recount(state, FAKE_TODAY, ids.get, has_full) == {YESTERDAY}
    assert jd_rate.counts(state, FAKE_TODAY) == (2, 6) and read == list("abcdeg")
    assert jd_rate.recount(state, FAKE_TODAY, ids.get, has_full) == set()
    assert state.get(jd_rate.KEY)["rule"] == jd_rate.RULE


def test_a_day_without_rows_keeps_its_numbers():
    state = state_with({DAY: {"full": 2, "without": ["a"]}})
    assert jd_rate.recount(state, FAKE_TODAY, lambda day: [], lambda pid: False) == set()
    assert jd_rate.counts(state, FAKE_TODAY) == (2, 3)
