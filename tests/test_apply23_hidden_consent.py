"""APPLY-23 B (29 Dec, MORO on Workable): the consent box at the end of the form is invisible
(opacity 0) under a drawn one, so the report did not name it at all."""

import pytest
from test_form_bot import browser
from test_telegram_bot import settings

from jobengine.apply import form_bot, form_submit
from jobengine.apply.form_bot import Answer, Field

URL = "https://jobs.example.com/apply/1"
DATA = ("I consent to the collection, processing and storage of my personal data for "
        "recruitment purposes")
VALUES = {"first_name": "Paul", "email": "paul@dune.example"}
PAGE = """<!doctype html><html><head><title>Apply</title><style>
.b input {{ opacity: 0; position: absolute }} .off {{ display: none }}</style></head><body>
<div role="dialog"><p>We use cookies</p><label class="b"><input type="checkbox"> Statistics
</label></div>
<form><label for="f">First name *</label><input id="f" name="firstname" required>
<label for="e">Email *</label><input id="e" type="email" required>
<label class="b"><input type="checkbox" name="privacy_policy" {required}><span>{text}</span></label>
<label class="off"><input type="checkbox" name="trap"> Leave this empty</label>
</form></body></html>"""


def consent(label, required=False):
    return form_bot.consent_answer(Field("c", "checkbox", label, required=required))


def run(tmp_path, monkeypatch, required=""):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 50)
    ticked = []

    def serve(context):
        context.route(URL, lambda route: route.fulfill(
            status=200, content_type="text/html; charset=utf-8",
            body=PAGE.format(text=DATA, required=required)))

    result = form_bot.dry_run(settings(), URL, VALUES, [], folder=tmp_path, prepare=serve,
                              check=lambda page: ticked.append(page.evaluate(
                                  "document.querySelector('[name=privacy_policy]').checked")))
    return result, ticked[0]


@browser
def test_the_box_is_named_and_left_when_it_is_not_marked(tmp_path, monkeypatch):
    result, ticked = run(tmp_path, monkeypatch)
    boxes = [a for a in result.answers if a.field.kind == "checkbox"]
    assert [a.field.label for a in boxes] == [DATA]  # no cookie switch, no hidden trap
    assert boxes[0].note == form_bot.UNMARKED_CONSENT and not ticked
    assert "a consent box about your data" in form_bot.report(result)


@browser
def test_a_required_one_is_ticked(tmp_path, monkeypatch):
    result, ticked = run(tmp_path, monkeypatch, "required")
    [box] = [a for a in result.answers if a.field.kind == "checkbox"]
    assert box.source == "consent" and ticked


@pytest.mark.parametrize("label, note", [
    (DATA, form_bot.UNMARKED_CONSENT),
    ("I agree to the processing of my personal data for future recruitment",
     form_bot.OPTIONAL_CONSENT),
    ("I agree to receive the newsletter", form_bot.OPTIONAL_CONSENT)])
def test_only_a_box_about_your_data_is_unexplained(label, note):
    assert consent(label).note == note


def test_submit_is_not_pressed_while_it_is_open():
    ready = [Answer(Field("0", "text", "First name", required=True), "Paul", source="profile"),
             Answer(Field("1", "file", "Resume"), "cv.pdf", source="resume")]
    assert form_submit.blockers(ready, True) == []
    [why] = form_submit.blockers([*ready, consent(DATA)], True)
    assert why.startswith("a consent box that is not marked as required")
    assert form_submit.blockers([*ready, consent("I want the newsletter")], True) == []
