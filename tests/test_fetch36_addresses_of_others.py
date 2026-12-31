"""FETCH-36, the rest (prod, 30 Dec): the AI search named a university for Fitexa and a news site
for Axient. They were opened, refused the bot, and the note blamed the company's job list."""

import pytest
from test_fetch24_job_list import Refusing
from test_job_links import BOARDS, JOB, Search, careers_page, deps, job_page, row

from jobengine.sweep import job_links

OTHERS = ("https://stripe.jhu.edu/", "https://www.spacedaily.com/reports/axient.html",
          "https://news.example.org/dune-data-hires")
SITE = "https://www.dunedata.com/careers"


class Many(Search):
    """The careers page search names pages of others first (`board`, then its sources)."""

    def complete_json_with_search(self, stage, system, user, **kwargs):
        raw, sources = super().complete_json_with_search(stage, system, user, **kwargs)
        return raw, list(self.sources) if system == job_links.SITE_SYSTEM else sources


def look(search, pages=None, answers=None):
    d = deps([row()], llm=search)
    d.page = Refusing(pages or {}, answers or {u: 403 for u in OTHERS})
    return d, job_links.run(d, BOARDS)


@pytest.mark.parametrize("url, theirs", [
    (OTHERS[0], False), (OTHERS[1], False), (OTHERS[2], False), (SITE, True),
    ("https://careers.dunedata.com/", True), ("https://werkenbijdunedata.nl/", True),
    ("https://jobs.lever.co/dunedata", True), ("https://www.linkedin.com/company/dunedata", False),
    ("http://www.dunedata.com/", False)])
def test_the_address_names_the_company_or_a_job_system(url, theirs):
    assert job_links.may_be_theirs(url, "Dune Data B.V.") is theirs


def test_a_page_of_others_is_not_opened_and_not_blamed():
    search = Many(careers=OTHERS[0], sources=OTHERS)
    d, _result = look(search)
    assert not set(OTHERS) & set(d.page.opened)
    body = "\n".join(d.repo.rows["p0"]["body"])
    assert "Company site check" in body
    assert "jhu.edu" not in body and "did not answer the bot" not in body
    assert sum(1 for _stage, user in search.calls if "Job title" not in user) == 1  # one search


def test_the_right_address_behind_them_is_still_reached():
    pages = {SITE: careers_page((JOB, "DevOps Engineer")), JOB: job_page("DevOps Engineer")}
    d, result = look(Many(careers=OTHERS[0], sources=(*OTHERS, SITE)), pages)
    assert len(result.labels) == 1 and d.repo.rows["p0"]["URL"] == JOB


def test_the_job_search_opens_no_page_of_others_either():
    pages = {JOB: job_page("DevOps Engineer")}
    d, result = look(Search(OTHERS[0], sources=[OTHERS[1], JOB]), pages)
    assert not set(OTHERS) & set(d.page.opened)
    assert len(result.labels) == 1 and d.repo.rows["p0"]["URL"] == JOB


def test_the_companys_own_site_that_refuses_is_still_said():
    d, _result = look(Many(careers=SITE), answers={SITE: 403})
    assert "www.dunedata.com: HTTP 403" in "\n".join(d.repo.rows["p0"]["body"])
