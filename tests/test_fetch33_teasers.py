"""FETCH-33 part B (28 Dec): freehire.me also lists WhatJobs, which shows one job twice, the full
advert and a rewritten teaser of 400 to 500 characters with another title. A teaser is never a
new job: its full advert is saved, or it is left out and named in the report."""

import pytest
from test_fetch27_freehire import hit
from test_fetch29_freehire_source import TEXT, answers, one_term
from test_runner import TODAY, S

from jobengine.bot_state import FakeBotState
from jobengine.sweep.models import TEASER, TEASER_FOUND
from jobengine.sweep.runner import fake_deps, run_sweep
from jobengine.sweep.sources import freehire as source

TEASER_TEXT = ("Join us as a DevOps Engineer and shape the cloud. " * 10)[:424]


def teaser(title="DevOps Engineer | Flexible Hours", company="Dune Games", **extra):
    return hit(title=title, company=company, text=TEASER_TEXT, source="whatjobs-pl",
               source_type="aggregator", **{"slug": "teaser", **extra})


def full(title="DevOps Engineer", company="Dune Games", **extra):
    return hit(title=title, company=company, text=TEXT,
               **{"slug": "full", "source": "bamboohr", **extra})


def test_the_full_advert_in_the_same_answer_is_the_job(freehire_quiet):
    calls = answers(freehire_quiet, [teaser(), full()])
    result = source.fetch(one_term())
    assert [p.posting_id for p in result.postings] == ["full"]
    assert [(t.label, t.full_found) for t in result.teasers] == [
        ("DevOps Engineer | Flexible Hours | Dune Games | Warsaw", True)]
    assert len(calls) == 1  # nothing more is asked


def test_the_full_advert_is_looked_for_with_one_request(freehire_quiet):
    calls = answers(freehire_quiet, [teaser()], [
        full("Senior DevOps Engineer", slug="senior"), full(company="Dune Books", slug="other"),
        full(country="de", slug="abroad"), full("Data Analyst", slug="analyst"),
        full(source="linkedin", slug="blocked"),
        full(closed_at="2026-12-20T00:00:00Z", slug="closed"),
        full("Cloud DevOps Engineer", slug="right"), teaser(slug="teaser2")])
    result = source.fetch(one_term())
    [job] = result.postings
    assert job.posting_id == "right" and job.title == "Cloud DevOps Engineer"
    assert job.description == TEXT.strip()  # its own title with its own text
    assert calls[1]["q"] == "Dune Games DevOps Engineer"
    assert calls[1]["countries"] == "pl" and "posted_within_days" not in calls[1]


def test_a_teaser_alone_is_no_job(freehire_quiet):
    answers(freehire_quiet, [teaser()], [])
    result = source.fetch(one_term())
    assert result.postings == [] and [t.full_found for t in result.teasers] == [False]


def test_no_request_for_a_title_you_do_not_want_and_never_more_than_the_limit(freehire_quiet):
    calls = answers(freehire_quiet, [teaser("Marketing Manager", slug="m"),
                                     *(teaser(company=f"Dune {n}", slug=str(n))
                                       for n in "ABCD")])
    s = one_term()
    s.sweep["freehire"]["max_teaser_requests"] = 2
    result = source.fetch(s)
    assert len(calls) == 3 and len(result.teasers) == 4
    assert [p.title for p in result.postings] == ["Marketing Manager"]  # dropped by its title


def test_429_while_looking_leaves_the_teasers_out(freehire_quiet):
    from jobengine import http

    pages = [[teaser(), teaser("Cloud Engineer | Hybrid", slug="t2"), full("Platform Engineer")]]

    def get(url, params, headers):
        if not pages:
            raise http.HttpError("HTTP 429", 429)
        return {"data": pages.pop(0), "meta": {}}

    freehire_quiet._get = get
    result = source.fetch(one_term())
    assert [p.posting_id for p in result.postings] == ["full"]
    assert [t.full_found for t in result.teasers] == [False, False]
    assert freehire_quiet.requests == 2  # stopped after the 429


@pytest.mark.parametrize("found", [True, False])
def test_the_report_names_every_teaser(freehire_quiet, found):
    answers(freehire_quiet, [teaser(), *([full()] if found else [])])
    deps = fake_deps(S)
    deps.freehire = lambda: source.fetch(one_term())
    summary = run_sweep(S, deps, TODAY, sources=("freehire",), state=FakeBotState())
    assert summary.new == (1 if found else 0)
    assert summary.teasers == (0 if found else 1)
    assert ("Short teasers left out: 1" in summary.short_text()) is not found
    assert ("Short teasers left out (no full advert found, not saved): 1"
            in summary.friendly_text()) is not found
    bucket = TEASER_FOUND if found else TEASER
    assert ("freehire", bucket, "DevOps Engineer | Flexible Hours | Dune Games | Warsaw"
            ) in summary.loss.dropped
    report = summary.loss.report_text(summary.labels, "today", "teaser")
    assert "Dune Games" in report


def test_one_request_for_a_company_with_several_teasers(freehire_quiet):
    calls = answers(freehire_quiet, [
        teaser(), teaser("Cloud Engineer | Hybrid", slug="t2"),
        teaser("Kubernetes Engineer | Great Team", slug="t3")],
        [full(), full("Cloud Engineer", slug="cloud")])
    result = source.fetch(one_term())
    assert len(calls) == 2
    assert [p.posting_id for p in result.postings] == ["full", "cloud"]
    assert [t.full_found for t in result.teasers] == [True, True, False]
    assert "freehire.me: 3 short teasers not saved, the full advert found for 2" in result.notes
