"""APPLY-09 (16 Dec, /dryrun Patrianna on Ashby): "Current Location: no option matches
"Chennai, India"". The box lists countries only: typed "Chennai, India" it offers "India" and
"British Indian Ocean Territory", typed "Chennai" nothing. The bot wanted every word of the
answer in one option."""

import pytest
from test_form_bot import VALUES, _serve, browser, settings

from jobengine.apply import form_bot


@pytest.mark.parametrize("options,value,picked", [
    (["India", "British Indian Ocean Territory"], "Chennai, India", 0),
    (["British Indian Ocean Territory", "India"], "Chennai, India", 1),
    (["Chennai Central, Chennai", "Chennai, Tamil Nadu, India", "India"], "Chennai, India", 1),
    (["Poland", "Bulgaria"], "Chennai, India", None),
    (["Tamil Nadu", "Kerala"], "Chennai, Tamil Nadu, India", 0),  # the region, no country
    (["India", "India"], "Chennai, India", None),  # two the same: not guessed
    (["India", "Netherlands"], "India", 0),  # no commas: the same text, as before
])
def test_a_country_list_gets_the_country(options, value, picked):
    assert form_bot.choice(options, value) == picked


COUNTRIES = """<!doctype html><html><head><title>Apply</title></head><body><form>
<label for="fn">First Name*</label><input id="fn" name="first_name" required>
<div class="_fieldEntry_1"><label id="loc-l" for="loc">Current Location*</label>
<div><div id="loc-v"></div><input id="loc" role="combobox" aria-autocomplete="list"
  aria-labelledby="loc-l" aria-controls="loc-list" required></div>
<div role="listbox" id="loc-list"></div></div>
<button type="submit">Submit application</button></form>
<script>
/* Like Ashby's country box (16 Dec, Patrianna): an option shows when one typed word is in it. */
const input = document.getElementById('loc'), list = document.getElementById('loc-list');
const countries = ['India', 'British Indian Ocean Territory', 'Indonesia', 'Poland'];
input.addEventListener('input', () => {
  const words = input.value.toLowerCase().split(/[^a-z]+/).filter(Boolean);
  const shown = countries.filter(c => words.some(w => c.toLowerCase().includes(w)));
  list.innerHTML = shown.map((c, i) => `<div role="option" id="loc-o${i}">${c}</div>`).join('');
  for (const o of list.querySelectorAll('[role=option]')) {
    o.addEventListener('click', () => {
      document.getElementById('loc-v').textContent = o.textContent; list.innerHTML = ''; });
  }
});
</script></body></html>"""


@browser
def test_an_ashby_country_box_gets_india(tmp_path, monkeypatch):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 100)
    seen = {}

    def check(page):
        seen["loc"] = page.evaluate("() => document.getElementById('loc-v').textContent")

    values = {**VALUES, "city": "Chennai, India"}
    result = form_bot.dry_run(settings(), "https://jobs.example.com/apply", values, [],
                              folder=tmp_path, prepare=_serve(COUNTRIES), check=check)
    assert not result.stopped, result.stopped
    got = {a.field.label: a for a in result.answers}
    assert (got["Current Location*"].value, got["Current Location*"].note) == ("India", "")
    assert seen == {"loc": "India"}
