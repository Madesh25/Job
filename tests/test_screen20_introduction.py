"""SCREEN-20 (29 Dec, Meta): the copy of an advert was only its introduction, without one
requirement. The card said "Gaps: none", like a perfect match, and it counted as described."""

from datetime import date, timedelta

import pytest
from test_snippet_waits import config_with

from jobengine.bot_state import FakeBotState
from jobengine.llm import FakeLLM
from jobengine.screen import runner, waiting
from jobengine.screen.desk import fake_desk
from jobengine.screen.models import JobRow
from jobengine.screen.runner import description, only_introduction, says_more
from jobengine.settings import load_settings
from jobengine.sweep import jd_rate, jd_research
from jobengine.track.problem_rows import FakeProblemTable

TODAY = date(2026, 10, 1)
INTRO = "We build the products that help billions of people to meet. Join our team. " * 12
HEAD = "Description source: copy on freehire.me, for reading only (https://x.y/1)"
NOTE = "Note: no requirements found in the description, read it yourself"
SECTION = ["Screening (V16, 2026-10-01)", "Verdict: Needs review", NOTE]
JOB = JobRow(page_id="meta", company="Acme", role="Production Engineer",
             screen_verdict="Needs review")


@pytest.fixture
def s():
    return load_settings("local", environ={})


def screened(s, requirements=()):
    """One job whose description is only an introduction, screened."""
    deps = runner.fake_deps(s)
    deps.config = lambda: config_with(**{"screening.snippet_waits": "true"})
    row = {**deps.repo.rows["pl-clean"], "body": [HEAD, INTRO]}
    deps.repo.rows = {"meta": row}
    llm = FakeLLM(default={"mandatory_requirements": list(requirements)})
    deps.llm = lambda config: llm
    jd_rate.record(deps.state, TODAY, 1, [])
    waiting.mark_described(deps.state, ["meta"], TODAY)
    summary = runner.screen_pending(s, deps, TODAY)
    return deps, summary.results[0]


def test_an_introduction_waits_for_a_longer_text(s):
    deps, result = screened(s)
    row = deps.repo.rows["meta"]
    assert (result.verdict, result.description_kind) == ("Unscreened", "snippet")
    assert row["Screen verdict"] == "Unscreened" and row["Status"] == "New"
    assert NOTE in row["body"] and only_introduction(row["body"])
    assert description(row["body"])[1] == "snippet"
    assert [r.page_id for r in runner.waiting_for_jd(deps.repo, deps.state)] == ["meta"]
    assert jd_rate.counts(deps.state, TODAY) == (0, 1)  # not a full description any more


def test_it_is_not_sent_to_the_ai_again_until_a_longer_text_comes(s):
    deps, _result = screened(s)
    row = deps.repo.rows["meta"]
    again = runner.screen_pending(s, deps, TODAY).results[0]
    assert not again.llm_used and row["body"].count(NOTE) == 1
    row["body"] += [HEAD, INTRO + "You know Kubernetes and Terraform. " * 20]
    assert description(row["body"])[1] == "full"
    assert runner.screen_pending(s, deps, TODAY).results[0].llm_used


def test_the_same_introduction_is_not_written_twice():
    body = [HEAD, INTRO, *SECTION]
    assert not says_more(body, INTRO) and not says_more(body, "")
    assert says_more(body, INTRO * 2)
    assert says_more([HEAD, INTRO], INTRO)  # not screened yet: as before


def test_the_card_says_that_nothing_was_compared(s):
    desk = fake_desk(s, TODAY)
    for full in (True, False):
        text = desk.card(JOB, 0, 1, full=full, body=[HEAD, INTRO, *SECTION]).text
        assert "no requirements found in the description, read it yourself" in text
        assert "Gaps: none" not in text and "the AI gave no table" not in text


def test_a_normal_advert_without_gaps_still_says_gaps_none(s):
    body = [HEAD, INTRO, "Screening (V16, 2026-10-01)",
            "Strong | Kubernetes in production | Kubernetes", "Verdict: Apply high"]
    desk = fake_desk(s, TODAY)
    for full in (True, False):
        assert "Gaps: none" in desk.card(JOB, 0, 1, full=full, body=body).text
    assert description(body)[1] == "full"


def test_one_requirement_is_still_needs_review(s):
    quote = "Join our team."
    _deps, result = screened(s, [{"text": "Teamwork", "terms": [], "kind": "other",
                                  "quote": quote}])
    assert result.verdict == "Needs review"


def test_it_is_on_the_work_list_as_only_an_introduction(s):
    deps, _result = screened(s)
    table = FakeProblemTable()
    jd_research.sync(table, deps.repo, deps.state, "dev", TODAY, 600, {})
    [row] = [p["values"] for p in table.pages]
    assert row["What the bot wrote"] == jd_research.ONLY_INTRO
    assert row["Root cause"] == "Not clear yet"


def test_the_day_rate_moves_a_job_once():
    state = FakeBotState()
    jd_rate.record(state, TODAY - timedelta(days=1), 2, ["b"])
    jd_rate.mark_without(state, "a", TODAY)
    jd_rate.mark_without(state, "a", TODAY)
    assert jd_rate.counts(state, TODAY) == (1, 3)


def test_jd_with_the_same_link_does_not_write_the_introduction_again():
    from test_jd_company_link import WORKABLE, WORKABLE_PAGE, desk_with, waiting_row

    d = desk_with({WORKABLE: WORKABLE_PAGE})
    d.jd(WORKABLE)  # the fake AI finds no requirement
    row = waiting_row(d)
    assert only_introduction(row["body"])
    row["Screen verdict"] = "Unscreened"
    body = list(row["body"])
    [reply] = d.jd(WORKABLE)
    assert "without any requirement" in reply.text and "Nothing changed." in reply.text
    assert waiting_row(d)["body"] == body
