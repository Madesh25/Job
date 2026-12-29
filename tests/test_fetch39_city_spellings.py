"""FETCH-39 (28 Dec, live test on DEV): "DevOps Engineer - Warsaw" in Warszawa was not the same
title as itself, because only the row's own spelling of the city was left out of the wanted
title. And /jd missed the city that a SuccessFactors page states in its own fields."""

import json

import pytest
from test_jd_company_link import ABOUT, desk_with, waiting_row

from jobengine.screen import add_link
from jobengine.settings import load_settings
from jobengine.sweep import crossmatch, freehire_pass, job_links
from jobengine.sweep.normalize import canon, canon_city, place

LOCATIONS = load_settings("dev").sweep["locations"]
CITIES = [(country, city, [canon(city), *map(canon, aliases)])
          for country, spec in LOCATIONS.items() for city, aliases in spec["cities"].items()
          if len({canon(city), *map(canon, aliases)}) > 1]


def test_there_are_cities_with_several_spellings():
    assert {"Warszawa", "Kraków", "Den Haag"} <= {city for _, city, _ in CITIES}


@pytest.mark.parametrize("country, city, spellings", CITIES, ids=[c[1] for c in CITIES])
def test_a_title_with_the_city_in_any_spelling_is_the_same_title(country, city, spellings):
    plain = "DevOps Engineer"
    for spelling in spellings:
        for title in (f"{plain} - {spelling}", f"{plain} {spelling}", f"{plain} ({spelling})"):
            assert job_links.same_title(title, title, city, country), title  # itself
            assert job_links.same_title(title, plain, city, country), title
            assert job_links.same_title(plain, title, city, country), title
            for other in spellings:
                assert job_links.same_title(title, f"{plain} - {other}", city, country)
                if canon_city(other) == canon_city(city):  # the row may be spelled so too
                    assert job_links.same_title(title, title, other, country)


@pytest.mark.parametrize("title", ["DevOps Engineer - Warsaw", "Cloud Engineer Cracow",
                                   "Remote", "Warsaw", "SRE (Poland)"])
@pytest.mark.parametrize("city", ["Warszawa", "Kraków", "Warsaw", None])
def test_the_same_words_are_always_the_same_title(title, city):
    assert job_links.same_title(title, title, city, "Poland")


def test_another_title_or_level_is_still_another_job():
    same = job_links.same_title
    assert not same("Senior DevOps Engineer - Warsaw", "DevOps Engineer - Warsaw", "Warszawa",
                    "Poland")
    assert not same("Cloud Engineer - Warsaw", "DevOps Engineer - Warsaw", "Warszawa", "Poland")
    assert not same("", "", "Warszawa", "Poland")
    # words of a city's name that are no city stay: "Den" alone is not Den Haag
    assert crossmatch.title_key("Garden Engineer The Hague", "Den Haag", "Netherlands") == (
        "garden engineer")


def test_the_jobs_that_failed_are_asked_again():
    assert job_links.LOOKUP_VERSION >= 20 and freehire_pass.RULES >= 3


# ------------------------------------------------------------ part B: the city on the page

LINK = "https://careers.capgemini.example/job/Utrecht-Agentic-Cloud-Engineer/1463397433/"
TITLE = "Agentic Cloud Engineer"


def page(field):
    return (f'<title>{TITLE}</title><meta property="og:site_name" content="Capgemini">{field}'
            f"<h1>{TITLE}</h1><main><p>{ABOUT * 8}</p></main>")


FIELDS = ['<meta itemprop="streetAddress" content="Utrecht, NL">',
          '<span class="jobGeoLocation">Utrecht, NL</span>',
          '<span itemprop="addressLocality">Utrecht</span>']


@pytest.mark.parametrize("field", FIELDS)
def test_the_page_states_its_city(field):
    job = add_link.read_page(LINK, page(field))
    from jobengine.sweep.normalize import Rules

    assert place(job.location, Rules.from_config(load_settings("dev").sweep)) == (
        "Netherlands", "Utrecht")


def test_the_data_of_the_posting_wins_over_a_street():
    data = ('<script type="application/ld+json">{"@type": "JobPosting", "title": "X", '
            '"jobLocation": {"address": {"addressLocality": "Rotterdam"}}}</script>')
    assert "Rotterdam" in add_link.read_page(LINK, page(data + FIELDS[0])).location


def desk(field, *more):
    d = desk_with({LINK: page(field)})
    waiting_row(d).update({"Company": "Sogeti", "Role": TITLE, "City": "Utrecht",
                           "Country": "Netherlands"})
    for n, (role, city, country) in enumerate(more):
        d.repo.rows[f"cap{n}"] = {**waiting_row(d), "page_id": f"cap{n}", "Company": "Capgemini",
                                  "Role": role, "City": city, "Country": country}
    return d


@pytest.mark.parametrize("role", ["Cloud Engineer", "Data Analyst"])  # a close title, another
def test_sogeti_is_offered_although_capgemini_has_another_waiting_job(role):
    d = desk(FIELDS[0], (role, "Kraków", "Poland"))
    [reply] = d.jd(LINK)
    assert [b[0] for b in reply.buttons] == [
        f"Sogeti: {TITLE} (Utrecht, Netherlands)", f"Capgemini: {role} (Kraków, Poland)",
        "New job"]
    assert not any("body" in row for row in (waiting_row(d), d.repo.rows["cap0"]))
    replies = d.tap("jl:li-no-jd")
    assert f"for the job Sogeti, {TITLE}" in replies[0].text


def test_capgeminis_own_job_is_still_filled_by_itself():
    d = desk(FIELDS[0], (TITLE, "Utrecht", "Netherlands"))
    replies = d.jd(LINK)
    assert f"for the job Capgemini, {TITLE}" in replies[0].text
    assert "body" not in waiting_row(d)


def test_the_whiteam_link():
    """The page says "The White Team", the row "TheWhiteam", and the title names Warsaw."""
    title = "Cloud Engineer IaaS - Warsaw - 30% Remote - EU Public Organisations"
    link = "https://careers.twtspain.example/jobs/8937030-cloud-engineer-iaas-warsaw"
    data = {"@type": "JobPosting", "title": title,
            "hiringOrganization": {"name": "The White Team"}, "description": ABOUT * 8,
            "jobLocation": {"address": {"addressLocality": "Warsaw", "addressCountry": "PL"}}}
    html = (f'<script type="application/ld+json">{json.dumps(data)}</script><h1>{title}</h1>'
            f"<main><p>{ABOUT * 8}</p></main>")
    d = desk_with({link: html})
    waiting_row(d).update({"Company": "TheWhiteam", "Role": title, "City": "Warszawa",
                           "Country": "Poland"})
    [reply] = d.jd(link)
    assert reply.buttons[0][1] == "jl:li-no-jd" and reply.buttons[-1] == ("New job", "jl:new")
    assert "body" not in waiting_row(d)
