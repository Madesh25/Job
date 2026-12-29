"""FETCH-27 (your approval, 24 Dec): the description from freehire.me's public API when the
company's own site gave nothing. Same company, same title, fitting country and city; never
a copy from LinkedIn or another blocked board; below 60 requests a minute and a stop on
HTTP 429; a generic User-Agent; its own switch. Hit fields as the API returns them (made-up
texts)."""

import httpx
import pytest
from test_fetch18_copy_boards import pages
from test_job_links import BOARDS, deps, row

from jobengine import http
from jobengine.settings import load_settings
from jobengine.sweep import copy_boards, freehire, job_links

S = load_settings("local", {})
TEXT = "You build and run our cloud platform on Azure and AWS with Terraform. " * 20


def hit(title="Cloud Engineer - Advanced", company="Fincons Group", city="Warsaw",
        country="pl", source="jazzhr", source_type="ats", posted="2026-12-18T00:00:00Z",
        text=TEXT, slug=None, **extra):
    return {"public_slug": slug or f"{title}-{company}".lower().replace(" ", "-"),
            "title": title, "company": company, "location": city,
            "countries": [country] if country else [], "cities": [city] if city else [],
            "source": source, "source_type": source_type, "posted_at": posted,
            "description": text, "apply_url": "https://freehire.me/api/v1/go/x?src=api",
            **extra}


def answer(client, *hits):
    calls = []

    def get(url, params, headers):
        calls.append((url, dict(params), dict(headers)))
        return {"data": list(hits), "meta": {"total": len(hits), "limit": 20, "offset": 0}}

    client._get = get
    return calls


def find(company, role, city, country, seen="2026-12-20"):
    return copy_boards.find(S, pages(), company, role, city, country, 600, ("pracuj.pl",),
                            seen)


def test_fincons_cloud_engineer_advanced_is_found(freehire_quiet):
    calls = answer(freehire_quiet,
                   hit(title="DevOps Engineer Cloud & Datenbanken 80 - 100%", city="Bern",
                       country="ch"),
                   hit())
    found = find("Fincons Group", "Cloud Engineer - Advanced", "Warszawa", "Poland")
    assert found is not None and found.board == "freehire.me (JazzHR)"
    assert found.url == "https://freehire.me/jobs/cloud-engineer---advanced-fincons-group"
    assert found.text == TEXT.strip()
    assert copy_boards.blocks(found)[0] == (
        "Description source: copy on freehire.me (JazzHR), for reading only "
        "(https://freehire.me/jobs/cloud-engineer---advanced-fincons-group)")
    [(url, params, headers)] = calls
    assert url == "https://freehire.me/api/v1/agent/jobs/search"  # full text, not /jobs/search
    assert params == {"q": "Fincons Group Cloud Engineer - Advanced", "limit": 40,
                      "description_format": "text", "countries": "pl", "regions": "none"}
    assert headers["User-Agent"] == "job-search-tool/1.0"  # a generic name only


def test_swisscom_devops_engineer_does_not_take_aws_migration(freehire_quiet):
    answer(freehire_quiet, hit(title="DevOps Engineer (AWS Migration)", company="Swisscom",
                               city="Rotterdam", country="nl"))
    assert find("Swisscom", "DevOps Engineer", "Rotterdam", "Netherlands") is None


@pytest.mark.parametrize("source", ["linkedin", "justjoinit", "pracuj-pl", "theprotocol",
                                    "solidjobs", "rocketjobs", "glassdoor-uk",
                                    "welcometothejungle", "irishjobs", "jobsie",
                                    "monsterboard", "telegram"])
def test_a_copy_from_a_blocked_board_is_refused(freehire_quiet, source):
    answer(freehire_quiet, hit(source=source, source_type="aggregator"))
    assert find("Fincons Group", "Cloud Engineer - Advanced", "Warsaw", "Poland") is None


def test_a_link_on_a_blocked_host_is_refused(freehire_quiet):
    answer(freehire_quiet, hit(source="someboard", source_type="aggregator",
                               url="https://www.pracuj.pl/praca/x,oferta,1"))
    assert find("Fincons Group", "Cloud Engineer - Advanced", "Warsaw", "Poland") is None


def test_closed_old_another_city_country_or_company_is_not_taken(freehire_quiet):
    args = ("Fincons Group", "Cloud Engineer - Advanced", "Warsaw", "Poland")
    for bad in (hit(closed_at="2026-12-19T00:00:00Z"), hit(posted="2026-09-01T00:00:00Z"),
                hit(city="Krakow"), hit(country="ch", city="Bern"),
                hit(company="Fincons US"), hit(text="Short text.")):
        answer(freehire_quiet, bad)
        assert find(*args) is None, bad
    answer(freehire_quiet, hit(city=None))  # no city on the hit: no contradiction
    assert find(*args) is not None
    assert find("Fincons Group", "Cloud Engineer - Advanced", None, None) is None  # not sure


def test_two_different_jobs_that_fit_leave_it_for_jd(freehire_quiet):
    answer(freehire_quiet, hit(slug="a"), hit(slug="b", text="Another team, another job. " * 40))
    assert find("Fincons Group", "Cloud Engineer - Advanced", None, "Poland") is None


def test_the_company_job_system_comes_before_a_board(freehire_quiet):
    answer(freehire_quiet,
           hit(slug="board", source="whatjobs", source_type="aggregator",
               text="A shorter retelling of the job. " * 30),
           hit(slug="ats", source="workday"))
    found = find("Fincons Group", "Cloud Engineer - Advanced", "Warsaw", "Poland")
    assert found.board == "freehire.me (Workday)" and found.url.endswith("/ats")


def test_switched_off_it_is_never_asked(freehire_quiet):
    calls = answer(freehire_quiet, hit())
    off = S.model_copy(update={"sweep": {**S.sweep, "freehire": {
        **S.sweep["freehire"], "enabled": False}}})
    assert copy_boards.allowed(off) == ["NoFluffJobs"]
    assert copy_boards.find(off, pages(), "Fincons Group", "Cloud Engineer - Advanced",
                            "Warsaw", "Poland", 600) is None
    with pytest.raises(freehire.Stopped):
        freehire_quiet.search(off, "Fincons", "Poland")
    assert calls == []


def test_below_sixty_a_minute():
    now = [100.0]
    waits = []
    client = freehire.Client(get=lambda *a: {"data": []}, clock=lambda: now[0],
                             sleep=lambda s: (waits.append(s), now.__setitem__(0, now[0] + s)))
    client.search(S, "a", "Poland")
    client.search(S, "b", "Poland")
    assert waits == [pytest.approx(60 / 50)]


def test_http_429_stops_for_this_run_without_retrying():
    asked = []

    def server(request):
        asked.append((str(request.url), request.headers.get("user-agent")))
        return httpx.Response(429, headers={"Retry-After": "1"}, json={"error": "slow down"})

    http.set_transport(httpx.MockTransport(server))
    try:
        client = freehire.Client(sleep=lambda s: None)
        with pytest.raises(freehire.Stopped):
            client.search(S, "Fincons Group Cloud Engineer", "Poland")
        assert len(asked) == 1  # no retry
        with pytest.raises(freehire.Stopped):
            client.search(S, "Swisscom DevOps Engineer", "Netherlands")
        assert len(asked) == 1  # no more requests this run
        client.new_run()  # the next /fetch asks again
        with pytest.raises(freehire.Stopped):
            client.search(S, "Swisscom DevOps Engineer", "Netherlands")
        assert len(asked) == 2
        url, agent = asked[0]
        assert url.startswith("https://freehire.me/api/v1/agent/jobs/search?")
        assert "description_format=text" in url and agent == "job-search-tool/1.0"
    finally:
        http.set_transport(None)


def test_a_failure_never_stops_the_lookup(freehire_quiet):
    def broken(url, params, headers):
        raise http.HttpError("GET https://freehire.me/api/v1/agent/jobs/search failed: HTTP 503",
                             503)

    freehire_quiet._get = broken
    assert find("Fincons Group", "Cloud Engineer - Advanced", "Warsaw", "Poland") is None


def test_the_lookup_saves_the_copy_and_keeps_the_rows_url(freehire_quiet):
    answer(freehire_quiet, hit(title="DevOps Engineer", company="Dune Data", city="Warsaw",
                               source="workday"))
    d = deps([row(city="Warszawa", country="Poland")], pages=None)
    d.page = lambda url: (_ for _ in ()).throw(http.HttpError("GET failed: HTTP 404", 404))
    result = job_links.run(d, BOARDS)
    page_ = d.repo.rows["p0"]
    assert page_["URL"] == row()["URL"]  # applying stays on the company's own site
    assert any(b.startswith("Description source: copy on freehire.me (Workday), for reading "
                            "only (https://freehire.me/jobs/") for b in page_["body"])
    assert result.copies == ["Dune Data, DevOps Engineer (freehire.me (Workday))"]


def test_freehire_pages_are_never_opened_only_its_api():
    from jobengine import safety
    from jobengine.contacts.linkedin_notes import note_link
    from jobengine.sweep.dedupe import link_rank
    from jobengine.track.expired_check import openable

    page = "https://freehire.me/jobs/cloud-engineer-advanced-fincons-group-haij4sk6"
    with pytest.raises(safety.SafetyError, match="only its API is used"):
        safety.assert_page_fetch_allowed(page, S)
    safety.assert_fetch_allowed(freehire.API, S)  # the API is on safety.allowed_hosts
    assert link_rank(page) == 1  # never replaces a company or board link
    assert not openable(page) and note_link(page) == ""
