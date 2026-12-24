"""AUTO-MON-03 C (16 Dec): the Auto-apply Run Log row lists every job of the run, as a /dryrun
row does (filled X of Y, what was left, why Apply by hand), so the DEV autopilot watch can
check each job in Notion."""

from datetime import datetime

from test_telegram_bot import Clock, settings

from jobengine.apply import form_bot, form_submit
from jobengine.apply.form_bot import Answer, Field
from jobengine.screen.desk import fake_desk, job_line
from jobengine.sweep.fakes import FAKE_TODAY
from jobengine.track import run_log

WORKDAY = "https://aptiv.wd5.myworkdayjobs.com/en-US/APTIV_CAREERS/job/Krakow/DevOps_R1"


class Table:
    def __init__(self):
        self.rows = []

    def create(self, row, lines=None):
        self.rows.append((row, lines or []))


def answers(n_filled, left):
    done = [Answer(Field(ref=str(i), kind="text", label=f"Field {i}"), value="x",
                   source="profile") for i in range(n_filled)]
    rest = [Answer(Field(ref=f"l{i}", kind="text", label=f"{label}*", required=True),
                   note="no answer yet") for i, label in enumerate(left)]
    return done + rest


def test_the_line_of_one_dry_run():
    result = form_bot.Result(url="u", answers=answers(7, ["Salary", "Notice period"]))
    assert job_line("Acme, DevOps", result) == \
        "Acme, DevOps: filled 7 of 9; left: Salary, Notice period"
    result.submitted = "not submitted: a required question is empty"
    assert job_line("Acme, DevOps", result).endswith(
        "; Apply by hand: a required question is empty")
    many = form_bot.Result(url="u", answers=answers(1, ["A", "B", "C", "D", "E", "F"]))
    assert job_line("X", many) == "X: filled 1 of 7; left: A, B, C, D and 2 more"
    stopped = form_bot.Result(url="u", stopped="the page asks for a captcha.")
    assert job_line("X", stopped) == "X: stopped: the page asks for a captcha."
    done = form_bot.Result(url="u", submitted=form_submit.CONFIRMED_STATE)
    assert job_line("X", done) == "X: applied by the bot (confirmed)"


def test_the_auto_apply_row_lists_each_job(monkeypatch):
    s = settings().model_copy(update={"app_env": "dev"})
    d = fake_desk(s, FAKE_TODAY, now=Clock())
    ids = list(d.repo.rows)[:3]
    urls = ["https://jobs.example.com/job/111111", WORKDAY, "https://jobs.example.com/job/333333"]
    for page_id, url in zip(ids, urls, strict=True):
        d.repo.rows[page_id].update({"URL": url, "Status": "Resume built"})

    def page(url):
        if url.endswith("333333"):
            return url, "<html><body>This job is no longer available</body></html>"
        return url, "<html><body>DevOps Engineer. Apply now</body></html>"

    d.get_page = page
    monkeypatch.setattr(form_bot, "dry_run", lambda *a, **k: form_bot.Result(
        url=a[1], answers=answers(7, ["Salary"])))
    table = Table()
    with run_log.recorded("Auto-apply", table, lambda: datetime(2026, 12, 16, 9, 0)) as run:
        for page_id in ids:
            run.note(d.dry_run_job(page_id, submit=True))
    [(row, lines)] = table.rows
    names = [f"{d.repo.rows[p]['Company']}, {d.repo.rows[p]['Role']}" for p in ids]
    summary = row["Summary"].splitlines()
    assert summary[0] == f"{names[0]}: filled 7 of 8; left: Salary"
    assert summary[1] == f"{names[1]}: Apply by hand, Workday refuses the bot from Cloud Run"
    assert summary[2].startswith(f"{names[2]}: marked expired, the posting looks closed")
    assert lines[0] == "Jobs in this run (3):"
    assert lines[1] == f"- {summary[0]}"


def test_a_run_with_no_job_is_as_before():
    run = run_log.Run("Daily check", datetime(2026, 12, 16, 9, 0))
    run.note(["one", "two"])
    assert run.summary() == "one\ntwo"
    assert run.body() == ["one", "two"]
