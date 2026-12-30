"""FETCH-46 (30 Dec, found by hand among the waiting prod jobs): four open jobs that were on the
company's own site and not found. Made-up company "Dune Data", the real titles."""

import pytest
from test_fetch23a_adzuna_titles import adzuna_row
from test_fetch24_job_list import SITEMAP, sitemap
from test_fetch25_own_domain import RE_HOST, RECRUITEE_PAGE
from test_job_links import BOARDS, CAREERS, board_api, careers_page, deps, job_page, row

from jobengine.sweep import auto_boards, job_links
from jobengine.sweep.models import TargetCompany
from jobengine.sweep.sources import ats

JOB = "https://www.dunedata.com/jobs/devops-engineer"
FSSC = "Azure DevOps Engineer: Cloud Platform & Automation"
ISIS = "Platform Engineer: Ground Segment & DevOps Champion"


def lookup(the_row, pages, get=None):
    d = deps([the_row], pages=pages, get=get, careers={"dune data": CAREERS})
    return d, job_links.run(d, (*BOARDS, "Adzuna"))


# ---------------------------------------------------------------- A: Limina

@pytest.mark.parametrize("shown", [
    "Vacature DevOps Engineer", "Vacature: DevOps Engineer", "Vacancy - DevOps Engineer",
    "DevOps Engineer vacature", "DevOps Engineer - Vacancy", "Job: DevOps Engineer",
    "DevOps Engineer job", "Oferta pracy DevOps Engineer", "Praca DevOps Engineer"])
def test_the_word_for_a_vacancy_is_no_part_of_the_title(shown):
    assert job_links.same_title(shown, "DevOps Engineer")
    assert not job_links.same_title(shown.replace("DevOps", "Senior DevOps"), "DevOps Engineer")


@pytest.mark.parametrize("title", ["Job Scheduling Engineer", "Vacature", "Praca",
                                   "Engineer Job Platform"])
def test_other_titles_keep_their_words(title):
    assert job_links.card_title(title) == title


def test_limina_is_found():
    d, result = lookup(row(), {CAREERS: careers_page((JOB, "DevOps Engineer")),
                               JOB: job_page("Vacature DevOps Engineer")})
    assert len(result.labels) == 1 and d.repo.rows["p0"]["URL"] == JOB


def test_a_page_its_own_list_links_may_have_a_longer_title_but_never_another_level():
    pages = {CAREERS: careers_page((JOB, "DevOps Engineer"))}
    _d, result = lookup(row(), {**pages, JOB: job_page("DevOps Engineer Hosting Team")})
    assert len(result.labels) == 1
    for other in ("Senior DevOps Engineer", "Data Engineer", "Working at Dune Data"):
        _d, result = lookup(row(), {**pages, JOB: job_page(other)})
        assert result.labels == [], other


# ---------------------------------------------------------------- B: Isispace

ANALYTICS = "https://careers-analytics.recruitee.com"


def test_the_statistics_server_is_no_company():
    assert ats.board_from_url(ANALYTICS) is None
    page = f'<script src="{ANALYTICS}/a.js"></script><a href="/o/devops-engineer">x</a>'
    assert ats.board_in_page(f"https://{RE_HOST}/", page) == ats.Board(
        "recruitee", RE_HOST, host=RE_HOST)
    assert ats.board_in_page(f"https://{RE_HOST}/", RECRUITEE_PAGE + page).host == RE_HOST
    # a page that only counts its visitors there and lists no job is no job board
    assert ats.board_in_page("https://www.dunedata.com/",
                             f'<script src="{ANALYTICS}/a.js"></script>') is None


def test_the_saved_wrong_board_is_forgotten():
    d = deps([])
    d.state.set(auto_boards.KEY, {"items": {
        "isispace": {"name": "Isispace", "url": ANALYTICS, "ats": "recruitee",
                     "last": d.today.isoformat()},
        "acme": {"name": "Acme", "url": "https://acme.recruitee.com", "ats": "recruitee",
                 "last": d.today.isoformat()}}})
    assert [c.name for c in auto_boards.companies(d.state, [])] == ["Acme"]
    assert auto_boards.board_for(d.state, "Isispace") is None
    company = TargetCompany("Isispace", "https://www.isispace.nl/careers", "Unknown", True, None)
    detector = ats.Detector(d.s, None, None, None, d.today)
    detector.cache = {"Isispace": {"ats": "recruitee", "token": "careers-analytics", "eu": False,
                                   "host": "", "site": "", "url": company.careers_url,
                                   "checked": d.today.isoformat()}}
    detector.left = 1
    assert detector._cached(company) == (False, None)  # its careers page is read again


@pytest.mark.parametrize("city", ["Delft", None])
def test_isispace_is_found_by_the_words_behind_the_title(city):
    jobs = [("Platform Software Engineer - Ground Segment", "Delft, Netherlands", JOB),
            ("Platform Engineer - Launch Services", "Delft, Netherlands", "https://x.example/2"),
            ("Software Engineer - Ground Segment", "Delft, Netherlands", "https://x.example/3")]
    d, result = lookup(adzuna_row(ISIS, city=city),
                       {JOB: job_page("Platform Software Engineer - Ground Segment")},
                       get=board_api(jobs))
    assert len(result.labels) == 1 and d.repo.rows["p0"]["URL"] == JOB


# ---------------------------------------------------------------- C: FSSC and Fortes

def test_fssc_a_row_without_a_city_is_found_by_its_country():
    pages = {CAREERS: careers_page((JOB, "DevOps Engineer"), ("/v/2", "Graphic Designer")),
             JOB: job_page("DevOps Engineer", text="You work in Gorinchem, the Netherlands. "
                           + "You build pipelines and keep them running. " * 30)}
    d, result = lookup(adzuna_row(FSSC, city=None), pages)
    assert len(result.labels) == 1 and d.repo.rows["p0"]["URL"] == JOB


@pytest.mark.parametrize("title, place", [
    ("DevOps Engineer", "Berlin, Germany"),  # another country
    ("DevOps Engineer", "NL EN"),  # a language choice is no place
    ("Software DevOps Engineer", "the Netherlands"),  # more than a platform word differs
    ("DevOps Engineer AWS", "the Netherlands"),  # another platform
    ("Senior DevOps Engineer", "the Netherlands")])
def test_without_a_city_a_job_that_is_not_sure_is_not_taken(title, place):
    text = f"{place}. " + "You build pipelines and keep them running. " * 30
    _d, result = lookup(adzuna_row(FSSC, city=None),
                        {CAREERS: careers_page((JOB, title)), JOB: job_page(title, text=text)})
    assert result.labels == []


FORTES = "https://www.dunedata.com/over/carrieres/operations-devops-engineer/"


def fortes(place="Enschede", *more):
    text = f"Locatie: {place}. " + "Je bouwt mee aan het platform. " * 40
    return {CAREERS: "<html><body>Over ons</body></html>", SITEMAP: sitemap(FORTES, *more),
            FORTES: job_page("Operations / DevOps Engineer", text=text)}


def test_fortes_a_longer_title_in_the_sitemap_with_the_rows_city():
    d, result = lookup(row(city="Enschede"), fortes())
    assert result.labels == ["Dune Data, DevOps Engineer (sitemap)"]
    assert d.repo.rows["p0"]["URL"] == FORTES


def test_not_in_another_city_not_without_a_city_and_not_when_two_fit():
    assert lookup(row(city="Enschede"), fortes("Katwijk"))[1].labels == []
    assert lookup(row(city=None), fortes())[1].labels == []
    two = fortes("Enschede", "https://www.dunedata.com/over/carrieres/cloud-devops-engineer/")
    assert lookup(row(city="Enschede"), two)[1].labels == []
