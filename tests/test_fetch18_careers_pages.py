"""FETCH-18 step 1.6 (23 Dec, DEV): Ubique Systems' /careers lists 158 open positions over
several pages and only the first was read; Picnic's homepage was kept as its careers page
while the exact job was two clicks on (jobs.picnic.app/en/vacancies)."""

from test_job_links import BOARDS, deps, job_page, row

from jobengine.bot_state import FakeBotState
from jobengine.sweep import job_links

SITE = "https://www.dunedata.com"
OTHERS = ["Data Engineer", "Backend Developer", "QA Engineer", "Product Manager"]


def job_list(titles, more=""):
    links = "".join(f'<li><a href="{SITE}/jobs/{t.lower().replace(" ", "-")}">{t}</a></li>'
                    for t in titles)
    return f"<html><body><h1>Open positions at Dune Data</h1><ul>{links}</ul>{more}</body></html>"


def test_page_links():
    html = ('<a href="?page=2">2</a><a href="/careers?page=3">Next</a><a href="/x">About</a>'
            '<a href="https://other.com/?page=2">2</a><a href="/jobs/page/4">4</a>')
    assert job_links.page_links(f"{SITE}/careers", html) == [
        f"{SITE}/careers?page=2", f"{SITE}/careers?page=3", f"{SITE}/jobs/page/4"]


def test_the_next_pages_of_a_job_list_are_read():
    pages = {f"{SITE}/careers": job_list(OTHERS, f'<a href="{SITE}/careers?page=2">2</a>'),
             f"{SITE}/careers?page=2": job_list(["Platform Engineer", "DevOps Engineer",
                                                  "Designer"]),
             f"{SITE}/jobs/devops-engineer": job_page("DevOps Engineer")}
    d = deps([row()], pages=pages, careers={job_links.company_key("Dune Data"): f"{SITE}/careers"})
    result = job_links.run(d, BOARDS)
    assert d.repo.rows["p0"]["URL"] == f"{SITE}/jobs/devops-engineer"
    assert result.not_yet == 0 and result.labels


def test_a_homepage_leads_to_its_job_list_which_is_remembered():
    state = FakeBotState()
    home = ('<html><body><h1>Dune Data</h1><a href="https://jobs.dunedata.com/">Work with us'
            '</a></body></html>')
    pages = {f"{SITE}/": home,
             "https://jobs.dunedata.com/": ('<html><body><a href="https://jobs.dunedata.com/'
                                            'en/vacancies">All vacancies</a></body></html>'),
             "https://jobs.dunedata.com/en/vacancies": job_list(OTHERS + ["DevOps Engineer"]),
             f"{SITE}/jobs/devops-engineer": job_page("DevOps Engineer")}
    d = deps([row()], pages=pages, state=state)
    d.careers = {}
    key = job_links.company_key("Dune Data")
    saved = {"sites": {key: {"url": f"{SITE}/", "date": "2026-10-27"}}}
    state.set(job_links.KEY, saved)
    job_links.run(d, BOARDS)
    assert d.repo.rows["p0"]["URL"] == f"{SITE}/jobs/devops-engineer"
    assert state.get(job_links.KEY)["sites"][key]["url"] == (
        "https://jobs.dunedata.com/en/vacancies")


def test_a_list_with_more_pages_than_read_is_no_ghost():
    more = "".join(f'<a href="{SITE}/careers?page={i}">{i}</a>' for i in range(2, 40))
    pages = {f"{SITE}/careers": job_list(OTHERS, more)}
    pages.update({f"{SITE}/careers?page={i}": job_list(OTHERS, more) for i in range(2, 40)})
    d = deps([row()], pages=pages, careers={job_links.company_key("Dune Data"): f"{SITE}/careers"})
    result = job_links.run(d, BOARDS)
    assert result.not_yet == 0  # not "not on its job list (likely a ghost job)"
    assert "ghost" not in d.repo.rows["p0"]["body"][-1]
