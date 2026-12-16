"""APPLY-07 retest (16 Dec, Run Log '/dryrun 15:36', BETBY on Workable): (1) each dropdown keeps
its value in a hidden box (name CA_56753, 1x1 px, clip rect(0 0 0 0), aria-hidden) that was
read as a second question, so 10 fields were 12; (2) "Select your English language
proficiency" (No knowledge ... Fluent) got 'no option matches "C1 (only where the form
requires a level)"'."""

import pytest
from test_form_bot import VALUES, _serve, browser, settings

from jobengine.apply import form_bot
from jobengine.apply.form_bot import Field

HOLDER = ('<input name="{n}" type="text" aria-hidden="true" tabindex="-1" '
          'style="position:absolute;width:1px;height:1px;clip:rect(0 0 0 0);overflow:hidden">')
WORKABLE = f"""<!doctype html><html><head><title>Apply</title></head><body><form>
<label for="fn">First name</label><input id="fn" name="firstname">
<label for="em">Email</label><input id="em" name="email" type="email">
<div><span id="CA_56753_label">Select your English language proficiency</span>
<input id="input_CA_56753_input" role="combobox" aria-labelledby="CA_56753_label">
{HOLDER.format(n="CA_56753")}</div>
<div><span id="CA_56811_label">Select your Russian language proficiency</span>
<input id="input_CA_56811_input" role="combobox" aria-labelledby="CA_56811_label">
{HOLDER.format(n="CA_56811")}</div>
<label for="cv">Resume</label><input id="cv" type="file" style="width:1px;height:1px">
</form></body></html>"""


@browser
def test_the_hidden_value_boxes_are_not_questions(tmp_path, monkeypatch):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 100)
    monkeypatch.setattr(form_bot, "READ_MORE", 0)
    result = form_bot.dry_run(settings(), "https://jobs.example.com/apply", VALUES, [],
                              folder=tmp_path, prepare=_serve(WORKABLE))
    labels = [a.field.label for a in result.answers]
    assert labels == ["First name", "Email", "Select your English language proficiency",
                      "Select your Russian language proficiency", "Resume"]


LEVELS = ("No knowledge", "Beginner", "Intermediate", "Upper-intermediate", "Fluent")


@pytest.mark.parametrize("english,picked", [
    ("C1 (only where the form requires a level)", "Fluent"),
    ("C2", "Fluent"), ("B2", "Upper-intermediate"), ("B1", "Intermediate"),
    ("Fluent", "Fluent"),
])
def test_a_cefr_level_finds_the_forms_word(english, picked):
    field = Field("0", "select", "Select your English language proficiency", LEVELS)
    [a] = form_bot.plan([field], {"english": english}, [])
    assert (a.value, a.note) == (picked, "")


def test_a_text_field_gets_the_level_without_its_note():
    [a] = form_bot.plan([Field("0", "text", "English level")],
                        {"english": "C1 (only where the form requires a level)"}, [])
    assert a.value == "C1"


def test_without_note():
    assert form_bot.without_note("C1 (only where the form requires a level)") == "C1"
    assert form_bot.without_note("(only a note)") == "(only a note)"
    assert form_bot.without_note("90 days") == "90 days"
