"""FETCH-23 part C (24 Dec): one job, two rows. A near spelling of the company ("Groupe SII"
and "Sii", "Rado Bank" for "Rabobank") or the same title words in another order joins the
existing row, in the same place and only when exactly one row fits."""

from datetime import date

from jobengine.notion_repo import FakeJobsRepo
from jobengine.settings import load_settings
from jobengine.sweep import fakes
from jobengine.sweep.models import RawPosting, SourceResult
from jobengine.sweep.normalize import dedupe_key, near_company
from jobengine.sweep.runner import SweepDeps, run_sweep

S = load_settings("local", {})
TODAY = date(2026, 10, 1)  # the fixtures' strategy date allows a /fetch on this day


def existing(company, role, city, country="Netherlands", pid="old"):
    return {"page_id": pid, "Company": company, "Role": role, "City": city, "Country": country,
            "Dedupe key": dedupe_key(company, role, city, country), "Posting IDs": "gmail:1",
            "Times seen": 1, "First seen": date(2026, 9, 28), "Status": "New",
            "Screen verdict": "Unscreened"}


def sweep(rows, company, title, place):
    repo = FakeJobsRepo(rows)
    posting = RawPosting(source="adzuna", board="Adzuna", title=title, company=company,
                         location_text=place, url="https://www.adzuna.nl/details/7",
                         posting_id="7", description="Kubernetes", description_is_snippet=True)
    deps = SweepDeps(config=fakes.config, companies=lambda: [], repo=repo,
                     gmail=lambda: SourceResult("gmail"),
                     adzuna=lambda: SourceResult("adzuna", postings=[posting]),
                     ats=lambda companies, keep, state=None: SourceResult("ats"))
    summary = run_sweep(S, deps, TODAY, sources=("gmail", "adzuna", "ats"))
    assert not summary.blocked
    return repo, summary


def test_near_spellings_of_one_company():
    assert near_company("Groupe SII", "Sii")
    assert near_company("Rado Bank", "Rabobank")
    assert near_company("Capgemini", "Capgemmini")
    assert not near_company("Acme", "Acne")  # a short name never
    assert not near_company("Deloitte", "Delta Solutions")


def test_rado_bank_joins_the_rabobank_row():
    repo, summary = sweep([existing("Rado Bank", "DevOps Engineer", "Utrecht")],
                          "Rabobank", "DevOps Engineer", "Utrecht, Netherlands")
    assert summary.new == 0 and summary.updated == 1
    assert "adzuna:7" in repo.rows["old"]["Posting IDs"]


def test_the_same_title_words_in_another_order_join():
    repo, summary = sweep([existing("PGGM", "Platform & DevOps Engineer", "Zeist")],
                          "PGGM", "DevOps / Platform Engineer", "Zeist, Netherlands")
    assert summary.new == 0 and "adzuna:7" in repo.rows["old"]["Posting IDs"]


def test_other_title_words_another_place_or_two_rows_stay_apart():
    _repo, summary = sweep([existing("PGGM", "Cloud Engineer - AWS", "Zeist")],
                           "PGGM", "Cloud Engineer - Azure", "Zeist, Netherlands")
    assert summary.new == 1
    _repo, summary = sweep([existing("Rado Bank", "DevOps Engineer", "Utrecht")],
                           "Rabobank", "DevOps Engineer", "Amsterdam, Netherlands")
    assert summary.new == 1
    _repo, summary = sweep([existing("Rado Bank", "DevOps Engineer", "Utrecht", pid="a"),
                            existing("Rabo Bank", "DevOps Engineer", "Utrecht", pid="b")],
                           "Rabobank", "DevOps Engineer", "Utrecht, Netherlands")
    assert summary.new == 1  # two rows fit: none is guessed
