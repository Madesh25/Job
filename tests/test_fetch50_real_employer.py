"""FETCH-50 (31 Dec, prod): LINKIT's Platform Engineer waited twice in /pending, as a job of JSON
Resume and of MexicoDev. The texts are the real ones, shortened."""

import pytest
from test_fetch26_not_for_you import COUNTRIES, RULES

from jobengine.bot_state import FakeBotState
from jobengine.notion_repo import FakeJobsRepo
from jobengine.screen import runner
from jobengine.settings import load_settings
from jobengine.sweep import normalize
from jobengine.sweep.fakes import FAKE_TODAY
from jobengine.sweep.models import RawPosting, Skipped

S = load_settings("local", {})
TITLE = "Platform Engineer / SRE / DevOps Engineer"
LINE = f"LINKIT | {TITLE} | Utrecht, Hybrid (NL) | Full-time"
SNIPPET = f"h3{LINE} /h3pAt LINKIT we fill the gap between how fast IT moves"
MEXICO = ("Open to applicants in Not stated\n* Transparency One of pay is described. “At LINKIT we "
          f"fill the gap”\n* One working condition is stated. “{LINE}”\nOriginal text\n----\n"
          f"{LINE}At LINKIT we fill the gap")


def posting(company, text, title=TITLE):
    return RawPosting(source="adzuna", board="Adzuna", title=title, company=company,
                      location_text="Netherlands", url="https://x.example/1", posting_id="1",
                      description=text, description_is_snippet=True)


@pytest.mark.parametrize("text", [
    LINE, SNIPPET, MEXICO, f"<h3>{LINE}</h3><p>At LINKIT</p>", f"**{LINE}**",
    LINE.replace("|", "\\|")])
def test_the_text_names_the_employer(text):
    assert normalize.employer_in_text(text, TITLE, RULES) == "LINKIT"


@pytest.mark.parametrize("text", [
    "", None, "We are looking for a Platform Engineer in Utrecht.",
    "Home | Jobs | About us | Contact", "LINKIT | Data Engineer | Utrecht",  # another title
    f"LINKIT | {TITLE}",  # no place: too little to be sure
    f"MexicoDev | {TITLE} | Utrecht", f"Jobgether | {TITLE} | Utrecht",  # a site again
    f"Utrecht | {TITLE} | Hybrid", f"DevOps Engineer | {TITLE} | Utrecht",
    f"{TITLE} | {TITLE} | Utrecht"])
def test_a_text_that_does_not_name_it_for_sure(text):
    assert normalize.employer_in_text(text, TITLE, RULES) == ""


def test_a_new_posting_gets_its_employer_or_is_not_saved():
    job = normalize.normalize(posting("JSON Resume", SNIPPET), RULES, COUNTRIES)
    assert (job.company, job.via) == ("LINKIT", "JSON Resume")
    assert job.dedupe_key.startswith("linkit|")
    none = normalize.normalize(posting("MexicoDev", "We need you."), RULES, COUNTRIES)
    assert isinstance(none, Skipped) and none.reason == normalize.JOB_SITE
    own = normalize.normalize(posting("Dune Data", SNIPPET), RULES, COUNTRIES)
    assert (own.company, own.via) == ("Dune Data", "")  # only for a job site


@pytest.mark.parametrize("long, short, same", [
    (TITLE, "Platform Engineer", True), (TITLE, "DevOps Engineer", True), (TITLE, "SRE", False),
    (TITLE, "Data Engineer", False), ("Platform Engineer", "Platform Engineer", False)])
def test_one_of_the_titles(long, short, same):
    assert normalize.one_of_the_titles(long, short) is same


# ---------------------------------------------------------------- the rows that wait already

class Deps:
    def __init__(self, repo, state, write=True):
        self.repo, self.state, self.write = repo, state, write


def table(*more):
    def row(pid, company, text, **values):
        return {"page_id": pid, "Company": company, "Role": TITLE, "Country": "Netherlands",
                "Status": "Screened", "Screen verdict": "Apply low", "body": [text], **values}
    return FakeJobsRepo([
        row("json", "JSON Resume", SNIPPET), row("mexico", "MexicoDev", MEXICO),
        row("silent", "MexicoDev", "We need you."), row("dune", "Dune Data", SNIPPET), *more])


SAVED = {"page_id": "linkit", "Company": "LINKIT", "Role": "Platform Engineer", "body": [],
         "Country": "Netherlands", "Status": "Screened", "Screen verdict": "Skip"}


def test_both_rows_are_copies_of_linkits_job():
    repo, state = table(SAVED), FakeBotState()
    lines = runner.real_employers(S, Deps(repo, state), FAKE_TODAY)
    assert lines == ["JSON Resume is a copy of LINKIT, Platform Engineer: skipped",
                     "MexicoDev is a copy of LINKIT, Platform Engineer: skipped"]
    for pid in ("json", "mexico"):
        assert repo.rows[pid]["Screen verdict"] == "Skip"
        assert "the same job as the row \"LINKIT, Platform Engineer\"" in repo.rows[pid]["body"][-1]
    assert repo.rows["silent"]["Screen verdict"] == repo.rows["dune"]["Screen verdict"] == (
        "Apply low")
    repo.rows["json"]["Screen verdict"] = "Apply low"  # you bring it back: it stays
    assert runner.real_employers(S, Deps(repo, state), FAKE_TODAY) == []
    assert runner.real_employers(S, Deps(table(SAVED), FakeBotState(), False), FAKE_TODAY) == []


def test_without_a_saved_job_the_row_gets_its_employer():
    repo = table({**SAVED, "Country": "Poland"})
    lines = runner.real_employers(S, Deps(repo, FakeBotState()), FAKE_TODAY)
    assert lines[0] == f"JSON Resume is LINKIT: {TITLE}"
    assert repo.rows["json"]["Company"] == "LINKIT"
    assert repo.rows["json"]["Dedupe key"].startswith("linkit|")
    # the second copy is then a copy of the first
    assert lines[1] == f"MexicoDev is a copy of LINKIT, {TITLE}: skipped"
