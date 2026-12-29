"""APPLY-15 (21 Dec 19:48 IST, PSI Polska on JustJoin IT): the queue said "Apply by hand: no
application form", but the job page's "Apply" button opens JustJoin IT's own form dialog.
Your decision (19:55 IST): fill it; send it only through the auto-submit gate, then ticking the
Rocket ID box (never the marketing box)."""

import pytest
from test_form_bot import VALUES, browser
from test_telegram_bot import settings

from jobengine.apply import form_bot, form_submit
from jobengine.apply.form_bot import Answer, Field

URL = "https://justjoin.it/job-offer/psi-polska-sp-z-o-o--site-reliability-engineer-poznan-devops"

PAGE = """<!doctype html><html><head><title>Site Reliability Engineer</title></head><body>
<script>window.sent = false; window.marketing = false;</script>
<div id="cookies"><button onclick="this.parentNode.remove(); window.declined = true">Decline
all</button><button onclick="window.accepted = true">Accept all</button></div>
<h1>Site Reliability Engineer</h1><p>GCP, Terraform, Kubernetes.</p>
<button id="open" onclick="document.getElementById('dlg').style.display = 'block'">Apply</button>
<div id="dlg" role="dialog" style="display:none">
<label for="nm">First and last name*</label><input id="nm" name="name" required>
<label for="em">Email*</label><input id="em" name="email" type="email" required>
<label for="doc">Add document</label><input id="doc" type="file" accept=".pdf">
<button type="button" id="addmsg" onclick="document.getElementById('msgbox').style.display =
'block'; this.remove()">Attach a message for the employer</button>
<div id="msgbox" style="display:none"><label for="msg">Message for the employer</label>
<textarea id="msg"></textarea></div>
<label><input type="checkbox" id="rid"> I'm creating a Rocket ID profile and I accept the
Terms of Service and Privacy Policy</label>
<label><input type="checkbox" id="mk" onchange="window.marketing = this.checked"> I agree to
receive marketing communications</label>
<button type="button" onclick="window.sent = true">Apply</button>
</div></body></html>"""


def serve(context):
    context.route(URL, lambda route: route.fulfill(status=200, body=PAGE,
                                                   content_type="text/html"))


@browser
def test_the_justjoin_form_is_opened_and_filled_never_sent(tmp_path, monkeypatch):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 200)
    seen = {}

    def check(page):
        seen.update(page.evaluate("""() => ({nm: nm.value, sent: window.sent,
          msg: msg.value, marketing: window.marketing, rid: rid.checked,
          declined: !!window.declined,
          accepted: !!window.accepted})"""))

    values = {**VALUES, "full_name": "Madeshwaran Example", "cover_letter": "Dear team, ..."}
    result = form_bot.dry_run(settings(), URL, values, [], folder=tmp_path, prepare=serve,
                              check=check, resume=("Madeshwaran_DevOps.pdf", b"%PDF-1.4 x"))
    assert not result.stopped, result.stopped
    got = {a.field.label: a for a in result.answers}
    assert got["First and last name*"].value == "Madeshwaran Example"
    assert got["Add document"].source == "resume"
    # APPLY-15 retest (21 Dec 21:03 IST): the box shows only after "Attach a message ..."
    assert got["Message for the employer"].value == "Dear team, ..."
    assert result.first_step == ["JustJoin IT: cookies declined, opened, message switch pressed, "
                                 "message box shown"]
    assert seen == {"nm": "Madeshwaran Example", "msg": "Dear team, ...", "sent": False,
                    "marketing": False,
                    "rid": False, "declined": True, "accepted": False}
    assert form_bot.JUSTJOIN_NOTE in form_bot.report(result)


def test_the_rocket_id_box_is_ticked_only_at_send_never_marketing():
    rocket = Answer(Field("r", "checkbox", "I'm creating a Rocket ID profile and I accept the "
                          "Terms of Service and Privacy Policy"), note="a consent box")
    marketing = Answer(Field("m", "checkbox", "I agree to receive marketing communications"))
    assert form_submit.privacy_box(rocket, allowed=False)
    assert not form_submit.privacy_box(marketing, allowed=True)


def test_first_and_last_name_is_one_box():
    field = Field("n", "text", "First and last name*")
    got = form_bot.plan([field], {"full_name": "A B", "first_name": "A", "last_name": "B"}, [])
    assert got[0].value == "A B"


# APPLY-15 third retest (21 Dec 22:32 IST, PSI): the real page's "Attach a message for the
# employer" is a switch (a label around a hidden input), the cookie window sits in a shadow
# root as a dialog with its own switches, and it shows only after a moment.
SWITCH_PAGE = """<!doctype html><html><head><title>Site Reliability Engineer</title></head><body>
<script>window.sent = false; window.marketing = false;
setTimeout(() => {
  const host = document.createElement('div'); host.id = 'cmp';
  document.body.appendChild(host);
  const root = host.attachShadow({mode: 'open'});
  root.innerHTML = '<div role="dialog">This website uses cookies' +
    '<label><input type="checkbox" checked> Statistics</label>' +
    '<button id="no">Decline all</button><button id="yes">Accept all</button></div>';
  root.getElementById('no').onclick = () => { host.remove(); window.declined = true; };
  root.getElementById('yes').onclick = () => { window.accepted = true; };
}, 50);</script>
<h1>Site Reliability Engineer</h1>
<button id="open" onclick="setTimeout(() => {
  document.getElementById('dlg').style.display = 'block'}, 300); window.opens =
  (window.opens || 0) + 1">Apply</button>
<div id="dlg" role="dialog" style="display:none">
<label for="nm">First and last name*</label><input id="nm" name="name" required>
<label for="em">Email*</label><input id="em" name="email" type="email" required>
<label for="doc">Add document</label><input id="doc" type="file" accept=".pdf">
<label><span><input type="checkbox" id="sw" style="opacity:0;position:absolute"
onchange="document.getElementById('msgbox').style.display = this.checked ? 'block' : 'none'">
</span><span>Attach a message for the employer</span></label>
<div id="msgbox" style="display:none"><label for="msg">Message for the employer</label>
<textarea id="msg"></textarea></div>
<label><input type="checkbox" id="mk" onchange="window.marketing = this.checked"> I agree to
receive marketing communications</label>
<button type="button" onclick="window.sent = true">Apply</button>
</div></body></html>"""


@browser
def test_the_message_switch_and_a_late_cookie_window(tmp_path, monkeypatch):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 400)
    seen = {}

    def serve_switch(context):
        context.route(URL, lambda route: route.fulfill(status=200, body=SWITCH_PAGE,
                                                       content_type="text/html"))

    def check(page):
        seen.update(page.evaluate("""() => ({msg: msg.value, sw: sw.checked,
          sent: window.sent, marketing: window.marketing, declined: !!window.declined,
          accepted: !!window.accepted, opens: window.opens || 0,
          cookies: !!document.getElementById('cmp')})"""))

    values = {**VALUES, "full_name": "Madeshwaran Example", "cover_letter": "Dear team, ..."}
    result = form_bot.dry_run(settings(), URL, values, [], folder=tmp_path,
                              prepare=serve_switch, check=check,
                              resume=("Madeshwaran_DevOps.pdf", b"%PDF-1.4 x"))
    assert not result.stopped, result.stopped
    got = {a.field.label: a for a in result.answers}
    assert got["Message for the employer"].value == "Dear team, ..."
    assert result.first_step == ["JustJoin IT: cookies declined, opened, message switch pressed, "
                                 "message box shown"]
    assert seen == {"msg": "Dear team, ...", "sw": True, "sent": False, "marketing": False,
                    "declined": True, "accepted": False, "opens": 1, "cookies": False}



# APPLY-15 fourth retest (22 Dec 00:01 IST, PSI): the first step said "message box shown"
# while the switch stayed off and no box showed. A label whose press does nothing (the real
# page's knob is a styled span): its own input is pressed; when nothing opens, it says so.
def stubborn(input_works):
    knob = ('onchange="document.getElementById(\'msgbox\').style.display = '
            'this.checked ? \'block\' : \'none\'"') if input_works else ""
    return PAGE.replace(
        '<button type="button" id="addmsg" onclick="document.getElementById(\'msgbox\').style.'
        'display =\n\'block\'; this.remove()">Attach a message for the employer</button>',
        f'<label for="sw" onclick="event.preventDefault()">Attach a message for the employer'
        f'</label><input type="checkbox" id="sw" {knob}>')


@browser
@pytest.mark.parametrize("input_works", [True, False])
def test_the_report_says_what_the_switch_really_did(tmp_path, monkeypatch, input_works):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 200)
    page = stubborn(input_works)
    assert page != PAGE

    def serve_it(context):
        context.route(URL, lambda route: route.fulfill(status=200, body=page,
                                                       content_type="text/html"))

    values = {**VALUES, "full_name": "Madeshwaran Example", "cover_letter": "Dear team, ..."}
    result = form_bot.dry_run(settings(), URL, values, [], folder=tmp_path, prepare=serve_it,
                              resume=("Madeshwaran_DevOps.pdf", b"%PDF-1.4 x"))
    got = {a.field.label: a for a in result.answers}
    if input_works:
        assert got["Message for the employer"].value == "Dear team, ..."
        assert result.first_step == ["JustJoin IT: cookies declined, opened, message switch "
                                     "pressed, message switch pressed again, message box shown"]
    else:
        assert "Message for the employer" not in got
        assert result.first_step[0].endswith(("message switch did not open",
                                              "message switch on, no message box"))
        assert "message box shown" not in result.first_step[0]


# APPLY-20 part C (your yes, 29 Dec, PSI): the switch ignores presses made by a page script; only a
# real mouse click (isTrusted) moves it.
def trusted_only(knob):
    act = ("if (event.isTrusted) { document.getElementById('msgbox').style.display = 'block'; "
           "window.clicks = (window.clicks || 0) + 1; }")
    row = (f'<div class="row"><span class="MuiSwitch-root" style="display:inline-block;width:40px;'
           f'height:20px" onclick="{act}"></span><p>Attach a message for the employer</p></div>'
           if knob else
           f'<div role="switch" onclick="{act}">Attach a message for the employer</div>')
    return PAGE.replace(
        '<button type="button" id="addmsg" onclick="document.getElementById(\'msgbox\').style.'
        'display =\n\'block\'; this.remove()">Attach a message for the employer</button>', row)


@browser
def test_a_switch_that_wants_a_real_mouse_click(tmp_path, monkeypatch):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 200)
    page, seen = trusted_only(False), {}
    assert page != PAGE

    def serve_it(context):
        context.route(URL, lambda route: route.fulfill(status=200, body=page,
                                                       content_type="text/html"))

    values = {**VALUES, "full_name": "Madeshwaran Example", "cover_letter": "Dear team, ..."}
    result = form_bot.dry_run(
        settings(), URL, values, [], folder=tmp_path, prepare=serve_it,
        check=lambda p: seen.update(p.evaluate(
            "() => ({clicks: window.clicks, sent: window.sent, marketing: window.marketing, "
            "rid: rid.checked})")),
        resume=("Madeshwaran_DevOps.pdf", b"%PDF-1.4 x"))
    got = {a.field.label: a for a in result.answers}
    assert got["Message for the employer"].value == "Dear team, ..."
    assert result.first_step == ["JustJoin IT: cookies declined, opened, message switch pressed, "
                                 "message switch clicked with the mouse, message box shown"]
    assert seen == {"clicks": 1, "sent": False, "marketing": False, "rid": False}


@browser
@pytest.mark.parametrize("html, found", [
    (trusted_only(True), "knob"), (trusted_only(False), "knob"),
    (trusted_only(False).replace('role="switch"', 'role="switch" aria-checked="true"'), ""),  # on
    (PAGE, "words"),  # a plain button with the words
    (PAGE.replace("Attach a message for the employer", "Send a message"), ""),
    (PAGE.replace('id="msgbox" style="display:none"', 'id="msgbox"'), "")])  # open already
def test_only_the_message_switch_is_marked(html, found):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = form_bot._launch(p)
        page = b.new_page()
        page.route("**/*", lambda route: route.fulfill(status=200, body=html,
                                                       content_type="text/html"))
        page.goto(URL)
        assert page.evaluate(form_bot.SWITCH_JS) == ""  # the dialog is closed
        page.evaluate("() => { document.getElementById('dlg').style.display = 'block'; }")
        assert page.evaluate(form_bot.SWITCH_JS) == found
        assert page.locator("[data-je-switch]").count() == bool(found)
        assert page.evaluate("() => !window.clicks && !window.sent")  # marked, not pressed
        b.close()
