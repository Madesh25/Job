"""SCREEN-22 (31 Dec, prod): Rabobank's Early Career Program was the first Apply high. It asks that
you live in the Netherlands and graduated just now, and it pays less than the visa minimum."""

import pytest
from test_telegram_bot import desk  # noqa: F401
from test_visa import CONFIG, ie, nl, salary

from jobengine.bot_state import FakeBotState
from jobengine.config_store import ConfigStore
from jobengine.notion_repo import FakeJobsRepo
from jobengine.reference import Reference
from jobengine.screen import runner, tiering, visa
from jobengine.screen.gates import pre_gate
from jobengine.screen.models import Extraction, JobRow
from jobengine.settings import load_settings
from jobengine.sweep import fit
from jobengine.sweep.fakes import FAKE_TODAY
from jobengine.sweep.models import SweepSummary
from jobengine.sweep.runner import _count

S = load_settings("local", {})
RABOBANK = """What do you bring?
Must-haves:
· Recently graduated from a IT bachelors or Masters in the Netherlands, and after that no more \
than 2 years of work experience.
· You currently live in the Netherlands
· Experience with Python, Azure DevOps, Azure or Kubernetes."""
PAY = "Gross monthly salary between € 3.516 and € 5.021"


# ---------------------------------------------------------------- A: residents

@pytest.mark.parametrize("line", [
    "You currently live in the Netherlands", "· You currently live in the Netherlands",
    "You must live in the Netherlands.", "You are based in the Netherlands",
    "You already reside in the Netherlands", "Candidates must live in the Netherlands",
    "Currently living in the Netherlands", "Must live in the Netherlands",
    "You must be living in the Netherlands", "Je woont in Nederland",
    "Je bent woonachtig in Nederland"])
def test_you_must_live_there_now(line):
    text = f"What we ask:\n{line}\n3 years of Linux."
    assert fit.cannot_take("Netherlands", text) == fit.RESIDENTS
    assert fit.skip_reason(fit.RESIDENTS) == "No sponsorship"


@pytest.mark.parametrize("line", [
    "You will be based in the Netherlands", "Our office is based in the Netherlands",
    "Our team lives in the Netherlands", "You live within an hour of Utrecht",
    "You live in the Netherlands or are willing to relocate",
    "If you live in the Netherlands, we pay your travel costs",
    "Do you live in the Netherlands?", "You must be based in the Netherlands for this role",
    "Our clients are based in the Netherlands", "You live in Poland",
    "Living in the Netherlands is a plus", "Once you live in the Netherlands we help with Dutch",
    "You do not have to live in the Netherlands"])
def test_other_lines_about_the_country_do_not_skip(line):
    assert not fit.residents_only(f"What we ask:\n{line}\n3 years of Linux.", "Netherlands")


@pytest.mark.parametrize("offer", ["We offer relocation support and a visa.",
                                   "We help you with your relocation.",
                                   "Visa sponsorship is available."])
def test_a_posting_that_helps_you_to_come_is_left_to_the_screening(offer):
    assert not fit.residents_only(f"You live in the Netherlands\n{offer}", "Netherlands")


def test_the_country_is_the_jobs_own():
    assert fit.residents_only("You currently live in Ireland", "Ireland")
    assert not fit.residents_only("You currently live in Ireland", "Netherlands")
    assert not fit.residents_only("You currently live in the Netherlands", None)


# ---------------------------------------------------------------- A: graduates and starters

@pytest.mark.parametrize("line", [
    RABOBANK.splitlines()[2], "You have recently graduated", "You are a recent graduate",
    "Only for recent graduates", "No more than 2 years of work experience",
    "Up to two years of relevant experience", "Maximum of 2 years of professional experience",
    "You graduated in the last 2 years", "You graduated with a degree in IT in the past year"])
def test_only_for_graduates(line):
    text = f"What we ask:\n{line}\nAzure."
    assert fit.cannot_take("Netherlands", text) == fit.GRADUATES
    assert fit.skip_reason(fit.GRADUATES) == "Other"  # no new option without your yes


@pytest.mark.parametrize("line", [
    "We have recently graduated from startup to scale-up", "At least 2 years of experience",
    "Recent graduates are welcome", "For recent graduates or experienced engineers",
    "2 years of work experience", "No more than 2 years of experience with Go is needed, but at "
    "least 4 with Linux", "Candidates with up to 2 years of experience will not be considered",
    "Our company has no more than 2 offices"])
def test_other_lines_about_years_do_not_skip(line):
    assert not fit.graduates_only(f"What we ask:\n{line}\nAzure.")


@pytest.mark.parametrize("title, early", [
    ("Junior DevOps Engineer - Early Career Program IT", True), ("Graduate Program Cloud", True),
    ("DevOps Traineeship", True), ("Trainee Cloud Engineer", True),
    ("DevOps Engineer", False), ("Junior DevOps Engineer", False),
    ("Career Platform Engineer", False)])
def test_a_programme_for_starters_is_never_apply_high(title, early):
    assert fit.early_career(title) is early
    row = JobRow(page_id="p", company="Dune", role=title, country="Netherlands")
    ext = Extraction(sponsorship_value="stated_yes")
    got = tiering.tier(row, ext, Reference.fake(), [], [], "full")
    assert (tiering.EARLY_CAREER_NOTE in got.notes) is early
    if early:
        assert got.verdict == "Needs review"


def test_rabobank_is_skipped_for_free():
    row = JobRow(page_id="p", company="rabobank", country="Netherlands",
                 role="Junior DevOps Engineer - Early Career Program IT")
    hit = pre_gate(row, None, jd=RABOBANK)
    assert (hit.gate, hit.reason, hit.detail) == (7, "No sponsorship", fit.RESIDENTS)


def test_the_fetch_report_counts_them_by_their_own_name():
    summary = SweepSummary()
    _count(summary, fit.RESIDENTS)
    _count(summary, fit.GRADUATES)
    assert (summary.no_sponsorship, summary.for_graduates, summary.needs_language) == (1, 1, 0)
    assert summary.not_for_you() == 2


# ---------------------------------------------------------------- B: the salary warning

def flags(row, text, config=None):
    return visa.visa_checks(row, salary(text), Reference.fake(), config or
                            ConfigStore.from_values({}), None, S)


def test_the_flag_comes_without_a_config_row():
    low = flags(nl("Rabobank"), PAY)
    assert visa.SALARY_LOW in low.flags
    assert ("The posted salary starts below the visa minimum, and its middle is below it too "
            "(EUR 54,276 a year, EUR 4,523 a month).") in low.notes
    assert visa.SALARY_LOW in flags(ie("Northwind"), "EUR 36,000 per year").flags
    assert visa.SALARY_LOW not in flags(ie("Northwind"), "EUR 45,000 per year").flags


@pytest.mark.parametrize("text, part", [
    ("EUR 3,000 - 4,000 per month", visa.TOP), (PAY, visa.MIDDLE),
    ("EUR 4,000 - 6,500 per month", visa.START), ("EUR 4,600 - 6,500 per month", None),
    ("EUR 4,000 per month", visa.TOP), ("EUR 40 per hour", None), ("GBP 30,000 per year", None),
    ("EUR 4,600 - 5,000 per month, EUR 1,400 budget", None),
    ("EUR 5,000 per month and a budget of EUR 1,400", None), ("good salary", None)])
def test_which_part_is_below_the_minimum(text, part):
    found = visa.below_minimum(S, "Netherlands", text)
    assert (found[0] if found else None) == part


def test_poland_has_no_minimum_and_config_wins():
    assert visa.salary_warning(S, "Poland", "18 000 - 24 000 PLN per month") == ""
    own = ConfigStore.from_values({"visa.salary_threshold.netherlands": "40000"})
    assert visa.below_minimum(S, "Netherlands", PAY, own) is None or \
        visa.below_minimum(S, "Netherlands", PAY, own)[1] == 40000
    assert visa.visa_checks(nl("X"), salary(PAY), Reference.fake(), CONFIG, None).flags is not None


def test_a_salary_whose_top_is_below_is_never_an_apply():
    row = JobRow(page_id="p", company="Dune", role="DevOps Engineer", country="Netherlands")
    got = tiering.tier(row, Extraction(sponsorship_value="stated_yes"), Reference.fake(), [], [],
                       "full", salary_too_low=True)
    assert got.verdict == "Needs review" and tiering.SALARY_TOP_NOTE in got.notes


def test_the_card_warns_also_for_a_job_screened_before(desk):  # noqa: F811
    row = JobRow(page_id="p", company="rabobank", role="DevOps Engineer", country="Netherlands",
                 salary=PAY)
    [line] = desk._salary_line(row)
    assert "its middle is below it too" in line and "EUR 4,523 a month" in line
    assert desk._salary_line(JobRow(page_id="p", company="x", role="y",
                                    country="Netherlands")) == []


# ---------------------------------------------------------------- the jobs that wait already

class Deps:
    def __init__(self, repo, state, write=True):
        self.repo, self.state, self.write = repo, state, write


def waiting():
    def job(pid, role, text, **more):
        return {"page_id": pid, "Company": pid, "Role": role, "Country": "Netherlands",
                "Status": "Screened", "Screen verdict": "Apply high",
                "body": ["Description source: company page (full)", text + "\n" + "Azure. " * 150],
                **more}
    return FakeJobsRepo([
        job("rabobank", "Junior DevOps Engineer", RABOBANK),
        job("trainee", "DevOps Traineeship", "Three years of Linux."),
        job("dutch", "DevOps Engineer", "Fluent Dutch is required."),  # an old rule: your choice
        job("fine", "DevOps Engineer", "Three years of Linux."),
        job("approved", "DevOps Engineer", RABOBANK, Status="Approved")])


def test_waiting_jobs_are_read_once_more_with_the_new_rules_only():
    repo, state = waiting(), FakeBotState()
    lines = runner.free_rules_again(S, Deps(repo, state), FAKE_TODAY)
    assert lines == ["New free rules, waiting jobs now Skip: rabobank, Junior DevOps Engineer",
                     "New free rules, waiting jobs now Needs review: trainee, DevOps Traineeship"]
    now = {pid: row["Screen verdict"] for pid, row in repo.rows.items()}
    assert now == {"rabobank": "Skip", "trainee": "Needs review", "dutch": "Apply high",
                   "fine": "Apply high", "approved": "Apply high"}
    assert repo.rows["rabobank"]["Skip reason"] == "No sponsorship"
    assert repo.rows["rabobank"]["body"][-1].startswith("Screening check (")
    repo.rows["rabobank"]["Screen verdict"] = "Apply high"  # you bring it back: it stays
    assert runner.free_rules_again(S, Deps(repo, state), FAKE_TODAY) == []
    assert runner.free_rules_again(S, Deps(waiting(), FakeBotState(), False), FAKE_TODAY) == []
