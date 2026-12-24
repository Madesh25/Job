"""FETCH-19 part A (23 Dec, DEV): the Oracle detail call answered HTTP 406 and Eightfold's
search 'not a web page (application/json)': the /fetch page reader did not accept JSON. The
FETCH-18 tests passed because their fake page getter had no content type, so this one goes
through http.get_page with a site that answers JSON only when JSON is accepted."""

import json

import httpx
import pytest
from test_full_descriptions import DETAIL, ORACLE_URL

from jobengine import http
from jobengine.bot_state import FakeBotState
from jobengine.notion_repo import FakeJobsRepo
from jobengine.settings import load_settings
from jobengine.sweep import fulltext, job_links

S = load_settings("local", {})
EIGHTFOLD = {"positions": [{"id": 7, "name": "DevOps Engineer", "location": "Warsaw, Poland"}]}


def answer(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if "/hcmRestApi/" in path or path.startswith("/api/apply/v2/jobs"):
        if "application/json" not in request.headers.get("accept", ""):
            return httpx.Response(406, text="Not Acceptable")
        body = DETAIL if "/hcmRestApi/" in path else EIGHTFOLD
        return httpx.Response(200, json=body)
    if path == "/feed.json":  # a JSON answer for an ordinary link is still not a page
        return httpx.Response(200, json={"a": 1})
    return httpx.Response(200, html="<html><body><div id='app'></div></body></html>")


@pytest.fixture(autouse=True)
def site():
    http.set_transport(httpx.MockTransport(answer))
    yield
    http.set_transport(None)


def test_the_job_systems_own_calls_ask_for_json():
    assert fulltext.wants_json(fulltext.oracle_detail_url(ORACLE_URL))
    assert fulltext.wants_json(job_links.eightfold_search_url(
        "jobs.netflix.com", "netflix.com", "DevOps Engineer", "Poland"))
    assert fulltext.wants_json(job_links.eightfold_job_url("jobs.netflix.com", "netflix.com", "7"))
    assert not fulltext.wants_json(ORACLE_URL)
    assert not fulltext.wants_json("https://careers.acme.com/jobs?q=hcmRestApi")


def test_an_oracle_job_is_read_through_the_real_page_reader():
    deps = job_links.Deps(s=S, repo=FakeJobsRepo([]), page=fulltext.page_getter(S),
                          state=FakeBotState())
    text = job_links._page_text(deps, ORACLE_URL)
    assert text and "Run the Kubernetes platform" in text
    assert len(text) >= job_links._full_min(deps)


def test_eightfold_search_answers_json_through_the_real_page_reader():
    page = fulltext.page_getter(S)
    url = job_links.eightfold_search_url("jobs.netflix.com", "netflix.com", "DevOps Engineer",
                                         "Poland")
    _final, body = page(url)
    assert json.loads(body)["positions"][0]["name"] == "DevOps Engineer"


def test_without_json_the_detail_call_is_refused_and_other_json_stays_refused():
    with pytest.raises(http.HttpError, match="HTTP 406"):
        http.get_page(fulltext.oracle_detail_url(ORACLE_URL), s=S)
    with pytest.raises(http.HttpError, match="not a web page"):
        fulltext.page_getter(S)("https://careers.acme.com/feed.json")
