"""APPLY-31 (31 Dec, /dryrun of Isispace in prod): Recruitee's required consent box is clipped to
nothing, has no label, and names the drawn box in the next element. It stayed unticked."""

from datetime import date

import pytest
from test_form_bot import browser
from test_telegram_bot import settings

from jobengine.apply import form_bot, form_issues, form_review
from jobengine.apply import form_finder as ff
from jobengine.bot_state import FakeBotState

URL = "https://jobs.example.com/apply/1"
VALUES = {"first_name": "Paul", "email": "paul@dune.example"}
AGREE = "I agree that my data may be used for recruitment purposes"
CLIP = ("position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0);margin:-1px;"
        "padding:0;border:0")


def consent(n, text, required, square=True):
    """Recruitee's own markup: a script on the drawn element ticks the real box. The two do not
    lie on each other, so a mouse click on the place of the real one ticks nothing."""
    box = ('<div class="sq" style="width:18px;height:18px;border:1px solid"></div>'
           if square else "")
    return (f'<div style="position:relative"><input type="checkbox" style="{CLIP}" {required} '
            f'name="candidate.agreements.{n}.consent" '
            f'aria-labelledby="input-candidate.agreements.{n}.consent-radix-:r{n}:">'
            f'<div id="input-candidate.agreements.{n}.consent-radix-:r{n}:" '
            f'style="display:flex;gap:8px;margin:10px;padding-left:{0 if square else 24}px" '
            f'onclick="flip(event, {n})">{box}<span>{text} <a href="/privacy">privacy policy</a>'
            "</span></div></div>")


SCRIPT = """<script>window.clicks = [];
function flip(e, n) { if (e.target.closest('a')) { return; } clicks.push(n);
  const real = document.querySelector('[name="candidate.agreements.' + n + '.consent"]');
  real.checked = !real.checked; real.dispatchEvent(new Event('change', {bubbles: true})); }
</script>"""


def run(tmp_path, monkeypatch, *boxes):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 50)
    seen = {}

    def serve(context):
        context.route("https://jobs.example.com/**", lambda route: route.fulfill(
            status=200, content_type="text/html; charset=utf-8", body=(
                f"<!doctype html><html><head><title>Apply</title></head><body>{SCRIPT}<form>"
                '<label for="f">First name *</label><input id="f" required>'
                '<label for="e">Email *</label><input id="e" type="email" required>'
                f"{''.join(boxes)}<button type='submit'>Send</button></form></body></html>")))

    result = form_bot.dry_run(
        settings(), URL, VALUES, [], folder=tmp_path, prepare=serve,
        check=lambda page: seen.update(page.evaluate("""() => ({clicks: window.clicks,
          url: location.pathname,
          on: [...document.querySelectorAll('input:checked')].map(b => b.name)})""")))
    return result, seen


@browser
@pytest.mark.parametrize("square", [True, False])
def test_the_required_box_is_ticked_with_one_click(tmp_path, monkeypatch, square):
    result, seen = run(tmp_path, monkeypatch, consent(0, AGREE, "required", square))
    [box] = [a for a in result.answers if a.field.kind == "checkbox"]
    assert (box.note, box.source) == ("", "consent")
    assert seen == {"clicks": [0], "url": "/apply/1", "on": ["candidate.agreements.0.consent"]}


@browser
def test_an_optional_one_stays_unticked(tmp_path, monkeypatch):
    _result, seen = run(tmp_path, monkeypatch, consent(0, AGREE, "required"),
                        consent(1, "Keep me in the talent pool for future jobs", ""))
    assert seen["clicks"] == [0] and seen["on"] == ["candidate.agreements.0.consent"]


@browser
@pytest.mark.parametrize("named", [
    '<button type="button" id="b" onclick="clicks.push(9)">I agree *</button>',
    '<a id="b" href="/other">I agree *</a>',
    '<div id="b"><a href="/other" style="display:block">I agree *</a></div>'])
def test_a_link_or_a_button_is_never_pressed(tmp_path, monkeypatch, named):
    box = f'<div><input type="checkbox" style="{CLIP}" required aria-labelledby="b">{named}</div>'
    result, seen = run(tmp_path, monkeypatch, box)
    [answer] = [a for a in result.answers if a.field.kind == "checkbox"]
    assert answer.note and seen["clicks"] == [] and seen["url"] == "/apply/1"


# ---------------------------------------------------------------- the name of the form system

ISIS = "https://careers.dune.example/o/platform-engineer-2"


@pytest.mark.parametrize("url, site", [
    (f"{ISIS}/c/new", "Recruitee"), ("https://x.example/en/o/sre/c/new", "Recruitee"),
    ("https://x.example/jobs/7012345-sre/applications/new", "Teamtailor"),
    (ISIS, "careers.dune.example"), ("https://x.example/jobs/new", "x.example")])
def test_the_forms_own_address_names_the_system(url, site):
    assert form_review.site_key(url) == site
    assert form_issues._form(url) == (site if "." not in site else "Other", site)


def test_a_dry_run_counts_as_recruitee():
    assert form_review.counted_url(ISIS, f"{ISIS}/c/new") == f"{ISIS}/c/new"
    assert form_review.counted_url(ISIS, "") == ISIS
    assert form_review.counted_url(ISIS, "https://dune.example/apply") == ISIS
    greenhouse = "https://boards.greenhouse.io/dune/jobs/1"
    assert form_review.counted_url(greenhouse, f"{ISIS}/c/new") == greenhouse


def test_auto_submit_asks_for_the_approvals_of_that_system():
    state = FakeBotState()
    ff.save(state, {"p0": ff.Way(ff.AUTOPILOT, f"Recruitee {ff.ON_SITE}"),
                    "p1": ff.Way(ff.AUTOPILOT, "Greenhouse form"),
                    "p2": ff.Way(ff.BY_HAND, ff.UNTESTED)}, date(2026, 12, 31))
    marks = ff.marks(state)
    assert [ff.own_system(marks, p) for p in ("p0", "p1", "p2", "p3")] == ["Recruitee", "", "", ""]
