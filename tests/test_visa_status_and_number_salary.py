"""APPLY-12 (16 Dec, Zinkworks on Teamtailor): a visa status list none of whose statuses is
yours gets "Other", and a number-only salary box gets digits or a plain reason."""

from test_form_bot import VALUES, _serve, browser
from test_telegram_bot import settings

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


# APPLY-12 retest (21 Dec 13:27 IST, /dryrun Zinkworks): your saved "Visa status" answer
# stopped the "Other" check, and a saved salary answer was typed into the digits-only box.
SAVED_VISA = [{"q": "Visa status",
               "a": "Indian citizen, I need a work permit and visa sponsorship"}]


def test_your_saved_visa_answer_still_gives_other():
    field = Field("v", "radio", "What is your current Visa Status?*", options=ZINKWORKS)
    [got] = form_bot.plan([field], {}, SAVED_VISA)
    assert (got.value, got.source, got.note) == ("Other", "status", "")


def test_a_saved_salary_answer_gives_digits_in_a_number_box():
    field = Field("s", "number", "What is your expected salary range for this role?")
    saved = [{"q": "expected salary range", "a": "EUR 65,000 to 75,000 a year"}]
    assert form_bot.plan([field], {}, saved)[0].value == "65000"
    words = [{"q": "expected salary range", "a": "Open, any range at or above the minimum"}]
    got = form_bot.plan([field], {}, words)[0]
    assert got.value is None and got.note == form_bot.NO_SALARY_FIGURE


def test_other_number_boxes_keep_a_plain_number():
    years = Field("y", "number", "Years of experience with Kubernetes")
    assert form_bot.plan([years], {}, [{"q": "Years of experience with Kubernetes",
                                        "a": "4 years"}])[0].value == "4"
    assert form_bot.plan([years], {}, [{"q": "Years of experience with Kubernetes",
                                        "a": "2.5"}])[0].value == "2.5"


TEAMTAILOR = """<html><body><form>
<label for="sal">What is your expected salary range for this role?</label>
<input id="sal" name="candidate[answers][1]" type="text" inputmode="numeric" pattern="[0-9]*">
<label for="num">Notice period in days</label><input id="num" type="number">
<label for="nm">First name</label><input id="nm" type="text" pattern="[A-Za-z]*">
</form></body></html>"""


@browser
def test_a_digits_only_box_is_read_as_a_number_box(tmp_path, monkeypatch):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 100)
    result = form_bot.dry_run(settings(), "https://jobs.example.com/apply", VALUES, [],
                              folder=tmp_path, prepare=_serve(TEAMTAILOR))
    kinds = {a.field.label: a.field.kind for a in result.answers}
    assert kinds["What is your expected salary range for this role?"] == "number"
    assert kinds["Notice period in days"] == "number"
    assert kinds["First name"] == "text"
