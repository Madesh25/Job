"""F27-02 (7 Dec, Full test 2 C-03): /screen week said "daily limit 50 reached (50 screened
today)" after about 9 AI screenings; /screen all said "0 screened, 54 screened today". A job
that waits for /jd (a snippet only) asks no AI, but each run counted it as screened."""

from dataclasses import replace
from datetime import date

from test_snippet_waits import S, config_with

from jobengine.screen import daily
from jobengine.screen.runner import fake_deps, screen_pending

TODAY = date(2026, 10, 1)


def test_jobs_waiting_for_jd_do_not_count_against_the_limit():
    deps = fake_deps(S)
    deps = replace(deps, config=lambda: config_with(**{"screening.snippet_waits": "true"}))
    first = screen_pending(S, deps, TODAY)
    asked = sum(1 for r in first.results if r.llm_used)
    waiting = [r for r in first.results if r.verdict == "Unscreened"]
    assert waiting and not any(r.llm_used for r in waiting)
    assert daily.used_today(deps.state, TODAY) == asked
    screen_pending(S, deps, TODAY)  # the waiting rows come again, but cost nothing
    assert daily.used_today(deps.state, TODAY) == asked
