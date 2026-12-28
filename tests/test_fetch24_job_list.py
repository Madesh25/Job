"""FETCH-24 (24 Dec): the careers page is found, but the job is on a later page, behind a
search form or in a list built by JavaScript. The site's job sitemap and the title as an
address are tried first (both cheap); the browser waits for job titles; and the note says
which page was read and what it showed. Made-up company "Dune Data"."""

import pytest
from test_job_links import BOARDS, CAREERS, Pages, deps, job_page, list_page, row

from jobengine import http
from jobengine.settings import load_settings
from jobengine.sweep import fulltext, job_links

SITEMAP = "https://www.dunedata.com/sitemap.xml"
OTHERS = list_page("Data Engineer", "Cloud Engineer", "QA Engineer")
EMPTY = "<html><head><title>Careers | Dune Data</title></head><body>Work with us</body></html>"


def sitemap(*urls):
    return "<urlset>" + "".join(f"<url><loc>{u}</loc></url>" for u in urls) + "</urlset>"


class Refusing(Pages):
    """Pages where some addresses answer another status than 404 (None: no answer)."""

    def __init__(self, pages, answers):
        super().__init__(pages)
        self.answers = answers

    def __call__(self, url):
        if url in self.answers:
            self.opened.append(url)
            raise http.HttpError("GET failed", status=self.answers[url])
        return super().__call__(url)


def lookup(pages, answers=None, careers=CAREERS, rows=None, render=None):
    d = deps(rows or [row()], careers={"dune data": careers} if careers else {})
    d.page = Refusing(pages, answers or {})
    d.render = render
    return d, job_links.run(d, BOARDS)


def note(d):
    return next(b for b in reversed(d.repo.rows["p0"]["body"]) if b.startswith("Company site"))


def test_the_job_is_found_in_the_sitemap_before_more_pages_and_the_browser():
    job = "https://www.dunedata.com/jobs/2026/8102-devops-engineer"
    pages = {CAREERS: OTHERS, job: job_page("DevOps Engineer"),
             SITEMAP: sitemap("https://www.dunedata.com/about",
                              "https://www.dunedata.com/jobs/senior-devops-engineer", job)}
    browser = Pages({})
    d, result = lookup(pages, render=browser)
    assert result.labels == ["Dune Data, DevOps Engineer (sitemap)"]
    assert d.repo.rows["p0"]["URL"] == job
    assert d.page.opened == [CAREERS, SITEMAP, job] and browser.opened == []


def test_a_job_sitemap_in_the_sitemap_is_followed_and_read_once_for_a_company():
    child = "https://www.dunedata.com/job-sitemap.xml"
    job = "https://www.dunedata.com/vacatures/devops-engineer/744000123"
    pages = {CAREERS: OTHERS, job: job_page("DevOps Engineer"),
             SITEMAP: sitemap("https://www.dunedata.com/news-sitemap.xml", child,
                              "https://other.example/job-sitemap.xml"),
             child: sitemap(job)}
    d, result = lookup(pages, rows=[row(), row(role="Platform Engineer")])
    assert result.labels == ["Dune Data, DevOps Engineer (sitemap)"]
    assert d.page.opened.count(SITEMAP) == d.page.opened.count(child) == 1
    assert not [u for u in d.page.opened if "news-sitemap" in u or "other.example" in u]


def test_a_small_site_without_a_job_sitemap_is_read_whole():
    """atps.nl: its vacancies are in article-sitemap.xml, as /artikel/vacature-<title>-2."""
    child = "https://www.dunedata.com/article-sitemap.xml"
    job = "https://www.dunedata.com/artikel/vacature-devops-engineer-2"
    pages = {CAREERS: OTHERS, child: sitemap(job), job: job_page("DevOps Engineer"),
             SITEMAP: sitemap("https://www.dunedata.com/page-sitemap.xml", child)}
    assert lookup(pages)[1].labels == ["Dune Data, DevOps Engineer (sitemap)"]


def test_a_sitemap_page_of_another_title_or_country_is_not_taken():
    job = "https://www.dunedata.com/jobs/devops-engineer"
    pages = {CAREERS: OTHERS, SITEMAP: sitemap(job), job: job_page("Head of DevOps")}
    assert lookup(pages)[1].labels == []
    india = "https://www.dunedata.com/jobs/india/devops-engineer"
    pages = {CAREERS: OTHERS, SITEMAP: sitemap(india), india: job_page("DevOps Engineer")}
    assert lookup(pages)[1].labels == []


def test_the_title_as_the_end_of_the_careers_address():
    job = f"{CAREERS}/platform-engineer-managed-services"
    pages = {CAREERS: EMPTY, job: job_page("Platform Engineer Managed Services")}
    d, result = lookup(pages, rows=[row(role="Platform Engineer Managed Services")])
    assert result.labels == [
        "Dune Data, Platform Engineer Managed Services (careers page address)"]
    assert d.repo.rows["p0"]["URL"] == job


def test_a_site_that_refused_the_bot_is_asked_nothing_more():
    for status in (401, 403, 429):
        d, result = lookup({}, {CAREERS: status})
        assert result.labels == [] and d.page.opened == [CAREERS]


@pytest.mark.parametrize("status", [None, 403, 429, 500])
def test_a_guess_that_fails_says_nothing_about_the_job_list(status):
    """Since FETCH-22 B a company without a careers.<name>.com was noted as "its job list did
    not answer the bot" and looked up twice more. A failed sitemap is no job list either."""
    guesses = job_links.guessed_sites("Dune Data", "Netherlands")
    d, result = lookup({}, dict.fromkeys(guesses, status), careers=None)
    assert "no careers page found for it" in note(d) and result.again == 0
    d, result = lookup({CAREERS: OTHERS}, {SITEMAP: status})
    assert "not on Dune Data's own job list" in note(d) and result.again == 0


def test_the_note_names_the_pages_read_and_what_they_showed():
    d, _result = lookup({CAREERS: EMPTY})
    assert note(d).endswith(f"Pages read: {CAREERS}: opened, 0 job titles.")
    d, _result = lookup({CAREERS: OTHERS})
    assert f"Pages read: {CAREERS}: opened, 3 job titles" in note(d)
    d, _result = lookup({}, {CAREERS: 403})
    assert f"Pages read: {CAREERS}: HTTP 403." in note(d)
    d, _result = lookup({CAREERS: EMPTY}, render=Pages({CAREERS: OTHERS}))
    assert f"{CAREERS} (browser): opened, 3 job titles" in note(d)


def test_the_ghost_mark_of_the_autopilot_still_reads_the_note():
    from jobengine.screen.autopilot import ghost_note

    d, _result = lookup({CAREERS: OTHERS})
    assert ghost_note(d.repo.rows["p0"]["body"])
    d, _result = lookup({}, {CAREERS: 403})
    assert not ghost_note(d.repo.rows["p0"]["body"])


def test_titles_in_an_address():
    title = job_links.address_title
    assert title("https://x.example/vacatures/platform-engineer-managed-services") == (
        "platform engineer managed services")
    assert title("https://x.example/jobs/2026/8102-platform-engineer/") == "platform engineer"
    assert title("https://x.example/job/Site%20Reliability%20Engineer/744000.html") == (
        "Site Reliability Engineer")
    assert title("https://x.example/") == ""


def test_the_page_reader_takes_a_sitemap(monkeypatch):
    asked = {}
    monkeypatch.setattr(fulltext.http, "get_page",
                        lambda url, **kw: asked.update({url: kw["accept_feed"]}) or (url, ""))
    read = fulltext.page_getter(load_settings("local", {}))
    read(SITEMAP)
    read(CAREERS)
    assert asked == {SITEMAP: True, CAREERS: False}
