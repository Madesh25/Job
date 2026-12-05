"""P27 (F25-33, 5 Dec): the 5 Dec /fetch said "direct link for PHOENIX CONTACT BUSINESS
SERVICES SPÓŁKA Z OGRANICZONĄ ODPOWIEDZIALNOŚCIĄ not looked up: UnicodeError: label empty or
too long". The board guess built one host name over 63 characters from the whole legal name.
Made-up boards."""

from datetime import date

from jobengine import http
from jobengine.contacts.linkedin_notes import short_company
from jobengine.screen.add_link import short_company as without_legal_form
from jobengine.settings import load_settings
from jobengine.sweep.models import TargetCompany
from jobengine.sweep.sources import ats

PHOENIX = "PHOENIX CONTACT BUSINESS SERVICES SPÓŁKA Z OGRANICZONĄ ODPOWIEDZIALNOŚCIĄ"
ASTRAL = "ASTRAL FOREST PROSTA SPÓŁKA AKCYJNA"


def test_polish_legal_forms_go():
    assert without_legal_form(PHOENIX) == "PHOENIX CONTACT BUSINESS SERVICES"
    assert without_legal_form(ASTRAL) == "ASTRAL FOREST"
    assert without_legal_form("Acme spółka jawna") == "Acme"
    assert without_legal_form("Acme Sp. z o.o.") == "Acme"


def test_the_card_and_notes_read_the_name_people_use():
    assert short_company(ASTRAL) == "Astral Forest"
    assert short_company(PHOENIX) == "Phoenix Contact Business"
    assert short_company("ABN AMRO") == "ABN AMRO"  # capitals without a legal form stay
    assert short_company("ABB Business Services Sp. z o.o.") == "ABB Business"


def test_board_names_have_no_legal_form_and_fit_a_host():
    assert ats.name_slugs(PHOENIX) == ["phoenixcontactbusinessservices",
                                       "phoenix-contact-business-services"]
    assert all(len(s) <= ats.MAX_SLUG for s in ats.name_slugs("word " * 30))
    assert ats.name_slugs("word " * 30) == []  # only one too long a name: nothing to try


def test_a_name_no_host_can_hold_is_skipped_not_an_error():
    asked = []

    def get(url, params):
        asked.append(url)
        if "recruitee" in url:
            raise UnicodeError("label empty or too long")
        raise http.HttpError("GET failed: HTTP 404", status=404)

    detector = ats.Detector(load_settings("local", {}), None, get, None, date(2026, 12, 5))
    company = TargetCompany("Acme Cloud", "", "Unknown", True, None)
    assert detector.guess(company) is None
    assert any("recruitee" in url for url in asked)
