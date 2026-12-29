"""AUTO-MON-03 E (16 Dec): a tally of dry runs per site type (complete, partly, blocked), to see
which types are ready for auto-submit (apply.approvals_per_site = 3), in /autoapply status."""

from test_telegram_bot import Clock, settings

from jobengine.apply import form_bot, form_review
from jobengine.apply.form_bot import Answer, Field
from jobengine.bot_state import FakeBotState
from jobengine.screen.desk import fake_desk
from jobengine.sweep.fakes import FAKE_TODAY

GH = "https://job-boards.greenhouse.io/acme/jobs/123456"


class State(dict):
    def set(self, key, value):
        self[key] = value


def answers(required_left=0):
    done = [Answer(Field(ref="0", kind="text", label="Email*", required=True), value="x",
                   source="profile")]
    left = [Answer(Field(ref=f"l{i}", kind="text", label=f"Q{i}*", required=True),
                   note="no answer yet") for i in range(required_left)]
    optional = [Answer(Field(ref="o", kind="text", label="Website"), note="no answer yet")]
    return done + left + optional


def test_the_outcome_of_a_dry_run():
    assert form_review.outcome("", answers()) == "complete"  # an optional field may stay empty
    assert form_review.outcome("", answers(1)) == "partly"
    assert form_review.outcome("the page asks for a captcha.", []) == "blocked"


def test_the_tally_per_site_type():
    state = State()
    assert form_review.tally_line(state) == "Dry runs per site type: none counted yet."
    form_review.tally(state, GH, "", answers())
    form_review.tally(state, GH, "", answers(2))
    form_review.tally(state, "https://jobs.jobvite.com/egnyte/job/okF0Afwj/apply",
                      "this page has no application form", [])
    form_review.tally(state, "https://aptiv.wd5.myworkdayjobs.com/x", "refused", [])
    form_review.tally(state, "https://aptiv.wd5.myworkdayjobs.com/y", "refused", [])
    assert form_review.tally_line(state) == (
        "Dry runs per site type (complete/partly/blocked): Greenhouse 1/1/0, Workday 0/0/2, "
        "Jobvite 0/0/1.")


def test_each_dry_run_is_counted_and_shown_in_autoapply_status(monkeypatch):
    d = fake_desk(settings(), FAKE_TODAY, now=Clock())
    page_id = next(iter(d.repo.rows))
    d.repo.rows[page_id]["URL"] = "https://jobs.example.com/job/1"
    monkeypatch.setattr(form_bot, "dry_run", lambda *a, **k: form_bot.Result(
        url=a[1], opened=GH, answers=answers(1)))
    d.dry_run_job(page_id)
    [status] = d.autoapply_command("status")
    assert "Dry runs per site type (complete/partly/blocked): Greenhouse 0/1/0." in status.text


def test_one_name_per_site_and_greenhouse_embedded():
    """AUTO-MON-07 (21 Dec, /autoapply status): Apple was counted as 'jobs.apple.com' and as
    'Apple'; MongoDB's Greenhouse form (gh_jid on mongodb.com/careers) as 'mongodb.com'."""
    state = FakeBotState()
    state.set(form_review.TALLY_KEY, {"counts": {"jobs.apple.com": {"blocked": 2}}})
    form_review.tally(state, "https://jobs.apple.com/en-us/details/200688460", "x", [],
                      site="Apple")
    form_review.tally(state, "https://www.mongodb.com/careers/jobs/7?gh_jid=8349259", "", [])
    line = form_review.tally_line(state)
    assert "Apple 0/0/3" in line and "jobs.apple.com" not in line
    assert "Greenhouse 1/0/0" in line and "mongodb.com" not in line
    assert form_review.site_key("https://jobs.apple.com/en-us/details/1") == "Apple"


def test_old_host_counts_fold_into_their_site():
    """AUTO-MON-07 retest (21 Dec 21:04 IST): the MongoDB count saved before the fix stayed
    "mongodb.com"; JustJoin IT showed as its host."""
    state = FakeBotState()
    state.set(form_review.TALLY_KEY, {"counts": {"mongodb.com": {"complete": 1},
                                                 "Greenhouse": {"complete": 1}}})
    form_review.tally(state, "https://justjoin.it/job-offer/psi-sre", "", [])
    line = form_review.tally_line(state)
    assert "Greenhouse 2/0/0" in line and "mongodb.com" not in line
    assert "JustJoin IT 1/0/0" in line and "justjoin.it" not in line
