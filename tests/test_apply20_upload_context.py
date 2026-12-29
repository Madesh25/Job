"""APPLY-20 part B (23 Dec, /dryrun Egnyte on Jobvite at 16:19): both uploads still named
'File' after two fixes (#601, #610), and the resume went in neither. Not a third guess: the
full report now shows what is around an upload named only by a button word, so the rule
can be written from what the page really holds. The resume never goes to an unnamed box."""

from test_form_bot import VALUES, _serve, browser
from test_telegram_bot import settings

from jobengine.apply import form_bot
from jobengine.apply.form_bot import Answer, Field, Result, report

UNNAMED = """<html><body><form>
<div class="jv-block" id="b1"><label for="fn">First name</label><input id="fn" type="text">
<div class="row"><div class="col"><label for="f1">File</label><input id="f1" type="file">
</div><span>Resume (PDF, max 5 MB)</span></div></div>
<div class="jv-block" id="b2"><div class="row"><div class="col"><label for="f2">File</label>
<input id="f2" type="file"></div><span>Cover letter (optional)</span></div></div>
</form></body></html>"""


@browser
def test_an_upload_named_only_file_shows_what_is_around_it(tmp_path, monkeypatch):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 100)
    result = form_bot.dry_run(settings(), "https://jobs.example.com/apply", VALUES, [],
                              folder=tmp_path, prepare=_serve(UNNAMED),
                              resume=("Madeshwaran_DevOps.pdf", b"%PDF-1.4 x"))
    files = [a for a in result.answers if a.field.kind == "file"]
    assert [a.field.label for a in files] == ["File", "File"]
    assert not any(a.source == "resume" for a in files)  # never in a box it cannot name
    first, second = (a.field.context for a in files)
    assert "Resume (PDF, max 5 MB)" in first and "div.row" in first and "div#b1.jv-block" in first
    assert "Cover letter (optional)" in second
    typed = next(a.value for a in result.answers if a.field.label == "First name")
    assert typed and typed not in first  # only words the page shows, never a typed value
    full = report(result)
    assert "🔎 Upload boxes named only by a button word" in full and "Resume (PDF" in full
    assert "🔎" not in report(result, short=True)


def test_a_named_upload_gets_no_context_line():
    named = Answer(Field("1", "file", "Resume/CV"), value="cv.pdf", source="resume")
    bare = Answer(Field("2", "file", "File", context='div.col "File" < div.row "File Cv"'),
                  note="a file: you attach it")
    text = report(Result(url="https://jobs.example.com/apply", answers=[named, bare]))
    assert text.count("\n- ") == 1 and '- File: div.col "File" < div.row "File Cv"' in text


# Egnyte's page as its report of 24 Dec describes it (Jobvite): the two buttons are in the form,
# their closed menus with the file boxes hang on the page body.
DETACHED = """<html><body><form>
<label for="fn">First name</label><input id="fn" type="text">
<h3>Resume</h3><button type="button" aria-controls="attachmentDropdown" data-kind="resume">Attach
Resume</button><h3>Cover Letter</h3><button type="button" id="cl">Attach Cover Letter</button>
<a href="https://jobs.example.com/x?token=abc">Resume tips</a><button type="button">Next</button>
</form>
<div id="attachmentDropdown" class="jv-add-attachment" style="display:none">
<div class="jv-add-attachment-item"><label for="f1">File</label>
<input id="f1" name="file" accept=".pdf,.doc" ng-model="resume.file" type="file"></div></div>
<div class="jv-add-attachment" style="display:none"><div class="jv-add-attachment-item">
<label for="f2">File</label><input id="f2" name="file" type="file"></div></div>
</body></html>"""


@browser
def test_the_report_shows_the_boxes_own_attributes_and_the_buttons_in_page_order(
        tmp_path, monkeypatch):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 100)
    result = form_bot.dry_run(settings(), "https://jobs.example.com/apply", VALUES, [],
                              folder=tmp_path, prepare=_serve(DETACHED),
                              resume=("Madeshwaran_DevOps.pdf", b"%PDF-1.4 x"))
    files = [a for a in result.answers if a.field.kind == "file"]
    assert len(files) == 2 and not any(a.source == "resume" for a in files)
    first, second = (a.field.context for a in files)
    assert first.startswith('{id="f1" name="file" accept=".pdf,.doc" ng-model="resume.file"} in ')
    order = first.split("in the order of the page: ")[1]
    assert order == ('h3 "Resume" > button "Attach Resume" {aria-controls="attachmentDropdown" '
                     'data-kind="resume"} > h3 "Cover Letter" > button "Attach Cover Letter" '
                     '{id="cl"} > a "Resume tips" > [upload box 1] > [upload box 2]')
    assert "in the order of the page" not in second and "token" not in first
    typed = next(a.value for a in result.answers if a.field.label == "First name")
    assert typed not in first
    assert order in report(result)
