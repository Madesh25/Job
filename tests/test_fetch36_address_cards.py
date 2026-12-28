"""FETCH-36 parts B, C and D (28 Dec): the long look-up found 2 of 23 jobs. Acuity's and EDSN's
jobs were open on another address of the company, Brunel's list was read as 0 jobs, and
freehire.me was not asked again after a fix. Made-up companies in the shape of the real ones."""

from datetime import date

import pytest
from test_fetch24_job_list import lookup, note
from test_fetch30_freehire_first import S
from test_job_links import BOARDS, TEXT, deps, job_page, row

from jobengine.bot_state import FakeBotState
from jobengine.sweep import freehire_pass, job_links
from jobengine.sweep.normalize import Rules, bracket_short_name

OLD = "https://www.dunedatainc.ie/"
NEW = "https://careers.dunedatainc.com/"
JOB = NEW + "job/DevOps-Engineer/1440432000/"
LIST = (f'<title>Careers | Dune Data Inc.</title><p>Dune Data jobs</p><a href="{JOB}">DevOps '
        'Engineer</a><a href="/a">Data Engineer</a><a href="/b">QA Engineer</a>')


# ---------------------------------------------------------------- part B: another address


@pytest.mark.parametrize("status", [403, None])
def test_the_careers_address_with_the_same_name_is_tried_once(status):
    pages = {NEW: LIST, JOB: job_page("DevOps Engineer")}
    d, result = lookup(pages, {OLD: status}, careers=OLD)
    assert result.labels == ["Dune Data, DevOps Engineer (careers page)"]
    assert d.repo.rows["p0"]["URL"] == JOB
    assert d.page.opened.count(OLD) == 1  # the one that refused is not asked again


def test_a_page_that_opened_is_not_replaced():
    d, result = lookup({OLD: LIST.replace(JOB, "/x").replace("DevOps", "Sales"), NEW: LIST},
                       careers=OLD)
    assert result.labels == [] and NEW not in d.page.opened


def test_another_firm_with_that_name_is_not_taken():
    pages = {NEW: LIST.replace("Dune Data", "Dune Sand"), JOB: job_page("DevOps Engineer")}
    d, result = lookup(pages, {OLD: 403}, careers=OLD)
    assert result.labels == [] and JOB not in d.page.opened
    assert "HTTP 403" in note(d)  # still says what the company's own page answered


def test_two_jobs_of_a_company_try_the_other_addresses_once():
    rows = [row(), row(role="Cloud Engineer")]
    d, _result = lookup({}, {OLD: 403}, careers=OLD, rows=rows)
    assert d.page.opened.count(NEW) == 1
    assert d.page.opened.count("https://jobs.dunedatainc.com/") == 1


def test_no_other_address_for_a_job_system():
    assert job_links.other_addresses("https://boards.greenhouse.io/dunedata") == []
    assert job_links.other_addresses(OLD) == [NEW, "https://jobs.dunedatainc.com/"]
    assert job_links.other_addresses(NEW) == ["https://jobs.dunedatainc.com/"]


@pytest.mark.parametrize("status, tried", [(403, False), (429, False), (None, True)])
def test_a_site_that_refused_is_left_alone_as_a_whole(status, tried):
    """www.dunedatainc.com said no: careers.dunedatainc.com is the same site."""
    home = "https://www.dunedatainc.com/careers"
    d, _result = lookup({NEW: LIST, JOB: job_page("DevOps Engineer")}, {home: status},
                        careers=home)
    assert (NEW in d.page.opened) is tried


EDSN = "Energie Data Services Nederland (EDSN) B.V."


def test_the_short_name_in_brackets_is_guessed_first():
    assert bracket_short_name(EDSN) == "EDSN" and bracket_short_name("Google (IE)") == ""
    urls = job_links.guessed_sites(EDSN, "Netherlands")
    assert urls[:2] == ["https://vacatures.edsn.nl/", "https://werkenbij.edsn.nl/"]
    assert "https://careers.edsn.com/" in urls and "https://www.edsn.nl/careers" in urls
    assert not any("vacatures" in u for u in job_links.guessed_sites("Acme (AC) B.V.", "Poland"))
    assert job_links.guessed_sites("Dune Data", "Ireland") == [
        "https://careers.dunedata.com/", "https://jobs.dunedata.com/",
        "https://www.dunedata.ie/careers"]  # as before


@pytest.mark.parametrize("owner, found", [("Energie Data Services Nederland", 1),
                                          ("Edinburgh Dance Studio Network", 0)])
def test_the_recruitee_list_under_the_short_name(owner, found):
    link = "https://vacatures.edsn.example/o/devops-engineer"
    offer = {"id": 1, "title": "DevOps Engineer", "status": "published", "careers_url": link,
             "city": "Amsterdam", "country": "Nederland", "company_name": owner,
             "description": f"<p>{TEXT}</p>"}
    d = deps([row(company=EDSN)])
    asked = []

    def get(url, params):
        asked.append(url)
        return {"offers": [offer]} if "//edsn.recruitee.com" in url else {}

    d.get = get
    result = job_links.run(d, BOARDS)
    assert len(result.labels) == found
    assert not any("edsn" in u and "recruitee" not in u for u in asked)  # only that system


# --------------------------------------------------------------------- part C: job cards


def card(title, link, heading=True):
    head = f"<h3>{title}</h3>" if heading else f"<div>{title}</div>"
    return (f'<a href="{link}">{head}<p>Netherlands, Amsterdam</p><p>Hbo</p><p>Vanaf 2 jaar</p>'
            f"<p>{'Je werkt aan uiteenlopende projecten voor onze klanten. ' * 6}</p></a>")


@pytest.mark.parametrize("heading", [True, False])
def test_a_link_that_is_a_whole_card_counts_as_its_title(heading):
    html = "".join(card(t, f"/jobs/{n}", heading) for n, t in enumerate(
        ("Product Owner Engineer", "DevOps Engineer", "Structural Engineer")))
    assert job_links.job_title_count(html) == 3 and job_links.job_list_page(html)
    assert job_links.our_list(html, Rules.from_config(S.sweep))
    assert job_links.title_links("https://x.example/jobs", html, "DevOps Engineer", "Amsterdam",
                                 "Netherlands") == ["https://x.example/jobs/1"]


def test_a_menu_or_a_long_text_is_no_title():
    menu = f'<a href="/x">{"Over ons en onze klanten in heel Nederland en daarbuiten. " * 5}</a>'
    assert job_links.job_title_count(menu * 4) == 0


# --------------------------------------------------- part D: ask again when the rules change


def test_every_waiting_job_is_asked_once_more_after_a_change_of_the_rules(monkeypatch):
    from jobengine.notion_repo import FakeJobsRepo
    from jobengine.sweep import copy_boards

    today = date(2026, 12, 28)
    asked = []
    monkeypatch.setattr(copy_boards, "freehire_copy",
                        lambda s, company, *a, **k: asked.append(company))
    repo = FakeJobsRepo([{"page_id": "p", "Company": "EDSN", "Role": "DevOps Engineer",
                          "City": "Amersfoort", "Country": "Netherlands", "Status": "New",
                          "Screen verdict": "Unscreened", "First seen": today}])
    state = FakeBotState()
    state.set(freehire_pass.KEY, {"asked": {"p": today.isoformat()}})  # asked an hour ago
    freehire_pass.run(S, repo, state, today, 600, ())
    assert asked == ["EDSN"] and state.get(freehire_pass.KEY)["rules"] == freehire_pass.RULES
    freehire_pass.run(S, repo, state, today, 600, ())
    assert asked == ["EDSN"]  # not a second time: 2 days, as before
