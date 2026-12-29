"""FETCH-19 part D (23 Dec, DEV): T-Mobile's NoFluffJobs page now gives 2,345 characters, but
fill_waiting left out every row tried in the last 7 days (waiting.recently_tried). When the
look-up gets better (LOOKUP_VERSION), those days are forgotten once."""

from datetime import date

from test_backfill_and_fixes import PAGE, row

from jobengine.bot_state import FakeBotState
from jobengine.notion_repo import FakeJobsRepo
from jobengine.screen import waiting
from jobengine.sweep import backfill
from jobengine.sweep.job_links import LOOKUP_VERSION

TODAY = date(2026, 12, 23)
LINK = "https://nofluffjobs.com/pl/job/telecom-platform-engineer-t-mobile-polska-warszawa"


def tried_yesterday(version=None):
    state = FakeBotState()
    waiting.note(state, ["tmo"], date(2026, 12, 22), tried=True)
    if version is not None:
        state.set(waiting.KEY, {**state.get(waiting.KEY), "version": version})
    return state


def run(state):
    repo = FakeJobsRepo([row("tmo", "NoFluffJobs", LINK)])
    read = []
    filled = backfill.fill_waiting(repo, lambda url: read.append(url) or (url, PAGE), set(),
                                   state=state, today=TODAY)
    return filled, read


def test_a_new_look_up_version_reads_the_recently_tried_rows_once():
    state = tried_yesterday(version=LOOKUP_VERSION - 1)
    filled, read = run(state)
    assert read == [LINK] and filled == ["Co tmo, DevOps Engineer"]
    assert state.get(waiting.KEY)["version"] == LOOKUP_VERSION


def test_a_state_saved_before_this_change_counts_as_a_new_version():
    filled, read = run(tried_yesterday())
    assert read == [LINK]


def test_with_the_same_version_the_seven_days_still_hold():
    filled, read = run(tried_yesterday(version=LOOKUP_VERSION))
    assert read == [] and filled == []


def test_the_rows_stay_noted_for_jd_and_the_version_is_kept_by_later_notes():
    state = tried_yesterday(version=LOOKUP_VERSION - 1)
    assert waiting.due_after_new_lookup(state, TODAY, LOOKUP_VERSION) == 1
    assert "tmo" in waiting.noted(state) and "tmo" not in waiting.recently_tried(state, TODAY)
    assert waiting.due_after_new_lookup(state, TODAY, LOOKUP_VERSION) == 0  # once
    waiting.note(state, ["other"], TODAY)
    waiting.forget(state, ["tmo"])
    assert state.get(waiting.KEY)["version"] == LOOKUP_VERSION
    assert waiting.noted(state) == {"other": TODAY.isoformat()}
