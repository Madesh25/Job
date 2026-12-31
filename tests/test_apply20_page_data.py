"""APPLY-20 part B, the rule (31 Dec, Egnyte on Jobvite): two upload boxes named only 'File', in
closed menus on the page body. Jobvite's own directive jvAddAttachment knows which is which: its
scope holds `attachmentLabel` and `config`. A small stand-in for AngularJS gives the same calls."""

import json

import pytest
from test_form_bot import VALUES, _serve, browser
from test_telegram_bot import settings

from jobengine.apply import form_bot
from jobengine.apply.form_bot import report


def page(*scopes, angular=True):
    """Jobvite's form with one upload box per scope (what the page's own data says)."""
    boxes = "".join(
        f'<div class="jv-add-attachment" style="display:none"><div class="jv-add-attachment-item">'
        f'<input id="file-input-{n}" type="file" aria-label="File"></div></div>'
        for n in range(len(scopes)))
    script = """<script>
      const scopes = SCOPES;
      window.angular = {element: el => ({
        isolateScope: () => undefined,
        scope: () => { const own = scopes[Number(el.id.split('-').pop())];
          return own === null ? undefined :
            {$parent: {other: 'Resume', $parent: Object.assign({}, own, {$parent: null})}}; }})};
      </script>""".replace("SCOPES", json.dumps(scopes)) if angular else ""
    return (f'<html><body>{script}<form><label for="fn">First name</label><input id="fn">'
            '<h2 id="jv-resume-header">Add Resume*</h2><button type="button">Add Cover Letter'
            f"</button></form>{boxes}</body></html>")


def run(tmp_path, monkeypatch, html):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 100)
    seen = {}
    result = form_bot.dry_run(
        settings(), "https://jobs.example.com/apply", VALUES, [], folder=tmp_path,
        prepare=_serve(html), resume=("Madeshwaran_DevOps.pdf", b"%PDF-1.4 x"),
        check=lambda p: seen.update(p.evaluate("""() => Object.fromEntries(
          [...document.querySelectorAll('input[type=file]')].map(e => [e.id, e.files.length]))""")))
    return result, seen


COVER, RESUME = {"attachmentLabel": "Cover Letter"}, {"attachmentLabel": "Resume"}


@browser
@pytest.mark.parametrize("first, second, at", [
    (RESUME, COVER, 0), (COVER, RESUME, 1),  # the number of the box says nothing
    ({"config": {"type": "coverLetter"}}, {"config": {"name": "resumeFile", "max": 5}}, 1),
    ({"config": "cv"}, {}, 0)])
def test_the_box_the_page_calls_resume_gets_the_pdf(tmp_path, monkeypatch, first, second, at):
    result, files = run(tmp_path, monkeypatch, page(first, second))
    assert files == {"file-input-0": int(at == 0), "file-input-1": int(at == 1)}
    named = [a for a in result.answers if a.source == "resume"]
    assert [a.field.label for a in named] == ["Resume (named by the page's own data)"]
    assert "page data {" in report(result) and "page data" not in report(result, short=True)


@browser
@pytest.mark.parametrize("scopes, angular", [
    ([{}, {}], True), ([None, None], True), ([{}, {}], False),  # nothing, or no data at all
    ([{"attachmentLabel": "File"}, {"attachmentLabel": "Attachment"}], True),
    ([{"attachmentLabel": "Resume or cover letter"}, {}], True),  # both words: not sure
    ([COVER, {}], True)])  # the other one is not the resume because this one is the letter
def test_no_name_no_resume(tmp_path, monkeypatch, scopes, angular):
    result, files = run(tmp_path, monkeypatch, page(*scopes, angular=angular))
    assert set(files.values()) == {0}
    assert not any(a.source == "resume" for a in result.answers)
    assert ("page data {none}" in report(result)) is (angular and scopes[-1] in ({}, None))


@browser
def test_the_report_shows_only_these_values_and_never_a_secret(tmp_path, monkeypatch):
    scope = {"attachmentLabel": "Resume", "token": "abc123",
             "config": {"type": "resume", "uploadUrl": "https://x.example/?key=zzz"}}
    result, _files = run(tmp_path, monkeypatch, page(scope))
    text = report(result)
    assert 'attachmentLabel="Resume" config.type="resume"' in text
    assert "abc123" not in text and "zzz" not in text
