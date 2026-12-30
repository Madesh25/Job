"""The expected salary for one job (FEAT-04, 8 Dec; your rule of 29 Dec, APPLY-27 B). A posted
range gives its middle; a middle below the visa minimum asks you; no range gives your Notion Config
figure for the country, else the visa minimum. Your saved /answer still wins. Test amounts only:
yours are typed in Notion Config."""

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


def test_no_range_takes_the_config_figure_else_the_visa_minimum():
    found = salary.expected(S, CONFIG, {"Country": "Poland"})
    assert (found.money.text(), found.how) == ("PLN 20,000 a month",
                                               "your Notion Config figure for Poland")
    found = salary.expected(S, CONFIG, {"Country": "Ireland"})  # no Config figure there
    assert (found.money.text(), found.how) == ("EUR 40,904 a year",
                                               "the visa minimum for Ireland")
    found = salary.expected(S, ConfigStore.from_values({}), {"Country": "Netherlands"})
    assert found.money.text() == "EUR 4,523 a month"  # 2027, under 30; as it is, no 10% more
    low = ConfigStore.from_values({"apply.salary.netherlands": "EUR 40000 a year"})
    found = salary.expected(S, low, {"Country": "Netherlands"})
    assert (found.money.text(), found.how) == (
        "EUR 54,276 a year",
        "your Notion Config figure for Netherlands, raised to the visa minimum")


def test_a_middle_below_the_visa_minimum_asks_you_first():
    values = {"Company": "Acme", "Country": "Netherlands", "Salary": "40000 - 50000 EUR (Adzuna)"}
    assert salary.expected(S, CONFIG, values).ask
    # one a little above it is taken as it is
    fine = salary.expected(S, CONFIG, {**values, "Salary": "50000 - 60000 EUR (Adzuna)"})
    assert not fine.ask and fine.money.text() == "EUR 55,000 a year"
    fields = autofill.fields(S, CONFIG, values)
    assert "expected_salary" not in fields and "expected_salary_year" not in fields
    for kind, label in (("text", "Expected salary"), ("number", "Expected salary per year"),
                        ("text", "Expected monthly gross salary in EUR")):
        [answer] = plan([Field("0", kind, label)], fields, [])
        assert answer.value is None
        assert "(EUR 45,000 a year) is below the visa minimum. You decide" in answer.note
    # your saved answer decides it
    fields = autofill.fields(S, CONFIG, values, salary="EUR 56000 a year")
    assert fields["expected_salary_year_number"] == "56000"
    assert "expected_salary_open" not in fields


def test_poland_without_your_figure_says_so():
    nothing = ConfigStore.from_values({})
    assert salary.expected(S, nothing, {"Country": "Poland"}) is None
    assert salary.missing_figure(nothing, "Poland", S)
    assert not salary.missing_figure(nothing, "Ireland", S)  # it has a visa minimum
    fields = autofill.fields(S, nothing, {"Company": "Acme", "Country": "Poland"})
    [answer] = plan([Field("0", "text", "Expected salary")], fields, [])
    assert answer.value is None and "your Config row apply.salary.poland is empty" in answer.note
    # words you typed in Config yourself are kept
    mine = ConfigStore.from_values({"apply.expected_salary": "Open to discuss"})
    fields = autofill.fields(S, mine, {"Company": "Acme", "Country": "Poland"})
    assert fields["expected_salary"] == "Open to discuss"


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
