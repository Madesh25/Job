"""APPLY-27 B and C (30 Dec): "salary ireland" gave a sentence, and forms ask for a number."""

import pytest
from test_apply24_quick_answers import bot, copies


@pytest.mark.parametrize("text, year, month", [
    ("salary netherlands", "EUR 54,276 a year", "EUR 4,523 a month"),
    ("salary ireland", "EUR 40,904 a year", "EUR 3,409 a month")])
def test_a_country_without_a_job_gives_a_figure_per_year_and_per_month(text, year, month):
    _d, say, _tap = bot()
    [sent] = say(text)
    assert sent["text"] in (year, month)
    digits = [a.split()[1].replace(",", "") for a in (year, month)]
    assert copies(sent) == [year, digits[0], month, digits[1]]


def test_poland_says_what_is_missing_and_never_names_the_visa_minimum_as_an_answer():
    _d, say, _tap = bot()
    [sent] = say("salary poland")
    assert sent["text"].startswith("[DEV] Poland has no visa minimum, and your Config row "
                                   "apply.salary.poland is empty.")
    assert copies(sent) == []


def test_the_open_job_below_the_visa_minimum_asks_you():
    d, say, _tap = bot()
    pid = next(iter(d.repo.rows))
    d.repo.rows[pid].update({"Country": "Netherlands", "Salary": "40000 - 50000 EUR (Adzuna)"})
    d.open_card = (pid, d.now())
    texts = [p["text"] for p in say("salary")]
    assert "is below the visa minimum. You decide: /answer Expected salary (Neth" in texts[1]


def test_address_offers_the_city_and_country():
    _d, say, _tap = bot()
    first, place = say("address")
    assert "no saved answer for \"Address\"" in first["text"]
    assert first["text"].endswith("City and country:")
    assert place["text"] == "Chennai, India" and copies(place) == ["Chennai, India"]
