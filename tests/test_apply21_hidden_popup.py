"""APPLY-21 (your yes, 29 Dec): Picnic's form sits in a pop-up that stays hidden until "Apply
Directly" is pressed. A made-up page of the same shape, in a real browser."""

import pytest
from test_form_bot import browser
from test_telegram_bot import settings

from jobengine.apply import form_bot

URL = "https://jobs.example.com/job/1"
VALUES = {"first_name": "Paul", "last_name": "Atreides", "email": "paul@dune.example",
          "phone": "+353 1 000"}


def upload(name, ident):
    return (f'<div class="up"><label for="{ident}">Browse on your Device</label>'
            f'<input type="file" id="{ident}" style="opacity:0"><p>PDF or DOCX</p>'
            f'<fieldset aria-hidden="true"><legend style="visibility:hidden"><span>{name}</span>'
            "</legend></fieldset></div>")


FORM = ('<form id="job-application-submit" onsubmit="window.sent = true; return false">'
        '<label for="a">First Name *</label><input id="a" type="text" required>'
        '<label for="b">Last Name *</label><input id="b" type="text" required>'
        '<label for="c">Email *</label><input id="c" type="email" required>'
        + upload("Cover Letter", "u1") + upload("Resume/CV", "u2")
        + '<button type="submit" onclick="window.pressed = true">Apply now</button></form>')
OPENS = "document.getElementById('modal').style.visibility = 'visible'; window.opened = 1"


def popup(form, opener, outside=""):
    return (f"{outside}<h1>AI Platform Engineer</h1>{opener}"
            f'<div id="modal" aria-hidden="true" style="visibility:hidden">{form}</div>')


def button(words="Apply Directly", does=OPENS, tag="button type=button"):
    return f'<{tag} onclick="{does}">{words}</{tag.split()[0]}>'


def run(tmp_path, monkeypatch, body):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 50)
    monkeypatch.setattr(form_bot, "READ_MORE", 0)
    seen, asked = {}, []

    def serve(context):
        def answer(route):
            asked.append(route.request.url)
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=(
                "<!doctype html><html><head><title>Job</title></head><body onclick=''>"
                f"{body}</body></html>"))
        context.route("https://jobs.example.com/**", answer)
        context.expose_function("note", lambda what: seen.__setitem__(what, True))

    def check(page):
        seen.update(page.evaluate("""() => ({sent: !!window.sent, pressed: !!window.pressed,
          files: Object.fromEntries([...document.querySelectorAll('input[type=file]')]
            .map(i => [i.id, i.files.length]))})"""))

    result = form_bot.dry_run(settings(), URL, VALUES, [], folder=tmp_path, prepare=serve,
                              check=check, resume=("Resume_Dune.pdf", b"%PDF-1.4"))
    return result, seen, asked


@browser
def test_the_hidden_form_is_opened_and_filled_and_nothing_is_sent(tmp_path, monkeypatch):
    result, seen, asked = run(tmp_path, monkeypatch, popup(FORM, button()))
    assert result.stopped == ""
    assert result.first_step == ['pressed "Apply Directly" once, the hidden form opened']
    assert [a.value for a in result.answers[:3]] == ["Paul", "Atreides", "paul@dune.example"]
    assert seen == {"sent": False, "pressed": False, "files": {"u1": 0, "u2": 1}}
    labels = [a.field.label for a in result.answers if a.field.kind == "file"]
    assert labels == ["Cover Letter", "Resume/CV"] and asked == [URL]


PRESSED = "note('pressed')"
SECOND = ('<form><input type="text" name="first_name"><input type="email" name="email">'
          '<input type="file" name="cv"></form>')
NEWS = ('<form id="newsletter"><input type="text" name="name"><input type="email" name="email">'
        '<input type="text" name="city"><input type="text" name="topic"></form>')
SMALL = '<form><input type="text" name="name"><input type="email" name="email"></form>'
LOGIN = ('<form><input type="text" name="name"><input type="email" name="email">'
         '<input type="password"><input type="file"></form>')


@browser
@pytest.mark.parametrize("form, opener", [
    (NEWS, button(does=PRESSED)), (SMALL, button(does=PRESSED)), (LOGIN, button(does=PRESSED)),
    (FORM + SECOND, button(does=PRESSED)),  # which one is it?
    (FORM, button("Apply with LinkedIn", PRESSED)), (FORM, button("Easy apply", PRESSED)),
    (FORM, f"<form>{button(does=PRESSED)}</form>"),  # inside a form
    (FORM, f'<div role="dialog">{button(does=PRESSED)}</div>'),
    (FORM, f'<a href="/other">{button(does=PRESSED)}</a>')])
def test_no_other_button_is_pressed(tmp_path, monkeypatch, form, opener):
    result, seen, asked = run(tmp_path, monkeypatch, popup(form, opener))
    assert "pressed" not in seen and result.first_step == [] and result.stopped
    assert set(asked) <= {URL, "https://jobs.example.com/other"}


@browser
@pytest.mark.parametrize("does", ["window.opened = 1", "location.href = '/elsewhere'"])
def test_it_stops_when_the_form_does_not_open_or_the_page_changes(tmp_path, monkeypatch, does):
    result, _seen, _asked = run(tmp_path, monkeypatch, popup(FORM, button(does=does)))
    assert result.stopped and not form_bot.filled(result.answers)


@browser
def test_a_form_that_can_be_seen_needs_no_press(tmp_path, monkeypatch):
    result, seen, _asked = run(tmp_path, monkeypatch, button(does=PRESSED) + FORM)
    assert result.stopped == "" and "pressed" in seen and seen["pressed"] is False
    assert result.first_step == []
