"""APPLY-06 retest (16 Dec, 12:50 IST, Egnyte on Jobvite): the first page ("Data Consent") has
no Next button, only one dropdown, "Location of Residence and Language:", with the choices
"US / UK / India" and "Poland", and a Back link. Choosing one loads the whole form on the same
page. The bot now chooses the choice that names your country, waits for the form and fills it
up to "Send Application", which it never presses."""

import pytest
from test_form_bot import VALUES, _serve, browser, settings

from jobengine.apply import form_bot
from jobengine.apply.form_bot import Field

WATCH = """<script>
window.sent = false; window.changes = 0;
document.addEventListener('submit', e => { window.sent = true; e.preventDefault(); }, true);
</script>"""


def jobvite(choices, load="show"):
    options = "".join(f"<option>{c}</option>" for c in choices)
    loads = {
        "show": "document.getElementById('form').style.display = 'block';",
        # APPLY-06 third retest (21 Dec, Egnyte): the form shows about 4 s after the choice
        "late": "setTimeout(() => { document.getElementById('form').style.display = 'block'; }, "
                "2500);",
        # APPLY-06 fourth retest (21 Dec 21:00 IST, Egnyte): the choice shows a notice with
        # "I Accept"; the form loads only once it is accepted.
        "notice": "document.getElementById('notice').style.display = 'block';",
        "post": "fetch('/apply/consent', {method: 'POST', body: 'c=' + this.value})"
                ".then(() => { document.getElementById('form').style.display = 'block'; })"
                ".catch(() => {});",
    }[load]
    return f"""<!doctype html><html><head><title>Data Consent</title></head><body>{WATCH}
<a href="/back">Back</a>
<div class="jv-consent"><label for="jv-country-select">Location of Residence and
Language:</label>
<select id="jv-country-select" onchange="window.changes++; {loads}">
<option value="">Select</option>{options}</select></div>
<div id="notice" style="display:none"><p>Egnyte Poland processes your personal data ...</p>
<button type="button" onclick="window.accepted = (window.accepted || 0) + 1;
document.getElementById('notice').remove();
document.getElementById('form').style.display = 'block'">I Accept</button></div>
<form id="form" style="display:none">
<label for="fn">First Name*</label><input id="fn" name="first_name" required>
<label for="ln">Last Name*</label><input id="ln" name="last_name" required>
<label for="em">Email Address*</label><input id="em" name="email" type="email" required>
<button type="submit">Send Application</button></form></body></html>"""


def run(tmp_path, monkeypatch, html, check=None, country="Poland"):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 200)
    monkeypatch.setattr(form_bot, "READ_MORE", 0)
    monkeypatch.setattr(form_bot, "CHOICE_WAIT_MS", 5_000)
    return form_bot.dry_run(settings(), "https://jobs.example.com/apply",
                            {**VALUES, "city": "Chennai, India", "job_country": country}, [],
                            folder=tmp_path, prepare=_serve(html), check=check)


@browser
def test_the_residence_choice_loads_the_form_and_it_is_filled(tmp_path, monkeypatch):
    seen = {}

    def check(page):
        seen.update(page.evaluate(
            "() => ({fn: fn.value, sent: window.sent, changes: window.changes})"))

    result = run(tmp_path, monkeypatch, jobvite(["US / UK / India", "Poland"]), check)
    assert not result.stopped, result.stopped
    got = {a.field.label: a.value for a in result.answers}
    # APPLY-06 (your decision, 21 Dec): the job's own target country (Egnyte Poznan: Poland)
    assert got["Location of Residence and Language:"] == "Poland"
    assert got["First Name*"] == "Madeshwaran"
    assert [a.field.label for a in result.answers].count(
        "Location of Residence and Language:") == 1
    assert seen == {"fn": "Madeshwaran", "sent": False, "changes": 1}  # chosen once


@browser
def test_no_choice_for_the_jobs_country_stops_with_a_plain_reason(tmp_path, monkeypatch):
    result = run(tmp_path, monkeypatch, jobvite(["US / UK / India", "Poland"]),
                 country="Ireland")
    assert result.stopped == form_bot.NO_RESIDENCE
    assert run(tmp_path, monkeypatch, jobvite(["US / UK / India", "Germany"]),
               country="Germany").stopped == form_bot.NO_RESIDENCE  # not a target country


@browser
def test_a_choice_sent_to_another_address_stays_blocked(tmp_path, monkeypatch):
    # Only the page's own address (/apply) may get the one choice: /apply/consent is refused.
    result = run(tmp_path, monkeypatch, jobvite(["US / UK / India", "Poland"], load="post"))
    assert result.stopped == form_bot.NOT_LOADED and not result.sent_choice
    assert any(b.startswith("POST https://jobs.example.com/apply/consent")
               for b in result.blocked)
    # Third retest: the report says what the step chose and what the page asked for
    assert result.first_step[0] == "Location of Residence and Language: Poland"
    assert "POST https://jobs.example.com/apply/consent (blocked)" in result.first_step[-1]
    assert "First step: Location of Residence and Language: Poland" in form_bot.report(result)


@browser
def test_a_form_that_shows_seconds_after_the_choice_is_waited_for(tmp_path, monkeypatch):
    result = run(tmp_path, monkeypatch, jobvite(["US / UK / India", "Poland"], load="late"))
    assert not result.stopped, result.stopped
    got = {a.field.label: a.value for a in result.answers}
    assert got["First Name*"] == "Madeshwaran"
    assert result.first_step[-1] == "requests while choosing: none"


def test_the_choice_that_names_your_country():
    v = {"city": "Chennai, India"}
    field = Field("0", "select", "Location of Residence and Language:",
                  ("Select", "US / UK / India", "Poland"))
    assert form_bot.step_answer(field, v) == "US / UK / India"
    both = Field("0", "select", "Country of residence", ("India", "British Indian Ocean"))
    assert form_bot.step_answer(both, v) == "India"
    assert form_bot.residence_step([field])
    assert not form_bot.residence_step([Field("1", "text", "First Name")])


# APPLY-06 (your decision, 21 Dec): the one residence choice may be sent, nothing else.
class FakeRequest:
    def __init__(self, method, url, body=""):
        self.method, self.url, self.post_data, self.resource_type = method, url, body, "fetch"


class FakeRoute:
    def __init__(self, request):
        self.request, self.done = request, ""

    def continue_(self):
        self.done = "sent"

    def abort(self):
        self.done = "blocked"


def guarded(choice, *requests):
    blocked = []
    handle = form_bot._guard(settings(), blocked, form_bot.Sending(), choice)
    out = []
    for r in requests:
        route = FakeRoute(r)
        handle(route)
        out.append(route.done)
    return out, blocked


APPLY = "https://jobs.jobvite.com/egnyte/job/okF0Afwj/apply"


def test_only_one_choice_to_the_pages_own_address_is_sent():
    choice = form_bot.ChoicePass(url=APPLY, open=True,
                                 personal=form_bot.personal_words(VALUES))
    done, blocked = guarded(choice, FakeRequest("POST", APPLY + "?nl=0", "country=Poland"),
                            FakeRequest("POST", APPLY, "country=Poland"))
    assert done == ["sent", "blocked"] and choice.used.startswith("POST ")
    assert blocked == [f"POST {APPLY}"]


@pytest.mark.parametrize("url,body", [
    ("https://jobs.jobvite.com/egnyte/job/okF0Afwj/apply/submit", "country=Poland"),
    (APPLY, "email=me@example.com&country=Poland"),
    (APPLY, "first=Madeshwaran"),
    (APPLY, 'Content-Disposition: form-data; name="resume"; filename="cv.pdf"'),
    ("https://evil.example.com/apply", "country=Poland")])
def test_anything_else_stays_blocked(url, body):
    choice = form_bot.ChoicePass(url=APPLY, open=True,
                                 personal=form_bot.personal_words(VALUES))
    assert guarded(choice, FakeRequest("POST", url, body))[0] == ["blocked"]
    assert not choice.used


def test_a_closed_pass_lets_nothing_through():
    assert guarded(form_bot.ChoicePass(url=APPLY),
                   FakeRequest("POST", APPLY, "country=Poland"))[0] == ["blocked"]


def test_the_report_says_what_was_sent():
    result = form_bot.Result(url=APPLY, sent_choice="Poland")
    head = form_bot.report(result, "Egnyte").splitlines()[0]
    assert head == ('🧪 Dry run (Egnyte): the application was not sent (only the residence '
                    'choice "Poland", so the form could load).')


def test_on_the_residence_step_only_the_jobs_target_country():
    field = Field("0", "select", "Location of Residence and Language:",
                  ("Select", "US / UK / India", "Poland"))
    step = {"city": "Chennai, India", form_bot.RESIDENCE_STEP: "1"}
    assert form_bot.step_answer(field, {**step, "job_country": "Poland"}) == "Poland"
    assert form_bot.step_answer(field, {**step, "job_country": "Ireland"}) is None
    assert form_bot.step_answer(field, {**step, "job_country": "India"}) is None
    assert form_bot.step_answer(field, step) is None


@browser
def test_a_mandatory_notice_is_accepted_then_the_form_filled(tmp_path, monkeypatch):
    """Your rule APPLY-16: Egnyte's "I Accept" is mandatory (no form without it): pressed
    once, named in the report; the application itself is not sent."""
    seen = {}

    def check(page):
        seen.update(page.evaluate("() => ({accepted: window.accepted, sent: window.sent})"))

    result = run(tmp_path, monkeypatch, jobvite(["US / UK / India", "Poland"], load="notice"),
                 check)
    assert not result.stopped, result.stopped
    got = {a.field.label: a.value for a in result.answers}
    assert got["First Name*"] == "Madeshwaran"
    assert seen == {"accepted": 1, "sent": False}
    assert ('accepted the data-processing notice ("I Accept", required to open the form)'
            in result.first_step)


@browser
def test_no_accept_button_on_the_form_itself(tmp_path, monkeypatch):
    seen = {}

    def check(page):
        seen["accepted"] = page.evaluate("() => window.accepted || 0")

    result = run(tmp_path, monkeypatch, jobvite(["US / UK / India", "Poland"], load="late"),
                 check)
    assert not result.stopped and seen == {"accepted": 0}
