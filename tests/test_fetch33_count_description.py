"""FETCH-33 part A (28 Dec, /fetch 10:45 on DEV): the bot counted its own "Company site check"
note as a part of the description, so teasers of 424 to 496 characters passed the 600 mark:
"21 of 34" was 16 of 34. One rule everywhere now, screening's own. What was stored with the
old count is corrected once."""

from datetime import timedelta

import pytest
from test_fetch28_full_text_is_screened import desk, waits

from jobengine.bot_state import FakeBotState
from jobengine.notion_repo import FakeJobsRepo
from jobengine.screen import waiting
from jobengine.screen.runner import description
from jobengine.sweep import jd_rate, runner
from jobengine.sweep.crossmatch import _has_full
from jobengine.sweep.fakes import FAKE_TODAY
from jobengine.sweep.models import SweepSummary

SOURCE = "Description source: found on freehire.me (WhatJobs) (full)"
TEASER = ("We run Kubernetes and Terraform on AWS. " * 11)[:424]
FULL = "We run Kubernetes and Terraform on AWS for our teams. " * 20
NOTE = ("Company site check (2026-12-28): its own site could not be checked. It waits for /jd. "
        "Pages read: " + "https://careers.example.com/jobs: opened, 0 job titles; " * 4)


@pytest.mark.parametrize("body, full", [
    ([SOURCE, TEASER, NOTE], False),  # Kalamba Games: 424, with the note 615
    ([SOURCE, TEASER, "Adzuna link: https://www.adzuna.pl/details/" + "5" * 200], False),
    ([SOURCE, FULL, NOTE], True),
    ([NOTE, SOURCE, FULL], True),
    (["Description source: adzuna (snippet only)", FULL], False),
    ([FULL], True),  # an old /jd paste without a source line
    ([TEASER, NOTE], False),
    ([NOTE], False),
    ([], False),
])
def test_only_the_description_counts(body, full):
    assert _has_full(body, 600) is full
    if any(b.startswith("Description source:") for b in body):
        assert (description(body, 600)[1] == "full") is full


def test_a_job_remembered_with_the_old_count_waits_for_jd_again():
    """#644 was merged before this fix: a /fetch in between may have put teasers in its list."""
    d = desk([SOURCE, TEASER, NOTE])
    saved = {"rows": {}, "full": {"li-no-jd": "2026-09-28"}, "looked": {}}
    d.state.set(waiting.KEY, saved)
    assert not waits(d)
    assert runner._find_described(d.repo, d.state, set(), FAKE_TODAY, 600) == 0
    assert waits(d) and d.state.get(waiting.KEY)[waiting.RULE_KEY] == waiting.RULE


def test_the_list_is_read_again_once_only():
    state, read = FakeBotState(), []
    state.set(waiting.KEY, {"full": {"a": "2026-09-28", "b": "2026-09-28"}})

    def has_full(page_id):
        read.append(page_id)
        return page_id == "a"

    ids = {"a", "b"}
    waiting.find_described(state, [], ids, set(), FAKE_TODAY, has_full)
    assert read == ["a", "b"] and waiting.described(state) == {"a"}
    waiting.find_described(state, [], ids, set(), FAKE_TODAY, has_full)
    assert read == ["a", "b"]


def test_a_short_text_saved_with_jd_does_not_leave_the_list():
    d = desk([])
    d.screen = lambda ref: "nothing screened"
    d._save_description("li-no-jd", TEASER, "pasted")
    assert waits(d)


def test_the_saved_days_are_counted_again_once():
    """28 Dec was stored as 3 with a description; one of them holds a teaser."""
    day = FAKE_TODAY - timedelta(days=1)
    rows = [("full-1", [SOURCE, FULL, NOTE]), ("full-2", [SOURCE, FULL]),
            ("teaser", [SOURCE, TEASER, NOTE]), ("known", [NOTE])]
    repo = FakeJobsRepo([{"page_id": pid, "Company": "Acme", "Role": pid, "First seen": day,
                          "body": body} for pid, body in rows])
    state = FakeBotState()
    state.set(jd_rate.KEY, {"days": {day.isoformat(): {"full": 3, "without": ["known"]}}})
    summary = SweepSummary()
    runner._description_rate(summary, repo, state, FAKE_TODAY, 600)
    assert (summary.rate_full, summary.rate_total) == (2, 4)
    saved = state.get(jd_rate.KEY)
    assert saved["rule"] == jd_rate.RULE
    assert sorted(saved["days"][day.isoformat()]["without"]) == ["known", "teaser"]
    # not a second time, and the mark stays with the later saves
    jd_rate.record(state, FAKE_TODAY, 1, [])
    assert state.get(jd_rate.KEY)["rule"] == jd_rate.RULE
    assert jd_rate.recount(state, FAKE_TODAY, lambda d: ["full-1"], lambda p: False) == set()


def test_a_page_that_does_not_answer_keeps_its_count():
    state = FakeBotState()
    state.set(jd_rate.KEY, {"days": {FAKE_TODAY.isoformat(): {"full": 2, "without": []}}})

    def broken(page_id):
        raise RuntimeError("Notion 502")

    assert jd_rate.recount(state, FAKE_TODAY, lambda d: ["a", "b"], broken) == set()
    assert jd_rate.counts(state, FAKE_TODAY) == (2, 2)
