"""APPLY-23 A (29 Dec, MORO on Workable): a cookie window with a dark layer caught every click,
so required choice questions stayed empty. It is declined before the form is filled."""

import pytest
from test_form_bot import browser
from test_telegram_bot import settings

from jobengine.apply import form_bot

URL = "https://jobs.example.com/apply/1"
VALUES = {"first_name": "Paul", "last_name": "Atreides", "email": "paul@dune.example",
          "sponsorship_needed": "Yes"}
FORM = """<form onsubmit="window.sent = true; return false">
<label for="f">First name *</label><input id="f" name="firstname" required>
<label for="e">Email *</label><input id="e" type="email" required>
<fieldset><legend>Will you need visa sponsorship? *</legend>
<label><input type="radio" name="v" value="y" required style="opacity:0;position:absolute">
<span>Yes</span></label>
<label><input type="radio" name="v" value="n" style="opacity:0;position:absolute">
<span>No</span></label></fieldset>
<button type="submit">Submit application</button></form>"""


def window(buttons, shadow=False):
    box = ('<div id="layer" style="position:fixed;inset:0;background:rgba(0,0,0,.8);z-index:9">'
           '<div role="dialog" style="background:#fff;margin:200px auto;width:400px">'
           f'<p>We use cookies on this site.</p>{buttons}</div></div>')
    if not shadow:
        return box
    return ("<div id=host></div><script>document.getElementById('host').attachShadow("
            f"{{mode:'open'}}).innerHTML = {box!r};</script>")


ACCEPT = '<button onclick="window.accepted = true">Accept all</button>'
SETTINGS = '<button onclick="window.settings = true">Cookies settings</button>'
DECLINE = ("<button onclick=\"window.declined = true; this.closest('#layer').remove()\">"
           "{}</button>")


def run(tmp_path, monkeypatch, body):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 50)
    seen = {}

    def serve(context):
        context.route(URL, lambda route: route.fulfill(
            status=200, content_type="text/html; charset=utf-8",
            body=f"<!doctype html><html><head><title>Apply</title></head><body>{body}</body>"))

    def check(page):
        seen.update(page.evaluate("""() => ({yes: document.querySelector('[value=y]').checked,
          declined: !!window.declined, accepted: !!window.accepted, sent: !!window.sent,
          settings: !!window.settings, left: !!window.left})"""))

    result = form_bot.dry_run(settings(), URL, VALUES, [], folder=tmp_path, prepare=serve,
                              check=check)
    return result, seen


@browser
@pytest.mark.parametrize("word, shadow", [("Decline all", False), ("Reject all cookies", False),
                                          ("Odrzuć wszystkie", True), ("Alles weigeren", False)])
def test_the_cookie_window_is_declined_and_the_choice_is_made(tmp_path, monkeypatch, word,
                                                              shadow):
    result, seen = run(tmp_path, monkeypatch,
                       window(ACCEPT + SETTINGS + DECLINE.format(word), shadow) + FORM)
    assert seen == {"yes": True, "declined": True, "accepted": False, "sent": False,
                    "settings": False, "left": False}
    assert result.first_step == ["cookies declined"]
    assert not any(a.note for a in result.answers)


@browser
def test_accept_is_never_pressed_and_the_report_says_it(tmp_path, monkeypatch):
    result, seen = run(tmp_path, monkeypatch, window(ACCEPT + SETTINGS) + FORM)
    assert not (seen["accepted"] or seen["settings"] or seen["declined"] or seen["sent"])
    assert "no Decline button" in form_bot.report(result)


@browser
def test_a_decline_that_is_not_about_cookies_is_left_alone(tmp_path, monkeypatch):
    other = ('<div><p>Job alerts</p><button onclick="window.left = true">Decline</button></div>'
             '<p>We use cookies.</p>')
    result, seen = run(tmp_path, monkeypatch, other + FORM)
    assert not seen["left"] and seen["yes"] and result.first_step == []
