"""APPLY-06 retest (16 Dec, 12:50 IST, Egnyte on Jobvite): the first page ("Data Consent") has
no Next button, only one dropdown, "Location of Residence and Language:", with the choices
"US / UK / India" and "Poland", and a Back link. Choosing one loads the whole form on the same
page. The bot now chooses the choice that names your country, waits for the form and fills it
up to "Send Application", which it never presses."""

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
<form id="form" style="display:none">
<label for="fn">First Name*</label><input id="fn" name="first_name" required>
<label for="ln">Last Name*</label><input id="ln" name="last_name" required>
<label for="em">Email Address*</label><input id="em" name="email" type="email" required>
<button type="submit">Send Application</button></form></body></html>"""


def run(tmp_path, monkeypatch, html, check=None):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 200)
    monkeypatch.setattr(form_bot, "READ_MORE", 0)
    return form_bot.dry_run(settings(), "https://jobs.example.com/apply",
                            {**VALUES, "city": "Chennai, India"}, [], folder=tmp_path,
                            prepare=_serve(html), check=check)


@browser
def test_the_residence_choice_loads_the_form_and_it_is_filled(tmp_path, monkeypatch):
    seen = {}

    def check(page):
        seen.update(page.evaluate(
            "() => ({fn: fn.value, sent: window.sent, changes: window.changes})"))

    result = run(tmp_path, monkeypatch, jobvite(["US / UK / India", "Poland"]), check)
    assert not result.stopped, result.stopped
    got = {a.field.label: a.value for a in result.answers}
    assert got["Location of Residence and Language:"] == "US / UK / India"
    assert got["First Name*"] == "Madeshwaran"
    assert [a.field.label for a in result.answers].count(
        "Location of Residence and Language:") == 1
    assert seen == {"fn": "Madeshwaran", "sent": False, "changes": 1}  # chosen once


@browser
def test_no_choice_for_your_country_stops_with_a_plain_reason(tmp_path, monkeypatch):
    result = run(tmp_path, monkeypatch, jobvite(["Poland", "Germany"]))
    assert result.stopped == form_bot.NO_RESIDENCE


@browser
def test_a_choice_that_must_send_stops_with_a_plain_reason(tmp_path, monkeypatch):
    result = run(tmp_path, monkeypatch, jobvite(["US / UK / India", "Poland"], load="post"))
    assert result.stopped == form_bot.NOT_LOADED
    assert any(b.startswith("POST https://jobs.example.com/apply/consent")
               for b in result.blocked)


def test_the_choice_that_names_your_country():
    v = {"city": "Chennai, India"}
    field = Field("0", "select", "Location of Residence and Language:",
                  ("Select", "US / UK / India", "Poland"))
    assert form_bot.step_answer(field, v) == "US / UK / India"
    both = Field("0", "select", "Country of residence", ("India", "British Indian Ocean"))
    assert form_bot.step_answer(both, v) == "India"
    assert form_bot.residence_step([field])
    assert not form_bot.residence_step([Field("1", "text", "First Name")])
