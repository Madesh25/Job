"""APPLY-06 (15 Dec, Egnyte on Jobvite; your OK of 16 Dec): the form starts with "Location of
Residence and Language" and a Next button, and /dryrun stopped there. A form on several pages
is now filled page by page: the bot presses Next (never a Submit button) and stops at the page
with the Submit button."""

from test_form_bot import VALUES, _serve, browser, settings

from jobengine.apply import form_bot
from jobengine.apply.form_bot import Field

WATCH = """<script>
window.sent = false;
document.addEventListener('submit', e => { window.sent = true; e.preventDefault(); }, true);
</script>"""

JOBVITE = f"""<!doctype html><html><head><title>Apply</title></head><body>{WATCH}
<div id="step1"><h2>Location of Residence and Language:</h2>
<label for="res">Location of Residence</label>
<select id="res"><option></option><option>Poland</option><option>India</option></select>
<label for="lang">Language</label>
<select id="lang"><option></option><option>English</option><option>Polski</option></select>
<button type="button" id="go">Next</button></div>
<form id="step2" style="display:none">
<label for="fn">First Name*</label><input id="fn" name="first_name" required>
<label for="em">Email*</label><input id="em" name="email" type="email" required>
<button type="submit">Submit Application</button></form>
<script>
document.getElementById('go').addEventListener('click', () => {{
  document.getElementById('step1').style.display = 'none';
  document.getElementById('step2').style.display = 'block'; }});
</script></body></html>"""


def values(**more):
    return {**VALUES, "city": "Chennai, India", **more}


def run(tmp_path, monkeypatch, html, check=None):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 200)
    monkeypatch.setattr(form_bot, "READ_MORE", 0)
    return form_bot.dry_run(settings(), "https://jobs.example.com/apply", values(), [],
                            folder=tmp_path, prepare=_serve(html), check=check)


@browser
def test_the_jobvite_first_step_is_answered_and_the_form_filled(tmp_path, monkeypatch):
    seen = {}

    def check(page):
        seen.update(page.evaluate("() => ({fn: fn.value, sent: window.sent})"))

    result = run(tmp_path, monkeypatch, JOBVITE, check)
    assert not result.stopped, result.stopped
    got = {a.field.label: a.value for a in result.answers}
    assert got["Location of Residence"] == "India"
    assert got["Language"] == "English"
    assert got["First Name*"] == "Madeshwaran"
    assert seen == {"fn": "Madeshwaran", "sent": False}


TWO_PAGES = f"""<!doctype html><html><head><title>Apply</title></head><body>{WATCH}<form>
<div id="p1"><label for="fn">First Name*</label><input id="fn" name="first_name" required>
<label for="em">Email*</label><input id="em" name="email" type="email" required>
<button type="button" id="go">Continue</button></div>
<div id="p2" style="display:none"><label for="np">Notice period</label><input id="np">
<button type="submit">Submit application</button></div></form>
<script>
document.getElementById('go').addEventListener('click', () => {{
  document.getElementById('p1').style.display = 'none';
  document.getElementById('p2').style.display = 'block'; }});
</script></body></html>"""


@browser
def test_a_form_on_two_pages_is_filled_to_the_submit_page(tmp_path, monkeypatch):
    seen = {}

    def check(page):
        seen.update(page.evaluate("() => ({np: np.value, sent: window.sent})"))

    result = run(tmp_path, monkeypatch, TWO_PAGES, check)
    assert not result.stopped, result.stopped
    assert [a.field.label for a in result.answers] == ["First Name*", "Email*",
                                                      "Notice period"]
    assert seen == {"np": "90 days", "sent": False}


NEEDS_POST = f"""<!doctype html><html><head><title>Apply</title></head><body>{WATCH}
<label for="res">Country of residence</label>
<select id="res"><option></option><option>India</option></select>
<button type="button" id="go">Next</button>
<script>
document.getElementById('go').addEventListener('click', () => {{
  fetch('/apply/step', {{method: 'POST', body: 'res=India'}})
    .then(() => {{ document.body.innerHTML = '<label for=fn>First Name</label><input id=fn>'; }})
    .catch(() => {{}}); }});
</script></body></html>"""


@browser
def test_a_next_that_must_send_stops_with_a_plain_reason(tmp_path, monkeypatch):
    result = run(tmp_path, monkeypatch, NEEDS_POST)
    assert result.stopped == form_bot.NOT_MOVED
    assert any(b.startswith("POST https://jobs.example.com/apply/step") for b in result.blocked)


BOTH = f"""<!doctype html><html><head><title>Apply</title></head><body>{WATCH}<form>
<label for="fn">First Name*</label><input id="fn" name="first_name" required>
<label for="em">Email*</label><input id="em" name="email" type="email" required>
<button type="button" id="go" onclick="window.pressed = true">Next</button>
<button type="submit">Submit</button></form></body></html>"""


@browser
def test_nothing_is_pressed_on_a_page_with_a_submit_button(tmp_path, monkeypatch):
    seen = {}

    def check(page):
        seen.update(page.evaluate("() => ({pressed: !!window.pressed, sent: window.sent})"))

    result = run(tmp_path, monkeypatch, BOTH, check)
    assert not result.stopped
    assert seen == {"pressed": False, "sent": False}


SAVE_AND_SUBMIT = f"""<!doctype html><html><head><title>Apply</title></head><body>{WATCH}
<label for="res">Country of residence</label>
<select id="res"><option></option><option>India</option></select>
<button type="button" onclick="window.pressed = true">Continue and submit</button>
</body></html>"""


@browser
def test_a_button_that_also_submits_is_never_pressed(tmp_path, monkeypatch):
    seen = {}

    def check(page):
        seen["pressed"] = page.evaluate("() => !!window.pressed")

    result = run(tmp_path, monkeypatch, SAVE_AND_SUBMIT, check)
    # The residence choice is made (a choice, not a press); nothing loads, so it stops there.
    assert result.stopped == form_bot.NOT_LOADED
    assert seen == {} or seen == {"pressed": False}


def test_residence_and_language_answers():
    v = values()
    assert form_bot.step_answer(Field("0", "select", "Location of Residence",
                                      ("Poland", "India")), v) == "India"
    assert form_bot.step_answer(Field("0", "select", "Location of Residence and Language:",
                                      ("English", "Polski")), v) == "English"
    assert form_bot.step_answer(Field("0", "text", "Preferred language"), v) == "English"
    assert form_bot.step_answer(Field("0", "select", "English level", ("B2", "C1")), v) is None
    assert form_bot.step_answer(Field("0", "text", "Why us?"), v) is None


@browser
def test_a_form_on_several_pages_is_never_auto_submitted(tmp_path, monkeypatch):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 200)
    monkeypatch.setattr(form_bot, "READ_MORE", 0)
    called = []
    result = form_bot.dry_run(settings(), "https://jobs.example.com/apply", values(), [],
                              folder=tmp_path, prepare=_serve(TWO_PAGES),
                              finish=lambda page, res, sending: called.append(True))
    assert called == []
    assert result.submitted == ("not submitted: a form on several pages: the bot fills it, "
                                "you check it and press Submit")
