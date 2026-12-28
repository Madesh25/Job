"""FETCH-25 step 2 (24 Dec: Nexio, Pekao CoNext): Traffit's public list for career pages. The
answer below keeps the shape of a real one (28 Dec), with the made-up company "Dune Data"."""

import json
from datetime import date

import httpx
from test_fetch24_job_list import Refusing
from test_job_links import BOARDS, CAREERS, deps, row
from test_more_ats import ACME, keep_all

from jobengine import http
from jobengine.screen.add_link import board_link
from jobengine.settings import load_settings
from jobengine.sweep import job_links
from jobengine.sweep.sources import ats

BOARD = ats.Board("traffit", "dunedata")
LINK = "https://dunedata.traffit.com/public/an/1452321b5ad9541dc588?source=career_page"
LIST = "https://dunedata.traffit.com/public/job_posts/published"
TEXT = "<p>Kubernetes i Terraform na AWS, praca z zespołami produktowymi.</p>" * 20


def job(title, link=LINK, place="Warszawa", **extra):
    where = {"iso": "pl", "locality": place, "region1": "Mazowieckie", "country": "Polska"}
    return {"url": link, "id": 116, "valid_start": "2026-09-22 15:12:13", "awarded": False,
            "advert": {"id": 307, "name": title, "language": "pl", "locations": [where],
                       "values": [{"field_id": "description", "value": "<p>O nas</p>"},
                                  {"field_id": "geolocation", "value": json.dumps(where)},
                                  {"field_id": "requirements", "name": "Opis stanowiska",
                                   "value": TEXT},
                                  {"field_id": "benefits", "name": "Pusty", "value": None}]},
            **extra}


def test_links_are_recognised():
    for link in (LINK, "https://dunedata.traffit.com/career/",
                 "https://dunedata.traffit.com/public/form/a/2f2f?source=career_page"):
        assert ats.board_from_url(link) == BOARD
    for link in ("https://cdn3.traffit.com/builds/v6/public/favicon.png",
                 "https://app.traffit.com/public/x", "https://traffit.com/public/x"):
        assert ats.board_from_url(link) is None
    page = f'<img src="https://cdn3.traffit.com/public/x.png"><a href="{LINK}">Zobacz ofertę</a>'
    assert ats.board_in_page("https://dunedata.pl/kariera", page) == BOARD
    assert ats.board_from_url(board_link(BOARD)) == BOARD


def test_the_list_gives_title_place_and_the_whole_text():
    asked = []

    def get(url, params):
        asked.append(url)
        return [job("DevOps Engineer (k/m/n) (AWS/Azure)"), {"id": 1}, "odd",
                job("Kucharz", LINK + "2")]

    postings, dropped, _ = ats.traffit(ACME, BOARD, get, lambda t, p: "Engineer" in t)
    [found] = postings
    assert asked == [LIST] and dropped == 1
    assert (found.location_text, found.url) == ("Warszawa, Poland", LINK)
    assert (found.posting_id, found.posted_date) == ("traffit-dunedata-116", date(2026, 9, 22))
    assert found.description.startswith("O nas\nOpis stanowiska\nKubernetes i Terraform")
    assert "Mazowieckie" not in found.description and "Pusty" not in found.description
    assert ats.traffit(ACME, BOARD, lambda u, p: {"error": 1}, keep_all) == ([], 0, 0)


def test_a_waiting_job_is_filled_from_the_list_its_careers_page_links_to():
    """The careers page's cards say only "Zobacz ofertę" on the link."""
    card = f'<div><h3>DevOps Engineer (k/m/n)</h3><a href="{LINK}">Zobacz ofertę</a></div>'
    d = deps([row(city="Warsaw", country="Poland")], careers={"dune data": CAREERS})
    d.page = Refusing({CAREERS: card}, {})
    d.get = lambda url, params: [job("DevOps Engineer (k/m/n)")] if url == LIST else {}
    result = job_links.run(d, BOARDS)
    assert len(result.labels) == 1, result
    assert d.repo.rows["p0"]["URL"] == LINK
    assert "Kubernetes i Terraform" in " ".join(d.repo.rows["p0"]["body"])


def test_the_request_asks_for_100_jobs_and_only_traffit_gets_that_header():
    seen = {}

    def answer(request):
        seen[request.url.host] = request.headers.get("X-Request-Page-Size")
        return httpx.Response(200, json=[])

    http.set_transport(httpx.MockTransport(answer))
    try:
        s = load_settings("dev")
        http.get_json(LIST, s=s)
        http.get_json("https://dune.recruitee.com/api/offers/", s=s)
    finally:
        http.set_transport(None)
    assert seen == {"dunedata.traffit.com": "100", "dune.recruitee.com": None}
