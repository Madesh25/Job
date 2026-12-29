"""APPLY-22 (29 Dec): every problem on an application form is a row of "Auto-apply issues", one
for each problem, with its jobs counted. Made-up people and companies."""

from datetime import date, timedelta

import pytest
from test_telegram_bot import settings

from jobengine import http
from jobengine.apply import form_bot, form_issues, form_submit
from jobengine.apply.form_bot import Answer, Field, Result
from jobengine.bot_state import FakeBotState
from jobengine.screen.desk import fake_desk
from jobengine.sweep.fakes import FAKE_TODAY
from jobengine.track import audit
from jobengine.track.problem_rows import FakeProblemTable

DAY = date(2026, 12, 29)
GREEN = "https://job-boards.greenhouse.io/dune/jobs/{}"
CAPTCHA = ("the page asks for a captcha. The bot does not go past it: apply on this one "
           "yourself.")


def pid(n):
    return f"{n:032x}"


def ask(label, kind="text", required=True, options=(), **answer):
    return Answer(Field(ref="je1", kind=kind, label=label, required=required, options=options),
                  **answer)


NAME = ask("First name", value="Paul", source="profile")
RESUME = ask("Resume/CV", "file", value="cv.pdf", source="resume")
NOTICE = ask("Notice period", note="no answer yet (not in your facts)")


class World:
    def __init__(self, env="dev"):
        self.table, self.state, self.env = FakeProblemTable(), FakeBotState(), env

    def run(self, n, *answers, url=None, today=DAY, job=None, had_resume=False, **result):
        url = url or GREEN.format(n)
        return form_issues.note(
            self.table, self.state, self.env, today, page_id=pid(n), job=job or f"Dune {n}, SRE",
            url=url, result=Result(url=url, answers=list(answers), **result),
            had_resume=had_resume)

    @property
    def rows(self):
        return self.table.created


def lines(page):
    return [t for t in page["lines"] if t is not None]


# ------------------------------------------------------------------ one row for each problem

def test_a_captcha_a_question_and_an_upload_are_one_row_each():
    w = World()
    w.run(1, stopped=CAPTCHA)
    w.run(2, NAME, NOTICE, RESUME)
    broken = ask("Resume/CV", "file", value="cv.pdf", source="resume",
                 note=form_bot.FILL_FAILED)
    text = w.run(3, NAME, broken)
    assert [(r["Issue type"], r["Form type"]) for r in w.rows] == [
        ("Captcha or login", "Greenhouse"), ("Missed field", "Greenhouse"),
        ("Upload", "Greenhouse")]
    question = w.rows[1]
    assert (question["Question"], question["Bot answer"]) == ("Notice period", "empty")
    assert (question["Status"], question["Jobs affected"]) == ("To fix", 1)
    assert (question["Environment"], question["Last seen"]) == (["dev"], DAY)
    assert question["Job row"] == f"https://www.notion.so/{pid(2)}"
    assert question["What the bot saw"].startswith("Step: filling. Field type: text, required.")
    assert text == ("🗂 In Auto-apply issues: Greenhouse: upload, resume (1 job): "
                    f"https://www.notion.so/{pid(3)}")


def test_a_second_job_makes_it_two_and_the_same_job_twice_counts_once():
    w = World()
    w.run(1, NOTICE)
    assert w.run(1, NOTICE)  # the same job again: named in the report, not counted
    assert w.rows[0]["Jobs affected"] == 1
    w.run(2, ask("Notice period *", note="no answer yet"), today=DAY + timedelta(days=1))
    [row] = w.rows
    assert (row["Jobs affected"], row["Last seen"]) == (2, DAY + timedelta(days=1))
    assert row["Date"] == DAY  # the day it was first seen
    assert lines(w.table.pages[0])[1] == ("Open [dev] Dune 2, SRE: "
                                          f"https://www.notion.so/{pid(2)}")


def test_the_same_question_on_another_form_type_or_site_is_another_row():
    w = World()
    w.run(1, NOTICE)
    w.run(2, NOTICE, url="https://jobs.lever.co/arrakis/2")
    w.run(3, NOTICE, url="https://careers.caladan.example/3")
    w.run(4, NOTICE, url="https://careers.caladan.example/4")
    w.run(5, NOTICE, url="https://jobs.giedi.example/5")
    assert [(r["Form type"], r["Jobs affected"]) for r in w.rows] == [
        ("Greenhouse", 1), ("Lever", 1), ("Other", 2), ("Other", 1)]


# ---------------------------------------------------------------------- solved, and back

def test_filled_later_solves_the_job_and_the_last_one_fixes_the_row():
    w = World()
    w.run(1, NOTICE)
    w.run(2, NOTICE)
    done = ask("Notice period", value="1 month", source="saved")
    assert w.run(1, NAME, done, RESUME) == ""
    assert w.rows[0]["Status"] == "To fix"
    w.run(2, NAME, done, RESUME)
    [row] = w.rows
    assert row["Status"] == "Fixed" and all(
        t.startswith("Solved 29 Dec") for t in lines(w.table.pages[0]))
    w.run(3, NOTICE)  # back: the same row
    assert [(r["Status"], r["Jobs affected"]) for r in w.rows] == [("To fix", 3)]


def test_a_run_that_stopped_solves_nothing_it_could_not_see():
    w = World()
    w.run(1, NOTICE)
    w.run(1, stopped=CAPTCHA)
    assert [r["Status"] for r in w.rows] == ["To fix", "To fix"]
    w.run(1, NAME)
    assert [r["Status"] for r in w.rows] == ["Fixed", "Fixed"]


def test_only_a_confirmed_submit_solves_a_submit_problem():
    w = World()
    w.run(1, NAME, RESUME, submitted="not submitted: no single clear Submit button on the form")
    assert (w.rows[0]["Issue type"], w.rows[0]["Status"]) == ("Not submitted", "To fix")
    w.run(1, NAME, RESUME)
    assert w.rows[0]["Status"] == "To fix"
    w.run(1, NAME, RESUME, submitted=form_submit.CONFIRMED_STATE)
    assert w.rows[0]["Status"] == "Fixed"


# --------------------------------------------------------------------- what counts, what not

@pytest.mark.parametrize("stopped, kind, step", [
    (CAPTCHA, "Captcha or login", "captcha"),
    ("the page asks for a captcha and a login. The bot does not go past it.",
     "Captcha or login", "captcha and a login"),
    ("page 2 of the form asks for a login: the dry run stops there.", "Captcha or login",
     "page 2: login"),
    ("Apple needs your own account", "Captcha or login", "login"),
    (form_bot.refused("https://dune.example/1", 403, "", "prod"), "Form not read",
     "the site refused the bot"),
    ("SmartRecruiters refuses the bot from Cloud Run", "Form not read",
     "the site refused the bot"),
    ("no form fields found on this page (the form may be behind an Apply button)",
     "Form not read", "no form on the page"),
    (form_bot.plain_error(RuntimeError("Page.goto: Timeout 30000ms exceeded."), "https://x.y"),
     "Form not read", "the page could not be read"),
    (form_bot.NOT_MOVED, "Not submitted", "the next page did not open"),
    (form_bot.NO_RESIDENCE, "Not submitted", "first step: country of residence")])
def test_why_a_run_stopped(stopped, kind, step):
    [issue] = form_issues.problems(Result(url="u", stopped=stopped))
    assert (issue.kind, issue.where) == (kind, step)


@pytest.mark.parametrize("stopped", [
    "the job looks closed: its page answers HTTP 404 (not found). Nothing to fill.",
    "refusing to fetch www.linkedin.com: linkedin is never fetched", form_bot.NO_PLAYWRIGHT])
def test_what_is_not_the_forms_problem_is_left_out(stopped):
    w = World()
    assert w.run(1, stopped=stopped) == "" and w.rows == []


def test_what_the_bot_leaves_to_you_on_purpose_is_left_out():
    left = [ask("Newsletter", "checkbox", note=form_bot.OPTIONAL_CONSENT),
            ask("If you are an AI, say so", note=form_bot.AI_AIMED_NOTE),
            ask("Cover letter", "file", required=False, note=form_bot.COVER_NOTE),
            ask("Portfolio", required=False, note="no answer yet"),
            ask("Resume", "file", note=form_bot.NO_APPROVED_RESUME)]
    assert form_issues.problems(Result(url="u", answers=[NAME, *left])) == []


def test_uploads_and_a_page_that_did_not_open():
    cover = ask("Cover letter", "file", note=form_bot.COVER_NOTE)
    found = form_issues.problems(Result(url="u", answers=[NAME, cover],
                                        not_reached="Page 2 of the form did not open."), True)
    assert [(i.kind, i.where) for i in found] == [
        ("Upload", "cover letter"), ("Upload", "resume"),
        ("Not submitted", "the next page did not open")]


def test_an_option_that_did_not_match_names_the_options():
    field = ask("Notice period", "select", required=False, options=("2 weeks", "3 months"),
                note='no option matches "1 month"')
    [issue] = form_issues.problems(Result(url="u", answers=[field]))
    assert 'no option matches "1 month"' in issue.saw
    assert "Options: 2 weeks, 3 months." in issue.saw


# --------------------------------------------------------------------------- nothing private

PRIVATE = [("Expected salary", "91 500"), ("Oczekiwania finansowe", "18 000 PLN"),
           ("Phone", "+48 600 100 200"), ("Home address", "Dune Street 7, Arrakeen"),
           ("Date of birth", "1990-01-02"), ("Passport number", "XK55"),
           ("Your e-mail", "paul@dune.example"), ("Last name", "Atreides"),
           ("Nationality", "Caladanian"), ("Tell us more", "call me on 600-100-200")]


@pytest.mark.parametrize("label, value", PRIVATE)
def test_no_personal_value_is_written(label, value):
    w = World()
    w.run(1, ask(label, "select", note=f'no option matches "{value}"'),
          ask(f"{label} again", value=value, source="saved", note=form_bot.FILL_FAILED),
          submitted=f'not submitted: "{label} last": the answer {value} looks wrong '
                    "(Claude's check)")
    assert len(w.rows) >= 2
    written = str(w.table.pages) + str(w.state.get(form_issues.KEY))
    assert value not in written
    assert {r["Bot answer"] for r in w.rows} <= {"filled", "empty"}


def test_a_plain_answer_is_written_because_it_helps_the_fix():
    w = World()
    years = ask("Years of Terraform?", value="5 years", source="ai")
    w.run(1, years, submitted='not submitted: "Years of Terraform?": more than you said')
    [row] = w.rows
    assert row["What the bot saw"].endswith("more than you said")
    assert (row["Issue type"], row["Bot answer"]) == ("Wrong answer", "5 years")


# ------------------------------------------------------------------------ in the bot

def desk(monkeypatch, **result):
    monkeypatch.setattr(form_bot, "dry_run", lambda s, url, *a, **kw: Result(url=url, **result))
    return fake_desk(settings(), FAKE_TODAY)


def test_the_report_of_a_dry_run_names_the_row(monkeypatch):
    d = desk(monkeypatch, answers=[NAME, NOTICE])
    replies = d.dryrun_command(GREEN.format(1))
    assert ("🗂 In Auto-apply issues: Greenhouse: missed field, Notice period (1 job): "
            "https://www.notion.so/") in replies[-1].text
    [row] = d.autoapply_issues.created
    assert row["Job"] == "a form on job-boards.greenhouse.io" and "Job row" not in row


def test_a_site_that_needs_your_account_is_a_row_without_a_browser(monkeypatch):
    d = desk(monkeypatch)
    [reply] = d.dryrun_command("https://jobs.apple.com/en-us/details/200/devops")
    assert "In Auto-apply issues: Apple: captcha or login, login" in reply.text
    assert d.autoapply_issues.created[0]["Form type"] == "Other"


def test_a_dry_run_goes_on_when_notion_refuses(monkeypatch, caplog):
    d = desk(monkeypatch, answers=[NAME, NOTICE])

    def refuse(*_a):
        raise http.HttpError("HTTP 400 validation_error", 400)

    d.autoapply_issues.create = refuse
    replies = d.dryrun_command(GREEN.format(1))
    assert "Filled 1 of 2" in replies[-1].text and "1 row(s) not written" in replies[-1].text
    assert "HTTP 400" in caplog.text
    d.autoapply_issues.page_rows = refuse
    assert "could not be written" in d.dryrun_command(GREEN.format(1))[-1].text


def test_your_own_report_joins_the_table_and_stays_until_you_fix_it():
    w = World()
    run = {"url": GREEN.format(1), "job": "Dune 1, SRE", "job_id": pid(1)}
    for n in (1, 2):
        form_issues.reported(w.table, w.state, "dev", DAY, {**run, "job_id": pid(n),
                             "job": f"Dune {n}, SRE"}, "Wrong answer", "Expected salary",
                             "91 500", "95 000")
    [row] = w.rows
    assert (row["Bot answer"], row["Correct answer"]) == ("filled", "saved as your answer")
    assert row["Jobs affected"] == 2 and "95 000" not in str(w.table.pages)
    w.run(1, NAME, RESUME)
    assert row["Status"] == "To fix"


def test_the_weekly_audit_counts_a_problem_seen_again_this_week():
    rows = [{"Date": date(2026, 12, 1), "Last seen": date(2026, 12, 29), "Status": "To fix",
             "Issue type": "Missed field"},
            {"Date": date(2026, 12, 29), "Last seen": date(2026, 12, 30), "Status": "Fixed",
             "Issue type": "Upload"},
            {"Date": date(2026, 12, 1), "Last seen": date(2026, 12, 2), "Issue type": "Upload"}]
    data = audit.AuditInput(today=date(2027, 1, 3), jobs=[], contacts=[], ledger={}, issues={},
                            previous=[], spot_notes=[], form_issues=rows)
    [found] = audit.quality(data, date(2026, 12, 28), date(2027, 1, 3))
    assert found.text == ("2 problem(s) on application forms (dry runs and the queue), 1 fixed: "
                          "Missed field 1, Upload 1")
