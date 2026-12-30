"""FETCH-42 part B (29 Dec): 113 new jobs came in one /fetch, 8 were looked up on their
company's site and 57 were left. The calls after the afternoon check go on with that look-up,
one round each, until every waiting job was looked up once."""

from types import SimpleNamespace

import pytest
from test_afternoon_check import check_desk
from test_autopilot_schedule import Clock, Fetch
from test_runner import TODAY, S

from jobengine.bot_state import FakeBotState
from jobengine.jobctl import CONTROL
from jobengine.notion_repo import FakeJobsRepo
from jobengine.screen import check
from jobengine.sweep.runner import LookUp, fake_deps, look_up_waiting


class Rounds:
    """The look-up, one prepared result per call."""

    def __init__(self, *results):
        self.results, self.jobs = list(results), []

    def __call__(self, progress):
        self.jobs.append(CONTROL.running)
        return self.results.pop(0)


def ran_check(tmp_path, *results):
    clock = Clock(hour=15, minute=0)
    d = check_desk(tmp_path, clock)
    d.look_up = Rounds(*results)
    assert d.check_scheduled(Fetch())  # 15:00, the check itself: no look-up round
    assert d.look_up.jobs == []
    return d, clock


def at(clock, hour, minute):
    clock.now = clock.now.replace(hour=hour, minute=minute)


def test_the_later_calls_go_on_until_nothing_is_left(tmp_path):
    d, clock = ran_check(tmp_path, LookUp(34, ["Dune Data, DevOps Engineer"], 46, True),
                         LookUp(30, [], 16, True), LookUp(16, [], 0, False))
    fetch = Fetch()
    at(clock, 15, 30)
    first = d.check_scheduled(fetch)
    assert "34 more waiting jobs looked up, 1 found" in first[0].text
    assert "46 are left for the next round" in first[0].text
    assert "- Dune Data, DevOps Engineer" in first[0].text
    assert first[1].text.startswith("Screening done:")  # the text found is screened at once
    at(clock, 16, 0)
    assert len(d.check_scheduled(fetch)) == 1  # nothing found: nothing to screen
    at(clock, 16, 30)
    assert "Every waiting job was looked up once." in d.check_scheduled(fetch)[0].text
    assert d.check_scheduled(fetch) is None and len(d.look_up.jobs) == 3
    assert fetch.calls == 0  # never a second job search
    assert set(d.look_up.jobs) == {"scheduled check"}  # with the longer time


def test_not_before_the_check_nor_after_its_window_nor_twice_as_long(tmp_path):
    clock = Clock(hour=14, minute=30)
    d = check_desk(tmp_path, clock)
    d.look_up = Rounds()
    assert d.check_scheduled(Fetch()) is None
    d, clock = ran_check(tmp_path, *[LookUp(1, [], 5, True)] * 9)
    at(clock, 17, 1)
    assert d.check_scheduled(Fetch()) is None
    at(clock, 16, 0)
    with CONTROL.job("/fetch"):
        assert d.check_scheduled(Fetch()) is None
    for _ in range(9):
        d.check_scheduled(Fetch())
    assert len(d.look_up.jobs) == check.MAX_ROUNDS


def test_a_round_that_breaks_is_counted(tmp_path):
    d, clock = ran_check(tmp_path)

    def broken(progress):
        raise RuntimeError("Notion did not answer")

    d.look_up = broken
    at(clock, 15, 30)
    with pytest.raises(RuntimeError):
        d.check_scheduled(Fetch())
    assert d.state.get(check.MORE_KEY)["rounds"] == 1 and CONTROL.running is None


def test_runnow_lookup_runs_a_round_now(tmp_path):
    d = check_desk(tmp_path, Clock(hour=9, minute=0), **{check.SWITCH_KEY: "false"})
    d.look_up = Rounds(LookUp(5, [], 2, True), LookUp())
    replies = d.run_now_command("lookup", None)
    assert "5 more waiting jobs looked up, 0 found" in replies[1].text
    assert d.state.get(check.MORE_KEY) is None  # the scheduled rounds still come
    assert "No waiting job is left to look up" in d.run_now_command("lookup", None)[1].text
    assert "/runnow lookup - Company look-up, after the afternoon check" in (
        d.run_now_command("", None)[0].text)


def test_runnow_lookup_in_the_bot_does_not_stop_itself(tmp_path):
    """FETCH-45 A (prod, 29 Dec): the command held the job lock that the look-up waits for, so
    it ended after 2 seconds while 70 jobs waited."""
    from test_runnow_progress import run

    d = check_desk(tmp_path, Clock(hour=23, minute=9), **{check.SWITCH_KEY: "false"})
    d.look_up = Rounds(LookUp(5, [], 2, True), LookUp())
    assert any("5 more waiting jobs looked up" in text for _kind, text in run(d, "lookup"))
    assert CONTROL.running is None


def test_runnow_lookup_says_what_is_running(tmp_path):
    d = check_desk(tmp_path, Clock(hour=9, minute=0))
    d.look_up = Rounds(LookUp(5, [], 2, True))
    with CONTROL.job("/fetch"):
        text = d.run_now_command("lookup", None)[1].text
    assert text.startswith("Not started: /fetch is running.") and not d.look_up.jobs


def result(tried, again, labels=()):
    return SimpleNamespace(tried=tried, again=again, labels=list(labels))


@pytest.mark.parametrize("found, looked_up, left, more", [
    (result(57, 23, ["Dune, SRE"]), 34, 23, True), (result(20, 0), 20, 0, False),
    (result(80, 0), 80, 0, True),  # as many as one round takes: more may wait
    (result(12, 12), 0, 12, False),  # it reached nothing: the same again helps nobody
    (result(0, 0), 0, 0, False)])
def test_a_round_reports_what_it_did(found, looked_up, left, more):
    asked = []

    def links(repo, config, state, today, boards, with_body, say, companies, first):
        asked.append((boards, first))
        return found

    deps = fake_deps(S, repo=FakeJobsRepo([]))
    deps.links = links
    out = look_up_waiting(S, deps, FakeBotState(), TODAY)
    assert (out.looked_up, out.left, out.more) == (looked_up, left, more)
    assert out.found == list(found.labels)
    [(boards, first)] = asked
    assert "LinkedIn" in boards and "Adzuna" in boards and first is None


def test_without_a_table_nothing_happens():
    deps = fake_deps(S)
    deps.repo = None
    assert look_up_waiting(S, deps, FakeBotState(), TODAY) == LookUp()
