"""FETCH-33 part C (28 Dec, Txo PL): "Azure DevOps & Automation Engineer | Flexible Hours" was
merged with "Azure DevOps Engineer" (3,299 characters), but its page held only the teaser of
452. When postings are merged in one /fetch, the longest description wins."""

import pytest
from test_runner import TODAY, S

from jobengine.bot_state import FakeBotState
from jobengine.screen.runner import description
from jobengine.sweep.models import RawPosting, SourceResult
from jobengine.sweep.normalize import dedupe_key
from jobengine.sweep.runner import fake_deps, run_sweep

TEASER = ("Join us and shape the cloud with Azure. " * 12)[:452]
FULL = "You run Azure DevOps pipelines and Terraform. 4 years of experience with Azure. " * 40


def posting(text, slug, title="Azure DevOps Engineer", source="freehire", snippet=False,
            origin="found on freehire.me (WhatJobs)"):
    return RawPosting(source=source, board="Other", title=title, company="Dune Data",
                      location_text="Warsaw, Poland", url=f"https://x.example/{slug}",
                      posting_id=slug, description=text, description_is_snippet=snippet,
                      description_origin=origin)


def sweep(postings, rows=None):
    from jobengine.notion_repo import FakeJobsRepo

    repo = FakeJobsRepo(rows or [])
    deps = fake_deps(S, repo=repo)
    deps.freehire = lambda: SourceResult(name="freehire", postings=postings)
    run_sweep(S, deps, TODAY, sources=("freehire",), state=FakeBotState())
    [row] = repo.rows.values()
    return row


@pytest.mark.parametrize("first, second", [(TEASER, FULL), (FULL, TEASER)])
def test_a_new_job_gets_the_longest_text_of_its_postings(first, second):
    row = sweep([posting(first, "a", "Azure DevOps Engineer"),
                 posting(second, "b", "Azure DevOps Engineer")])
    text, kind = description(row["body"], 600)
    assert kind == "full" and len(text) > 2900 and "shape the cloud" not in text
    assert "freehire:a" in row["Posting IDs"] and "freehire:b" in row["Posting IDs"]
    assert "4" in str(row["Years required"])  # read from the text that is on the page


def test_a_full_text_beats_a_longer_snippet_and_names_its_own_source():
    row = sweep([posting(FULL * 2, "a", snippet=True, origin=""),
                 posting(FULL, "b", origin="found on freehire.me (Lever)")])
    assert row["body"][0] == "Description source: freehire (found on freehire.me (Lever))"
    assert description(row["body"], 600)[1] == "full"


@pytest.mark.parametrize("order", [(TEASER, FULL), (FULL, TEASER)])
def test_a_saved_alert_row_gets_the_full_text_too(order):
    key = dedupe_key("Dune Data", "Azure DevOps Engineer", "Warszawa", "Poland")
    row = sweep([posting(text, str(n)) for n, text in enumerate(order)], [
        {"page_id": "p", "Company": "Dune Data", "Role": "Azure DevOps Engineer",
         "City": "Warszawa", "Country": "Poland", "Board": "LinkedIn", "Status": "New",
         "Screen verdict": "Unscreened", "Dedupe key": key, "Posting IDs": "gmail:li-1",
         "Times seen": 1}])
    assert description(row["body"], 600)[1] == "full"
