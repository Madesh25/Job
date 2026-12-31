"""FETCH-48 (31 Dec): Adzuna rewrites a title, but its own text names the real one. Flowable's
"Cloud Reliability Engineer, Azure & Kubernetes" is a "Site Reliability Engineer" on its site."""

import pytest
from test_fetch23a_adzuna_titles import adzuna_row
from test_fetch24_job_list import Refusing
from test_job_links import BOARDS, CAREERS, board_api, careers_page, deps, job_page, row

from jobengine.settings import load_settings
from jobengine.sweep import job_links
from jobengine.sweep.normalize import Rules

RULES = Rules.from_config(load_settings("local", {}).sweep)
FLOWABLE = "Cloud Reliability Engineer, Azure & Kubernetes"
TEXT = ("Flowable is seeking a Site Reliability Engineer to operate and scale Flowable Cloud. You "
        "will work with Kubernetes.")
HEAD = "Description source: adzuna (snippet only)"
JOB = "https://www.dunedata.com/jobs/site-reliability-engineer"


@pytest.mark.parametrize("text, title", [
    (TEXT, "Site Reliability Engineer"),
    ("HAL24K is seeking a DevOps Engineer. You build pipelines.", "DevOps Engineer"),
    ("We are looking for an experienced DevOps Engineer who ...", "DevOps Engineer"),
    ("Dune is currently hiring a Senior Cloud Engineer in Utrecht", "Senior Cloud Engineer"),
    ("We\u2019re looking for our next CI/CD DevOps Engineer, with Azure", "CI/CD DevOps Engineer"),
    ("Dune zoekt een DevOps Engineer die ...", "DevOps Engineer"),
    ("Voor Utrecht zoeken wij een Platform Engineer met ervaring", "Platform Engineer"),
    ("We are looking for a Platform / DevOps Engineer to join", "Platform DevOps Engineer")])
def test_the_title_the_text_names(text, title):
    assert job_links.title_in_text(text, RULES) == title


@pytest.mark.parametrize("text", [
    "", None, "You will build pipelines on Azure for our customers.",
    "Dune is looking for a motivated colleague who likes Kubernetes.",
    "Dune is seeking a Marketing Manager for its cloud platform.",  # not in scope
    "Dune is looking for a Data Engineer.", "Dune is hiring in Amsterdam and Utrecht.",
    "Are you looking for a challenge? Join Dune Data",
    "word " * 200 + "Dune is seeking a DevOps Engineer."])  # not in the first sentences
def test_a_text_that_names_no_title_of_yours(text):
    assert job_links.title_in_text(text, RULES) == ""


def look(the_row, pages=None, answers=None, get=None, text=TEXT):
    d = deps([{**the_row, "body": [HEAD, text]}], get=get, careers={"dune data": CAREERS})
    d.page = Refusing(pages or {}, answers or {})
    return d, job_links.run(d, (*BOARDS, "Adzuna"))


PAGES = {CAREERS: careers_page((JOB, "Site Reliability Engineer"), ("/v/2", "Java Developer")),
         JOB: job_page("Site Reliability Engineer")}


def test_flowable_is_found_and_keeps_its_title():
    d, result = look(adzuna_row(FLOWABLE), PAGES)
    assert len(result.labels) == 1
    assert d.repo.rows["p0"]["URL"] == JOB and d.repo.rows["p0"]["Role"] == FLOWABLE


def test_also_on_the_companys_job_board_and_with_its_city():
    jobs = [("Site Reliability Engineer", "Amsterdam, Netherlands", JOB)]
    d, result = look(adzuna_row(FLOWABLE), {JOB: PAGES[JOB]}, get=board_api(jobs))
    assert len(result.labels) == 1 and d.repo.rows["p0"]["URL"] == JOB
    jobs = [("Site Reliability Engineer", "Berlin, Germany", JOB)]
    assert look(adzuna_row(FLOWABLE), {JOB: PAGES[JOB]}, get=board_api(jobs))[1].labels == []


def test_other_boards_and_other_titles_on_the_site_stay_as_they_were():
    assert look(row(role=FLOWABLE), PAGES)[1].labels == []  # a LinkedIn row has its real title
    senior = {CAREERS: careers_page((JOB, "Senior Site Reliability Engineer")),
              JOB: job_page("Senior Site Reliability Engineer")}
    assert look(adzuna_row(FLOWABLE), senior)[1].labels == []


def test_a_site_that_refused_is_not_asked_again_with_the_second_title():
    form = '<form action="/search"><input type="text" name="q"></form>'
    pages = {CAREERS: careers_page(("/v/2", "Java Developer"), form=form)}
    asked = "https://www.dunedata.com/search?q=Cloud+Reliability+Engineer%2C+Azure+%26+Kubernetes"
    d, _result = look(adzuna_row(FLOWABLE), pages, {asked: 403})
    assert asked in d.page.opened and d.page.opened.count(CAREERS) == 1
    assert not any("Site+Reliability" in u for u in d.page.opened)
