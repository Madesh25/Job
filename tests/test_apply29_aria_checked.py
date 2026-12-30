"""APPLY-29 (30 Dec, MORO on Workable): the YES / NO buttons keep the choice in aria-checked; the
hidden radio button inside never says so, and the bot reported "not filled"."""

import pytest
from test_form_bot import browser
from test_telegram_bot import settings

from jobengine.apply import form_bot

URL = "https://jobs.example.com/apply/1"
VALUES = {"first_name": "Paul", "email": "paul@dune.example", "sponsorship_needed": "Yes"}


def choice(name, question, options, on=""):
    """Workable's own HTML: a script moves aria-checked, `checked` of the input stays false."""
    boxes = "".join(
        f'<div role="radio" aria-checked="{str(o == on).lower()}" tabindex="0"><label>'
        f'<input type="radio" name="{name}" value="{o}" aria-hidden="true" '
        f'onclick="press(event)"><span>{o}</span></label></div>' for o in options)
    return (f'<fieldset role="radiogroup" aria-labelledby="{name}-q"><span id="{name}-q">{question}'
            f'</span>{boxes}</fieldset>')


CONSENT = ('<div role="checkbox" aria-checked="false"><label><input type="checkbox" id="c" '
           'required aria-hidden="true" onclick="flip(event)"><span>I agree to the privacy policy *'
           "</span>"
           "</label></div>")
SCRIPT = """<script>window.clicks = 0;
function press(e) { e.preventDefault(); clicks++;
  const box = e.target.closest('[role=radio]');
  box.closest('fieldset').querySelectorAll('[role=radio]').forEach(b =>
    b.setAttribute('aria-checked', String(b === box))); }
function flip(e) { e.preventDefault(); clicks++;
  const box = e.target.closest('[role=checkbox]');
  box.setAttribute('aria-checked', String(box.getAttribute('aria-checked') !== 'true')); }
</script>"""


def run(tmp_path, monkeypatch, body, saved=()):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 50)
    seen = {}

    def serve(context):
        context.route(URL, lambda route: route.fulfill(
            status=200, content_type="text/html; charset=utf-8", body=(
                f"<!doctype html><html><head><title>Apply</title></head><body>{SCRIPT}<form>"
                '<label for="f">First name *</label><input id="f" required>'
                f'<label for="e">Email *</label><input id="e" type="email" required>{body}'
                "</form></body></html>")))

    result = form_bot.dry_run(
        settings(), URL, VALUES, list(saved), folder=tmp_path, prepare=serve,
        check=lambda page: seen.update(page.evaluate("""() => ({clicks: window.clicks,
          on: [...document.querySelectorAll('[aria-checked=true]')].map(b => b.innerText.trim()),
          native: [...document.querySelectorAll('input:checked')].length})""")))
    return result, seen


ASK = "Will you now or in the future require visa sponsorship?"
HEAR = "How did you hear about this role?"
SAVED = [{"q": HEAR, "a": "LinkedIn"}]


@browser
@pytest.mark.parametrize("on", ["", "NO"])
def test_the_choice_is_read_from_aria_checked_with_one_click(tmp_path, monkeypatch, on):
    result, seen = run(tmp_path, monkeypatch, choice("v", ASK, ["YES", "NO"], on))
    [answer] = [a for a in result.answers if a.field.kind == "radio"]
    assert (answer.value, answer.note) == ("YES", "")
    assert seen == {"clicks": 1, "on": ["YES"], "native": 0}


@browser
def test_an_option_the_form_chose_itself_is_changed_to_your_answer(tmp_path, monkeypatch):
    result, seen = run(tmp_path, monkeypatch, choice(
        "h", HEAR, ["Friend", "LinkedIn", "Other"], on="Friend"), SAVED)
    assert seen["on"] == ["LinkedIn"] and seen["clicks"] == 1
    assert not any(a.note for a in result.answers)


@browser
def test_the_right_option_is_not_pressed_again(tmp_path, monkeypatch):
    _result, seen = run(tmp_path, monkeypatch, choice("h", HEAR, ["Friend", "LinkedIn"],
                                                      on="LinkedIn"), SAVED)
    assert seen["on"] == ["LinkedIn"] and seen["clicks"] == 0


@browser
def test_the_consent_box_is_ticked_once_not_on_and_off(tmp_path, monkeypatch):
    result, seen = run(tmp_path, monkeypatch, CONSENT)
    [box] = [a for a in result.answers if a.field.kind == "checkbox"]
    assert box.source == "consent" and not box.note
    assert seen["clicks"] == 1 and len(seen["on"]) == 1


@browser
def test_a_choice_that_does_not_stay_is_said(tmp_path, monkeypatch):
    dead = choice("v", ASK, ["YES", "NO"]).replace('onclick="press(event)"',
                                                   'onclick="event.preventDefault()"')
    result, seen = run(tmp_path, monkeypatch, dead)
    [answer] = [a for a in result.answers if a.field.kind == "radio"]
    assert answer.note == form_bot.FILL_FAILED and seen["on"] == []


@browser
def test_a_normal_radio_button_works_as_before(tmp_path, monkeypatch):
    body = (f"<fieldset><legend>{ASK} *</legend>"
            '<label><input type="radio" name="v" value="y" required>Yes</label>'
            '<label><input type="radio" name="v" value="n">No</label></fieldset>')
    result, seen = run(tmp_path, monkeypatch, body)
    assert not any(a.note for a in result.answers) and seen["native"] == 1
