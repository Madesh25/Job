"""FETCH-19 part E (23 Dec, DEV): max_seconds 150 starts about 13 look-ups in a /fetch (67 of
80 not finished), and some 227 jobs waited. The new jobs of this /fetch go first; the
afternoon check may go on with the backlog longer; the summary says what was looked up and
what waits."""

from test_job_links import BOARDS, deps, row

from jobengine.jobctl import CONTROL
from jobengine.sweep import job_links
from jobengine.sweep.models import SweepSummary


def three():
    d = deps([row(company="Old One"), row(company="Old Two"), row(company="Brand New")])
    d.s.sweep["job_links"] = {**(d.s.sweep.get("job_links") or {}), "workers": 1,
                              "max_seconds": 150, "backlog_seconds": 450}
    return d


def clock(monkeypatch, seconds):
    """The clock passes `seconds` for each job started (the deadline is read first)."""
    now = [0.0]

    def tick():
        value = now[0]
        now[0] += seconds
        return value

    monkeypatch.setattr(job_links, "_clock", tick)


def started(d):
    return [pid for pid in ("p0", "p1", "p2") if pid in (
        d.state.get(job_links.KEY) or {}).get("tried", {})]


def test_the_new_jobs_of_this_fetch_are_looked_up_first(monkeypatch):
    clock(monkeypatch, 100.0)  # the start, then one job in time
    d = three()
    result = job_links.run(d, BOARDS, first={"p2"})
    assert started(d) == ["p2"]  # the new job, although it is the last row
    assert result.again == 2


def test_the_afternoon_check_goes_on_longer_with_the_backlog(monkeypatch):
    d = three()
    clock(monkeypatch, 100.0)
    assert job_links.run(d, BOARDS).again == 2  # a /fetch: 150 seconds, one job
    d = three()
    clock(monkeypatch, 100.0)
    with CONTROL.job("scheduled check"):
        assert job_links.run(d, BOARDS).again == 0  # all three in 450 seconds


def test_the_summary_says_how_many_were_looked_up_and_how_many_wait():
    summary = SweepSummary(direct_links=["a", "b"], direct_links_tried=80,
                           direct_links_again=67)
    assert "Own job link found: 2 of 13 looked up, 67 wait for the next /fetch" in (
        summary.short_text())
    full = summary.friendly_text()
    assert "2 of 13 alert jobs looked up" in full and "67 wait for the next /fetch" in full
    assert "2 of 13 looked up\n" in SweepSummary(direct_links=["a", "b"], direct_links_tried=13
                                                 ).short_text() + "\n"
