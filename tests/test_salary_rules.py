"""FEAT-04 (your choices, 8 Dec): the expected salary for one job. A posted range gives its
middle; no range gives your Notion Config figure for the country; never below the visa
minimum plus 10% (the Netherlands, Ireland). Your saved /answer still wins. Test amounts
only: yours are typed in Notion Config."""

from datetime import date

from jobengine.apply import autofill, pack, salary
from jobengine.apply.form_bot import Field, plan
from jobengine.config_store import ConfigStore
from jobengine.settings import load_settings

S = load_settings("local", {})
CONFIG = ConfigStore.from_values({"apply.salary.netherlands": "EUR 60000 a year",
                                  "apply.salary.poland": "PLN 20000 a month"})


def test_the_ranges_the_boards_write():
    low, high = salary.parse_range("18 000 - 24 000 PLN per month, b2b (NoFluffJobs)")
    assert (low.amount, high.amount, low.currency, low.period) == (18000, 24000, "PLN", "month")
    low, high = salary.parse_range("€60K \u2013 €80K (Ashby)")
    assert (low.amount, high.amount, low.period) == (60000, 80000, "year")
    assert salary.parse_range("PLN 18 000 \u2013 24 000 (Pracuj.pl)")[0].period == "month"
    assert salary.parse_range("€55/hr - €70/hr") is None  # an hourly rate
    assert salary.parse_range("Competitive salary") is None


def test_the_middle_of_a_posted_range():
    found = salary.expected(S, CONFIG, {"Country": "Netherlands",
                                        "Salary": "60000 - 80000 EUR (Adzuna)"})
    assert found.money.text() == "EUR 70,000 a year"
    assert found.how == "the middle of the posted range (EUR 60,000 to 80,000 a year)"


def test_no_range_takes_the_config_figure_and_never_below_the_visa_minimum():
    found = salary.expected(S, CONFIG, {"Country": "Poland"})
    assert (found.money.text(), found.how) == ("PLN 20,000 a month",
                                               "your Notion Config figure for Poland")
    low = salary.expected(S, CONFIG, {"Country": "Netherlands",
                                      "Salary": "40000 - 50000 EUR (Adzuna)"})
    # EUR 4,523 a month (2027) x 12 x 1.1 = 59,704: rounded up
    assert low.money.text() == "EUR 60,000 a year" and low.how.endswith("plus 10%")
    assert salary.expected(S, CONFIG, {"Country": "Ireland"}) is None
    assert salary.missing_figure(CONFIG, "Ireland") and not salary.missing_figure(CONFIG,
                                                                                  "Poland")


def test_the_pack_says_how_and_a_saved_answer_wins():
    values = {"Company": "Acme", "Role": "SRE", "Country": "Netherlands",
              "Salary": "60000 - 80000 EUR (Adzuna)"}
    text = pack.build(S, CONFIG, values, [], date(2026, 12, 8), salary="EUR 70,000 a year",
                      salary_how="the middle of the posted range")
    assert "- Expected: EUR 70,000 a year (the middle of the posted range)" in text
    fields = autofill.fields(S, CONFIG, values, salary="EUR 65000 a year")
    assert fields["expected_salary"] == "EUR 65000 a year"
    assert fields["expected_salary_month_number"] == "5417"


def test_the_form_bot_answers_as_the_field_asks():
    values = autofill.fields(S, CONFIG, {"Company": "Acme", "Country": "Netherlands",
                                         "Salary": "60000 - 80000 EUR (Adzuna)"})
    asked = [Field("a", "text", "Expected salary"),
             Field("b", "text", "Expected monthly gross salary"),
             Field("c", "number", "Salary expectation per year"),
             Field("d", "number", "Expected salary (per month)"),
             Field("e", "text", "Expected salary in PLN")]
    got = {a.field.ref: (a.value, a.note) for a in plan(asked, values, [])}
    assert got["a"][0] == "EUR 70,000 a year"
    assert got["b"][0] == "EUR 5,833 a month"
    assert got["c"][0] == "70000" and got["d"][0] == "5833"
    assert got["e"] == (None, "no answer yet (it asks in PLN, your figure is in EUR)")
