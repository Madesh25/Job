"""APPLY-23 C (29 Dec, BearingPoint on Greenhouse): "I have read, understand and accept the
content of the Privacy Policy.*" is a dropdown, and a mandatory consent was left to you."""

import pytest
from test_form_bot import browser
from test_telegram_bot import settings

from jobengine.apply import form_bot, form_submit
from jobengine.apply.form_bot import Answer, Field

URL = "https://jobs.example.com/apply/1"
LABEL = "I have read, understand and accept the content of the Privacy Policy."


@pytest.mark.parametrize("options, index", [
    (("Select...", "Consent"), 1), (("I accept", "I do not accept"), 0),
    (("Zgadzam się", "Nie zgadzam się"), 0), (("Ik ga akkoord", "Ik ga niet akkoord"), 0),
    (("Accept for this job", "Accept for all future jobs"), None),
    (("Decline", "Withdraw consent"), None), ((), None)])
def test_the_one_accepting_option(options, index):
    assert form_bot.accepting_option(options) == index


def plan(required, options=("Select...", "Consent"), label=LABEL):
    [a] = form_bot.plan([Field("p", "select", label, options, required)], {}, [])
    return a


def test_a_mandatory_dropdown_is_accepted_an_optional_one_is_left():
    a = plan(True)
    assert (a.value, a.option, a.source, a.note) == ("Consent", 1, "consent", "")
    assert plan(False, label=LABEL + "*").source == "consent"  # a trailing star is a mark
    assert plan(False).note == form_bot.CONSENT_NOTE
    two = plan(True, ("Consent for this job", "Consent for all future jobs"))
    assert two.note == form_bot.CONSENT_NOTE  # which one is yours to say


def test_the_known_acknowledgement_stays_as_it_was():
    assert plan(True, ("Select...", "Acknowledge/Confirm")).source == "notice"


def test_a_submit_still_needs_your_config():
    ready = [Answer(Field("1", "file", "Resume"), "cv.pdf", source="resume"), plan(True)]
    assert form_submit.blockers(ready, True) == []
    [why] = form_submit.blockers(ready, False)
    assert why.startswith("a required consent box")


PAGE = """<!doctype html><html><head><title>Apply</title></head><body><form>
<label for="f">First name *</label><input id="f" name="firstname" required>
<label for="e">Email *</label><input id="e" type="email" required>
<label for="p">{label}{star}</label>
<div><input id="p" role="combobox" aria-controls="lst" {required}></div>
<div id="lst" role="listbox"></div></form><script>
const box = document.getElementById('p'), list = document.getElementById('lst');
const all = {options};
box.addEventListener('keyup', () => {{
  list.innerHTML = '';
  for (const o of all.filter(o => o.toLowerCase().includes(box.value.toLowerCase()))) {{
    const d = document.createElement('div');
    d.setAttribute('role', 'option'); d.innerText = o;
    d.onclick = () => {{ window.chosen = o; box.value = o; list.innerHTML = ''; }};
    list.appendChild(d);
  }}
}});</script></body></html>"""


@browser
@pytest.mark.parametrize("options, required, chosen", [
    (["Consent"], True, "Consent"), (["Consent"], False, None),
    (["Consent for this job", "Consent for all jobs"], True, None)])
def test_a_greenhouse_list_is_read_before_it_is_answered(tmp_path, monkeypatch, options,
                                                         required, chosen):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 50)
    seen = []

    def serve(context):
        context.route(URL, lambda route: route.fulfill(
            status=200, content_type="text/html; charset=utf-8", body=PAGE.format(
                label=LABEL, star="*" if required else "", options=options,
                required="required" if required else "")))

    result = form_bot.dry_run(
        settings(), URL, {"first_name": "Paul", "email": "paul@dune.example"}, [],
        folder=tmp_path, prepare=serve,
        check=lambda page: seen.append(page.evaluate("window.chosen || null")))
    [a] = [a for a in result.answers if a.field.kind == "combobox"]
    assert seen == [chosen]
    if chosen:
        assert (a.value, a.source) == ("Consent", "consent")
        assert "a mandatory consent" in form_bot.report(result)
    else:
        assert a.note == form_bot.CONSENT_NOTE and a.value is None
