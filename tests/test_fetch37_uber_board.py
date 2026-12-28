"""FETCH-37 part C (28 Dec): Uber's jobs are on an Oracle site the bot can read, but Uber was in
own_site_companies and always skipped. The answer below has the shape of Oracle's public
search, with made-up jobs."""

import pytest

from jobengine import safety
from jobengine.settings import load_settings
from jobengine.sweep.models import TargetCompany
from jobengine.sweep.sources import ats

S = load_settings("dev")
HOST = "iaziqy.fa.ocs.oraclecloud.com"


def company(name, url="https://www.uber.com/careers/"):
    return TargetCompany(name, url, "Custom", True, None)


def answer(url, params):
    assert url == f"https://{HOST}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
    assert "siteNumber=UberCareers," in params["finder"]
    return {"items": [{"locationsFacet": [{"Id": 7, "Name": "Netherlands"}], "requisitionList": [
        {"Id": "160001", "Title": "Site Reliability Engineer", "PostedDate": "2026-12-20",
         "PrimaryLocation": "Amsterdam, Netherlands"},
        {"Id": "160002", "Title": "Courier Manager", "PrimaryLocation": "Paris, France"}]}]}


def fetch(companies):
    def page(url):
        raise AssertionError(f"no page is opened: {url}")

    return ats.fetch(S, companies, lambda title, place: "Engineer" in title, get=answer,
                     post=lambda u, b: {}, page=page)


@pytest.mark.parametrize("name", ["Uber", "Uber (NL)"])
def test_ubers_board_is_read(name):
    result = fetch([company(name)])
    [job] = result.postings
    assert (job.title, job.company, job.location_text) == (
        "Site Reliability Engineer", "Uber", "Amsterdam, Netherlands")
    assert job.url == (f"https://{HOST}/hcmUI/CandidateExperience/en/sites/UberCareers/job/160001")
    assert result.own_site == [] and result.read


def test_its_host_is_allowed_and_the_other_own_sites_stay_closed():
    safety.assert_fetch_allowed(f"https://{HOST}/hcmRestApi/", S)
    result = fetch([company("Revolut", "https://www.revolut.com/careers/"), company("Uber"),
                    company("Uber (NL)")])
    assert result.own_site == ["Revolut"]
    assert len(result.postings) == 1  # two rows of one company: the board is read once
