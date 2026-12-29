"""SCREEN-08 (14 Dec, full test): /screen said "78 older jobs not screened" while /status said
23 to screen, and its progress line said "120 of 44 jobs checked"."""

from datetime import date, timedelta

from jobengine.screen.runner import fake_deps, screen_pending, work_counts
from jobengine.settings import load_settings

TODAY = date(2026, 10, 1)
OLD = TODAY - timedelta(days=20)
OLDER = [("LinkedIn", "https://www.linkedin.com/jobs/view/4000000001/"),
         ("LinkedIn", "https://www.linkedin.com/jobs/view/4000000002/"),
         ("Adzuna", "https://www.adzuna.nl/details/5000000001"),
         ("Company site", "https://careers.example.com/job/1"),
         ("Company site", "https://careers.example.com/job/2")]


def setup():
    s = load_settings("local", environ={})
    deps = fake_deps(s)
    for values in deps.repo.rows.values():
        values["Swept date"] = TODAY  # the fixture jobs were found today
    return s, deps


def add(deps, pid, board, url, swept, posted=None):
    deps.repo.rows[pid] = {"Company": f"Co {pid}", "Role": "DevOps Engineer", "Board": board,
                           "URL": url, "Status": "New", "Screen verdict": "Unscreened",
                           "Swept date": swept, "Posted date": posted}


def test_the_older_jobs_note_counts_what_status_counts():
    s, deps = setup()
    for n, (board, url) in enumerate(OLDER):
        add(deps, f"old-{n}", board, url, OLD)
    before = work_counts(deps.repo, deps.state)
    summary = screen_pending(s, deps, TODAY, scope="today")
    note = next(e for e in summary.errors if "older Unscreened" in e)
    # 2 LinkedIn jobs and 1 Adzuna snippet wait for /jd, as /status counts them: only the 2
    # company-site jobs are older jobs to screen (it said 5 before).
    assert "2 older Unscreened jobs not taken" in note
    assert before.waiting_jd >= 3


def test_the_progress_line_counts_the_jobs_it_looks_at():
    """20 LinkedIn jobs without a description use no AI; with 1 AI screening left the line
    said "10 of 1 jobs checked". SCREEN-15 (21 Dec): "(1 of 37 AI screenings)" became "1 sent
    to the AI so far (36 left of today's AI limit)"."""
    s, deps = setup()
    for n in range(20):
        add(deps, f"li-{n}", "LinkedIn", f"https://www.linkedin.com/jobs/view/41000000{n:02d}/",
            TODAY, posted=TODAY)
    lines = []
    screen_pending(s, deps, TODAY, progress=lines.append, limit=1)
    assert lines
    for line in lines:
        done, _, rest = line.removeprefix("Screening: ").partition(" of ")
        assert int(done) <= int(rest.split()[0]), line
        assert " sent to the AI so far (" in line and line.endswith(
            " left of today's AI limit)"), line
