"""FETCH-41 part A (28 Dec): freehire.me had SoftwareOne's job, but without any place, so it
was refused, and the country filter did not even return it. The place is read from the text's
own location line. Made-up texts in the form of the real one."""

import pytest
from test_fetch27_freehire import answer, find, hit

from jobengine.sweep import copy_boards, freehire_pass

BODY = "\nYou help our customers move to GitHub with Azure and Terraform every day. " * 15
REAL = ("Location: *Netherlands, Amsterdam* | Work Arrangement: *Hybrid* | Visa Requirements *: "
        "Valid working visa for Netherlands* | Reports to: *Regional Lead*")
COMPANY, ROLE = "SoftwareOne", "Devops/Github consultant"


def bare(line, **extra):
    return {**hit(title=ROLE, company=COMPANY, city=None, country=None, source="jibe",
                  text=f"Why us?\n{line}{BODY}"), "regions": [], **extra}


def test_the_softwareone_job(freehire_quiet):
    calls = answer(freehire_quiet, bare(REAL))
    found = find(COMPANY, ROLE, "Amsterdam", "Netherlands", "2026-12-28")
    assert found is not None and found.board == "freehire.me (jibe)"
    [(_url, params, _headers)] = calls  # one request: the country, or no place at all
    assert params["countries"] == "nl" and params["regions"] == "none"


@pytest.mark.parametrize("line, city, country", [
    ("**Location:** Amsterdam", "Amsterdam", "Netherlands"),
    ("Work location - Warsaw, Poland", "Warszawa", "Poland"),
    ("Office: Cracow", "Kraków", "Poland"),
    ("Based in The Hague", "Den Haag", "Netherlands"),
    ("- Locatie: 's-Hertogenbosch", "Den Bosch", "Netherlands"),
    ("Standplaats: Utrecht", "Utrecht", "Netherlands"),
    ("Lokalizacja: Wrocław", "Wroclaw", "Poland"),
    ("Contract: B2B | Location: Dublin or Cork | Start: now", "Dublin", "Ireland"),
    ("Location: Ireland", None, "Ireland")])
def test_the_line_names_the_place(freehire_quiet, line, city, country):
    answer(freehire_quiet, bare(line))
    assert find(COMPANY, ROLE, city, country, "2026-12-28") is not None


@pytest.mark.parametrize("line, city", [
    ("", "Amsterdam"),  # no such line
    ("Location: Bucharest, Romania", "Amsterdam"),
    ("Location: Netherlands", "Amsterdam"),  # the row has a city: the country is not enough
    ("Location: Any office in Europe", "Amsterdam"),
    ("Location: Paris | Visa: valid working visa for Amsterdam, Netherlands", "Amsterdam"),
    ("Location: Paris. We also have an office in Amsterdam", "Amsterdam"),
    ("Location: Paris\nOffice: Amsterdam", "Amsterdam"),
    ("Office: Paris\nLocation: Rotterdam\nBased in Amsterdam", "Amsterdam"),
    ("Language: Dutch. Our offices are in Amsterdam and Paris", "Amsterdam"),
    ("Visa: Valid working visa for Netherlands", None),
    ("Location: Paris | Visa: Netherlands", None)])
def test_a_place_named_elsewhere_proves_nothing(freehire_quiet, line, city):
    answer(freehire_quiet, bare(line))
    assert find(COMPANY, ROLE, city, "Netherlands", "2026-12-28") is None


@pytest.mark.parametrize("fields", [
    {"countries": ["ro"]}, {"location": "Bucharest"}, {"regions": ["eu"]},
    {"cities": ["Paris"]}])
def test_a_place_in_the_fields_wins_over_the_text(freehire_quiet, fields):
    answer(freehire_quiet, bare(REAL, **fields))
    assert find(COMPANY, ROLE, "Amsterdam", "Netherlands", "2026-12-28") is None


def test_the_other_rules_stay(freehire_quiet):
    for wrong in ({"title": "Senior " + ROLE}, {"company": "SoftwareTwo"},
                  {"source": "linkedin"}, {"closed_at": "2026-12-20T00:00:00Z"}):
        answer(freehire_quiet, bare(REAL, **wrong))
        assert find(COMPANY, ROLE, "Amsterdam", "Netherlands", "2026-12-28") is None, wrong


def test_the_waiting_jobs_are_asked_once_more():
    assert freehire_pass.RULES == 4
    assert copy_boards.SEARCH_LIMIT == 40
