"""FETCH-15 (16 Dec, /fetch 15:42 IST): Adzuna gave two jobs saved on 15 Dec under shorter
titles, ITDS "Mid-Level Kubernetes & Cloud" (saved as "Mid-Level Kubernetes & Cloud DevOps
Engineer") and Experis "DevOps Engineer Python" (saved as "DevOps Engineer (Python, AI/GenAI,
Kubernetes)"). The Dedupe keys differed, so both were saved again."""

import pytest
from test_telegram_bot import settings

from jobengine.bot_state import FakeBotState
from jobengine.sweep.fakes import FAKE_TODAY
from jobengine.sweep.normalize import dedupe_key, key_parts, same_job_titles
from jobengine.sweep.runner import fake_deps, run_sweep


def title(company, role):
    return key_parts(dedupe_key(company, role, "Warszawa", "Poland"))[1]


@pytest.mark.parametrize("short,long_,same", [
    ("Mid-Level Kubernetes & Cloud", "Mid-Level Kubernetes & Cloud DevOps Engineer", True),
    ("DevOps Engineer Python", "DevOps Engineer (Python, AI/GenAI, Kubernetes)", True),
    ("DevOps Engineer", "Senior DevOps Engineer", False),  # seniority: another job
    ("Cloud DevOps Engineer", "Senior Cloud DevOps Engineer", False),
    ("DevOps Engineer", "DevOps Engineer Azure", False),  # too short to tell
    ("DevOps Engineer Python", "DevOps Engineer Java", False),  # not all words
    ("Platform Engineer Kubernetes", "Platform Engineer Kubernetes", False),  # same key anyway
])
def test_same_job_titles(short, long_, same):
    a, b = title("ITDS", short), title("ITDS", long_)
    assert same_job_titles(a, b) is same
    assert same_job_titles(b, a) is same


def _seen_again(deps):
    s = settings()
    run_sweep(s, deps, FAKE_TODAY, state=FakeBotState())
    repo = deps.repo
    repo.writes.clear()
    run_sweep(s, deps, FAKE_TODAY, state=FakeBotState())
    seen = {pid for kind, pid, _ in repo.writes if kind == "update"}
    return s, repo, next(p for p in sorted(seen)
                         if len(key_parts(repo.rows[p]["Dedupe key"])[1].split()) >= 3)


@pytest.mark.parametrize("extra,same", [("platform team", True), ("senior", False)])
def test_a_later_fetch_finds_the_row_under_a_longer_title(extra, same):
    deps = fake_deps(settings())
    s, repo, pid = _seen_again(deps)
    company, role, place = key_parts(repo.rows[pid]["Dedupe key"])
    repo.rows[pid]["Dedupe key"] = f"{company}|{role} {extra}|{place}"  # saved longer
    repo.rows[pid]["Posting IDs"] = ""  # found by its title only
    before = len(repo.rows)
    repo.writes.clear()
    run_sweep(s, deps, FAKE_TODAY, state=FakeBotState())
    updated = any(kind == "update" and p == pid for kind, p, _ in repo.writes)
    assert updated is same
    assert (len(repo.rows) == before) is same


# FETCH-15 retest (21 Dec, /fetch 12:10 IST): ITDS in Krakow saved twice in one /fetch, Adzuna
# "Mid-Level SecOps/DevOps Eng" (cut in the middle of a word) and JustJoin IT "Mid-Level
# Cybersecurity DevOps/SecOps Engineer".
ADZUNA_CUT = "Mid-Level SecOps/DevOps Eng"
JUSTJOIN = "Mid-Level Cybersecurity DevOps/SecOps Engineer"


def test_a_word_cut_short_is_the_whole_word():
    assert same_job_titles(title("ITDS", ADZUNA_CUT), title("ITDS", JUSTJOIN))
    # a short word that starts two words is not guessed
    assert not same_job_titles("cloud ops platform de", "cloud ops platform devops developer")
    assert not same_job_titles(title("ITDS", "Mid-Level SecOps/DevOps Eng"),
                               title("ITDS", "Senior Cybersecurity DevOps/SecOps Engineer"))


def test_two_new_jobs_of_one_fetch_are_one_row():
    from dataclasses import replace

    from jobengine.sweep.models import RawPosting, SourceResult

    def posting(n, board, title_, url):
        return RawPosting(source="jooble", board=board, title=title_, company="ITDS",
                          location_text="Kraków, Poland", url=url, posting_id=str(n),
                          posted_date=FAKE_TODAY)

    s = settings()
    deps = fake_deps(s)
    deps = replace(deps, jooble=lambda: SourceResult(name="jooble", postings=[
        posting(1, "Adzuna", ADZUNA_CUT, "https://www.adzuna.pl/details/6011340367"),
        posting(2, "JustJoin IT", JUSTJOIN, "https://justjoin.it/job-offer/itds-krakow")]))
    before = len(deps.repo.rows)
    run_sweep(s, deps, FAKE_TODAY, sources=("jooble",), state=FakeBotState())
    new = [row for pid, row in deps.repo.rows.items() if row.get("Company") == "ITDS"]
    assert len(deps.repo.rows) == before + 1, [r.get("Role") for r in new]
    [row] = new
    assert row["Role"] == JUSTJOIN  # the longer title is kept
