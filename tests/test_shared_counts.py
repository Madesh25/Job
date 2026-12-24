"""F26-02 (7 Dec, Full test 1 A-07, C-04, F-05, F-06): /next said "/screen (312 waiting)"
while /status had New 70, and the jobs waiting for a description were 6, 7, 16 or 17
depending on the command. One count each (runner.work_counts), the same in every command."""

from test_review_one_at_a_time import make_desk

from jobengine.screen.models import ScreenSummary
from jobengine.screen.runner import work_counts


def test_one_count_in_next_status_and_screen():
    d = make_desk()
    some = next(pid for pid, v in d.repo.rows.items() if v.get("Screen verdict") != "Unscreened")
    d.repo.rows[some].update({"Screen verdict": "Unscreened", "Status": "Expired"})  # S5
    counts = work_counts(d.repo, d.state)
    next_text = d.next_command()[0].text
    assert f"({counts.to_screen} waiting)" in next_text
    assert f"({counts.waiting_jd} waiting)" in next_text
    assert f"({counts.ready} ready)" in next_text
    status = d.status_lines()
    assert status.endswith(counts.line())
    assert counts.line() == (f"To do: {counts.to_screen} to screen (/screen all), "
                             f"{counts.waiting_jd} waiting for a description (/jd, all days), "
                             f"{counts.ready} ready in /pending")
    screen = d._summary_text(ScreenSummary(waiting_for_jd=3, waiting_scope="found today"))
    assert f"{counts.waiting_jd} waiting for JD (all days)" in screen


def test_expired_rows_are_not_to_screen():
    d = make_desk()
    before = work_counts(d.repo, d.state).to_screen
    pid = next(p for p, v in d.repo.rows.items() if v.get("Screen verdict") != "Unscreened")
    d.repo.rows[pid].update({"Screen verdict": "Unscreened", "Status": "Expired"})
    assert work_counts(d.repo, d.state).to_screen == before
    d.repo.rows[pid]["Status"] = "New"
    assert work_counts(d.repo, d.state).to_screen in (before, before + 1)  # +1 unless it waits


def test_stats_works_says_its_unscreened_is_every_job_found():
    from jobengine.track import what_works

    jobs = [{"Board": "Adzuna", "Screen verdict": "Unscreened", "Status": "Expired"},
            {"Board": "Adzuna", "Screen verdict": "Apply high", "Status": "Applied"}]
    text = what_works.text(jobs)
    assert "- Unscreened (all found, also expired): 1 > " in text
