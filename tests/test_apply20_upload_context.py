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
