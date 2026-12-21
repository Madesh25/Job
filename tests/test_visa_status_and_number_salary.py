"""APPLY-12 (16 Dec, Zinkworks on Teamtailor): a visa status list none of whose statuses is
yours gets "Other", and a number-only salary box gets digits or a plain reason."""

from jobengine.apply import form_bot
from jobengine.apply.form_bot import Field

NEEDS = {"sponsorship_needed": "Yes", "authorized_without_sponsorship": "No"}
ZINKWORKS = ["Irish Citizen", "EU Passport", "1G", "Stamp 4", "Other", "UK Citizen"]


def one(field, values):
    return form_bot.plan([field], values, [])[0]


def test_none_of_the_statuses_is_yours_gives_other():
    got = one(Field("v", "radio", "What is your current Visa Status?", options=ZINKWORKS), NEEDS)
    assert got.value == "Other" and got.option == 4
    assert form_bot.SOURCES[got.source] == "none of the listed statuses is yours"


def test_a_sponsorship_option_is_chosen_before_other():
    options = ["Irish Citizen", "Stamp 4", "Requires sponsorship", "Other"]
    got = one(Field("v", "select", "Current immigration status", options=options), NEEDS)
    assert got.value == "Requires sponsorship"


def test_no_status_is_chosen_without_other_or_a_need():
    no_other = ["Irish Citizen", "EU Passport", "Stamp 4"]
    assert one(Field("v", "radio", "Visa status", options=no_other), NEEDS).option is None
    allowed = {"sponsorship_needed": "No", "authorized_without_sponsorship": "Yes"}
    assert one(Field("v", "radio", "Visa status", options=ZINKWORKS), allowed).option is None


def test_a_number_box_gets_the_figure_from_the_words():
    for words, digits in (("EUR 60,000 to 70,000 a year", "60000"), ("60k", "60000"),
                          ("about 65 000 euro", "65000")):
        got = one(Field("s", "number", "What is your expected salary?"),
                  {"expected_salary": words})
        assert got.value == digits


def test_a_number_box_never_gets_letters():
    got = one(Field("s", "number", "What is your expected salary?"),
              {"expected_salary": "Open to discuss, in line with the market"})
    assert got.value is None
    assert "Config apply.salary" in got.note and "did not take" not in got.note
