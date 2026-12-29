"""FETCH-23 part B (24 Dec): board names. The full name is tried before its words are cut,
then with the row's country (Deloitte's SmartRecruiters board is deloittenetherlands); a
slogan after a spaced dash and the word Careers are no part of the name; and a 429 or no
answer is "not known", never a 14-day "no job board" mark."""

from datetime import date

from test_job_links import deps, row

from jobengine import http
from jobengine.settings import load_settings
from jobengine.sweep import job_links
from jobengine.sweep.models import TargetCompany
from jobengine.sweep.sources import ats

S = load_settings("local", {})


def test_board_names_to_try():
    assert ats.guess_slugs("Deloitte", "Netherlands") == ["deloitte", "deloittenetherlands"]
    assert ats.guess_slugs("Deloitte Netherlands", "Netherlands")[0] == "deloittenetherlands"
    assert ats.guess_slugs("MO4 - Setting New Offshore Standards")[0] == "mo4"
    assert "propursuit" in ats.guess_slugs("ProPursuit Careers", "Ireland")
    assert "wypoon" in ats.guess_slugs("Wypoon Technologies", "Ireland")
    assert ats.name_slugs("Siemens AG") == ["siemens"]


def smartrecruiters(found_slug, refuse=None):
    asked = []

    def get(url, params):
        asked.append(url)
        if refuse is not None:
            raise http.HttpError("GET failed: HTTP 429", status=refuse)
        if f"/companies/{found_slug}/postings" in url:
            return {"totalFound": 3, "content": []}
        raise http.HttpError("GET failed: HTTP 404", status=404)

    return get, asked


def test_deloitte_in_the_netherlands_is_found_with_its_country():
    get, asked = smartrecruiters("deloittenetherlands")
    detector = ats.Detector(S, None, get, None, date(2026, 12, 24))
    board = detector.guess(TargetCompany("Deloitte", "", "Unknown", True, "Netherlands"))
    assert board is not None and (board.ats, board.token) == ("smartrecruiters",
                                                              "deloittenetherlands")
    assert not detector.unsure


def test_a_429_leaves_no_fourteen_day_mark():
    get, _asked = smartrecruiters("none", refuse=429)
    d = deps([row()], get=get)
    no_board: dict[str, str] = {}
    assert job_links.from_board(d, "Dune Data", "DevOps Engineer", "Amsterdam", "Netherlands",
                                {}, no_board) is None
    assert no_board == {}
    get, _asked = smartrecruiters("none")  # every name answered 404: no board, marked
    d = deps([row()], get=get)
    job_links.from_board(d, "Dune Data", "DevOps Engineer", "Amsterdam", "Netherlands", {},
                         no_board)
    assert list(no_board) == ["dune data"]
