"""FETCH-35 (28 Dec): /jd with a company link must find the waiting job by itself. On DEV 0 of 2
real links did: Acuity's page gave the name "Acuityinc", EDSN's the company as the title. The
pages keep the shape of the real ones, with made-up text."""

import json
from datetime import timedelta

import pytest
from test_jd_company_link import ABOUT, FAKE_TODAY, desk_with, waiting_row

from jobengine.screen import add_link, backlog, jd_link
from jobengine.screen.models import JobRow

ACUITY = "https://careers.acuityinc.com/job/Dev-Ops-Engineer/1440432000/"


def acuity_page(title="Dev Ops Engineer", city="Cork", employer=""):
    meta = f'<meta itemprop="hiringOrganization" content="{employer}">' if employer else ""
    return (f'<html><head><title>{title} Job Details | Acuity Inc.</title>'
            f'<meta property="og:title" content="{title}"></head><body>{meta}<h1>{title}</h1>'
            f"<main><p>Based in {city}, Ireland.</p><p>{ABOUT * 8}</p></main></body></html>")


def desk(pages, company="Acuity", role="Dev Ops Engineer", city="Cork"):
    d = desk_with(pages)
    waiting_row(d).update({"Company": company, "Role": role, "City": city})
    return d


# ------------------------------------------------------------------ part A: the company


@pytest.mark.parametrize("employer", ["", "Acuity Inc."])
def test_the_acuity_link_fills_the_waiting_job_without_a_tap(employer):
    """With the employer in the page's attributes, or only the address ("Acuityinc")."""
    d = desk({ACUITY: acuity_page(employer=employer)})
    rows = len(d.repo.rows)
    replies = d.jd(ACUITY)
    assert "for the job Acuity, Dev Ops Engineer." in replies[0].text
    assert waiting_row(d)["URL"] == ACUITY and waiting_row(d)["Screen verdict"] != "Unscreened"
    assert len(d.repo.rows) == rows  # no second row


@pytest.mark.parametrize("page", [
    acuity_page(title="Data Analyst"), acuity_page(city="Dublin"),
    acuity_page().replace("Based in Cork, Ireland.", "")])
def test_another_title_city_or_no_city_only_gives_buttons(page):
    link = "https://careers.acuityexample.com/job/1440432000/"
    d = desk({link: page})
    [reply] = d.jd(link)
    assert reply.buttons[0][1] == "jl:li-no-jd" and reply.buttons[-1] == ("New job", "jl:new")
    assert "body" not in waiting_row(d)


def test_two_such_jobs_give_buttons():
    d = desk({ACUITY: acuity_page()})
    d.repo.rows["second"] = {**waiting_row(d), "page_id": "second"}
    [reply] = d.jd(ACUITY)
    assert len(reply.buttons) == 3 and "body" not in waiting_row(d)


def test_a_recruiters_page_does_not_fit_by_its_address():
    """The page states another employer: the address alone is no proof."""
    page = acuity_page(employer="Northwind Cloud Ltd")
    d = desk({ACUITY: page})
    [reply] = d.jd(ACUITY)  # FETCH-38 B: only offered, for its same title and city
    assert reply.buttons == [("Acuity: Dev Ops Engineer (Cork, Ireland)", "jl:li-no-jd"),
                             ("New job", "jl:new")]
    assert "another company name" in reply.text and "body" not in waiting_row(d)
    job = add_link.PageJob(ACUITY, "Dev Ops Engineer", "Acuity Brands")
    row = JobRow("p", "Acuity", "Dev Ops Engineer", "Ireland", "Cork")
    assert jd_link.match_site(ACUITY, job, [row]).exact == [row]


# -------------------------------------------------------------------- part B: the title

EDSN = "https://vacatures.edsn.example/o/full-stack-devops-engineer-medior"
NAME = "Energie Data Services Nederland"
ROLE = "Full stack DevOps engineer (medior)"
EDSN_PAGE = (f'<html><head><title>{NAME} - {ROLE}</title><meta property="og:site_name" '
             f'content="{NAME}"><link rel="shortcut icon" href="https://careers.recruiteecdn.com/'
             f'image/x.png"></head><body><h1>{ROLE}</h1><a href="/o/other-job">Other</a><main>'
             f"<p>Utrecht. {ABOUT * 8}</p></main></body></html>")
OFFERS = json.dumps({"offers": [
    {"id": 1, "title": "Other job", "careers_url": "https://vacatures.edsn.example/o/other-job",
     "status": "published", "city": "Utrecht", "country": "Nederland", "description": "x"},
    {"id": 2, "title": ROLE, "careers_url": EDSN, "status": "published", "city": "Amersfoort",
     "country": "Nederland", "description": f"<p>{ABOUT * 9}</p>"}]})


@pytest.mark.parametrize("title, company, expected", [
    (f"{NAME} - {ROLE}", NAME, ROLE),
    (f"{ROLE} - {NAME}", NAME, ROLE),
    (f"{NAME} B.V. | {ROLE}", NAME, ROLE),
    ("Acme \u2013 Platform Engineer | Jobs", "Acme", "Platform Engineer"),
    ("DevOps Engineer \u2013 Azure | Acme", "Acme", "DevOps Engineer \u2013 Azure"),  # as before
    ("Platform Engineer - Acme Careers", "Acme", "Platform Engineer"),
    ("Dev Ops Engineer", "", "Dev Ops Engineer"),
    ("Acme", "Acme", ""), ("", "Acme", "")])
def test_the_title_without_the_company(title, company, expected):
    assert add_link.title_without_company(title, company) == expected


def test_a_page_with_only_the_company_in_its_title_gives_its_heading():
    page = f'<title>Acme</title><meta property="og:site_name" content="Acme"><h1>{ROLE}</h1>'
    assert add_link.read_page("https://acme.example/1", page).title == ROLE


@pytest.mark.parametrize("list_answers", [True, False])
def test_the_edsn_link(list_answers):
    """Its own list gives the city; without the list the title is right and the city is the
    first place in the text."""
    d = desk({EDSN: EDSN_PAGE, **({"https://vacatures.edsn.example/api/offers/": OFFERS}
                                  if list_answers else {})},
             company=f"{NAME} (EDSN) B.V.", role=ROLE, city="Amersfoort")
    waiting_row(d)["Country"] = "Netherlands"
    replies = d.jd(EDSN)
    where = "Amersfoort" if list_answers else "Utrecht"
    assert replies[0].text.startswith(f"Read {NAME}, {ROLE} ({where}, Netherlands)")
    assert waiting_row(d)["URL"] == EDSN and waiting_row(d)["Screen verdict"] != "Unscreened"


# ----------------------------------------------------------------- part C: teasers last


def test_jobs_with_only_a_teaser_come_last_in_the_list():
    d = desk({})
    for n, url in (("t1", "https://freehire.me/jobs/a"), ("own", "https://acme.example/1"),
                   ("t2", "https://freehire.me/jobs/b")):
        day = FAKE_TODAY - timedelta(days=0 if n.startswith("t") else 1)
        d.repo.rows[n] = {"page_id": n, "Company": n, "Role": "SRE", "URL": url, "Status": "New",
                          "Board": "Other", "Screen verdict": "Unscreened", "First seen": day,
                          "Swept date": day, "Posted date": day}
    from jobengine.screen import waiting

    waiting.note(d.state, ["t1", "own", "t2"], FAKE_TODAY)
    order = [r.page_id for r in d.jd_rows()]
    assert {*order[-2:]} == {"t1", "t2"} and "own" in order[:-2]
    lines = backlog.top_lines(d.jd_rows(), 20)
    assert [backlog.TEASER_NOTE in line for line in lines][-3:] == [False, True, True]
    assert d.waiting_list().text.count(backlog.TEASER_NOTE) == 2
