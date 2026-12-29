"""FETCH-18 step 2 (your decision, 23 Dec): when the company's own site has nothing, the
description is read from a copy on an allowed public job board (NoFluffJobs first), for
reading and screening only; the row's URL stays; a ghost job is never approved by the
autopilot itself."""

from test_fetch_clean_rows import POSTING, nfj_page
from test_job_links import BOARDS, TODAY, deps, row
from test_nofluffjobs import job, page

from jobengine import http
from jobengine.screen import autopilot
from jobengine.settings import load_settings
from jobengine.sweep import copy_boards, job_links
from jobengine.sweep.sources import nofluffjobs as nfj

S = load_settings("local", {})
LONG = {**POSTING, "details": {"description": "<p>" + "We run Kubernetes on AWS daily. " * 40
                               + "</p>"}}
SLUG = "devops-engineer-dune-data-warszawa"
SEARCH = nfj.SEARCH_URL.format(q="DevOps+Engineer", page=1)


def pages(robots="User-agent: *\nAllow: /\n"):
    found = {nfj.SITE + "/robots.txt": robots,
             SEARCH: page([job("DevOps Engineer", "Dune Data", "Warszawa", SLUG),
                           job("Senior DevOps Engineer", "Dune Data", "Warszawa", "senior"),
                           job("DevOps Engineer", "Other Co", "Warszawa", "other")]),
             nfj.JOB_URL.format(slug=SLUG): nfj_page({**LONG, "id": SLUG})}

    def get(url):
        if url not in found:
            raise http.HttpError("GET failed: HTTP 404", status=404)
        return url, found[url]
    return get


def test_only_allowed_boards_never_linkedin_or_justjoin():
    assert copy_boards.allowed(S) == ["NoFluffJobs", "freehire.me"]  # FETCH-27
    other = S.model_copy(update={"sweep": {**S.sweep, "job_links": {
        **S.sweep["job_links"], "copy_boards": ["LinkedIn", "JustJoin IT", "Indeed",
                                                {"board": "NoFluffJobs", "checked": ""}]}}})
    assert copy_boards.allowed(other) == ["NoFluffJobs"]


def test_the_copy_with_the_same_company_title_and_country_is_read():
    found = copy_boards.find(S, pages(), "Dune Data", "DevOps Engineer", "Warszawa", "Poland",
                             600)
    assert found is not None and found.board == "NoFluffJobs"
    assert found.url == nfj.JOB_URL.format(slug=SLUG) and len(found.text) >= 600
    assert copy_boards.blocks(found)[0] == (
        f"Description source: copy on NoFluffJobs, for reading only ({found.url})")


def test_no_copy_outside_poland_for_another_title_or_when_robots_says_no():
    get = pages()
    assert copy_boards.find(S, get, "Dune Data", "DevOps Engineer", "Amsterdam",
                            "Netherlands", 600) is None
    assert copy_boards.find(S, get, "Dune Data", "Cloud Engineer", "Warszawa", "Poland",
                            600) is None
    assert copy_boards.find(S, pages("User-agent: *\nDisallow: /pl/\n"), "Dune Data",
                            "DevOps Engineer", "Warszawa", "Poland", 600) is None


def test_the_lookup_reads_the_copy_and_keeps_the_rows_url():
    d = deps([row(city="Warszawa", country="Poland")], pages=None)
    d.page = pages()
    result = job_links.run(d, BOARDS)
    page_ = d.repo.rows["p0"]
    assert page_["URL"] == row()["URL"]  # the LinkedIn link stays: never the copy's
    assert any(b.startswith("Description source: copy on NoFluffJobs, for reading only")
               for b in page_["body"])
    assert result.copies == ["Dune Data, DevOps Engineer (NoFluffJobs)"]
    assert any("We run Kubernetes on AWS daily." in b for b in page_["body"])
    assert TODAY  # the company site check note is still written first
    assert page_["body"][0].startswith("Company site check (")


def test_a_ghost_job_is_left_to_you_by_the_autopilot(tmp_path):
    from test_autopilot import make_desk

    note = ("Company site check (2026-10-01): not on Vistula Cloud's own job list (checked "
            "2026-09-28, 2026-10-01). It is only on alert: likely a ghost job or one the "
            "company does not publish itself.")
    assert autopilot.ghost_note(["x", note]) == note
    assert autopilot.ghost_note(["Company site check (x): Acme's own site could not be "
                                 "checked (its job list did not answer the bot)."]) == ""
    desk = make_desk(tmp_path)
    desk.repo.rows["pl-clean"]["body"] = [*desk.repo.rows["pl-clean"]["body"], note]
    summary = desk.autopilot(None)[0].text
    assert autopilot.GHOST_LEFT in summary
    assert desk.repo.rows["pl-clean"]["Status"] not in ("Approved", "Resume built")
