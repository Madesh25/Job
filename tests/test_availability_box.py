"""APPLY-19 retest (22 Dec 00:13 IST, Egnyte on Jobvite): "What is your current availability
to join our team?" cleared the notice period typed into it; the two upload boxes were named
"}" (the last line of a <style> block) and "File"."""

from datetime import date, timedelta

import pytest
from test_form_bot import VALUES, _serve, browser
from test_telegram_bot import settings

from jobengine.apply import form_bot
from jobengine.apply.form_bot import CLEARED_NOTE, Answer, Field, Result

LABEL = "What is your current availability to join our team?*"


@pytest.mark.parametrize("text,days", [
    ("90 days", 90), ("90 days, can be shortened", 90), ("3 months", 90), ("1 month", 30),
    ("2 weeks", 14), ("Immediately", 0), ("1-3 months", 30), ("whenever", None)])
def test_notice_days(text, days):
    assert form_bot.notice_days(text) == days


def test_a_date_box_gets_today_plus_the_notice_period():
    got = form_bot.plan([Field("a", "date", LABEL)], {**VALUES, "notice_period": "90 days"}, [])
    assert got[0].value == (date.today() + timedelta(days=90)).isoformat()
    fixed = form_bot.plan([Field("a", "date", LABEL)],
                          {**VALUES, "earliest_start": "2027-03-01"}, [])
    assert fixed[0].value == "2027-03-01"  # apply.earliest_start when it is a date


def test_a_date_box_that_is_not_about_starting_is_left_with_the_reason():
    got = form_bot.plan([Field("d", "date", "Date of birth")],
                        {**VALUES, "dob": "x"}, [{"q": "Date of birth", "a": "secret"}])
    assert got[0].value is None and got[0].note.startswith("a date box")


@pytest.mark.parametrize("options,want", [
    (("Select...", "Immediately", "2 weeks", "1 month", "3 months", "More than 3 months"),
     "3 months"),
    (("Immediately", "Within 1 month", "1-2 months", "2-3 months"), "2-3 months"),
])
def test_a_list_gets_the_option_nearest_the_notice_period(options, want):
    assert options[form_bot.nearest_period(options, 90)] == want


def test_the_report_says_what_kind_of_box_cleared_what():
    a = Answer(Field("a", "text", LABEL), value="90 days", source="profile", note=CLEARED_NOTE)
    text = form_bot.report(Result(url="u", answers=[a]))
    assert f'{CLEARED_NOTE} (a text box; "90 days" was typed)' in text


JOBVITE_STYLE = """<html><body><form>
<div class="jv-section"><h3>Contact</h3>
<label for="fn">First name</label><input id="fn" name="firstname" type="text"></div>
<div class="jv-section"><h3>Resume <span>*</span></h3>
<style>.jv-file { color: red; }
.x { margin: 0 }</style>
<div class="jv-file"><label for="f1">File</label><input id="f1" type="file"></div></div>
<div class="jv-section"><h3>Cover Letter</h3><script>var a = "}";</script>
<div style="display:none">hidden words</div>
<div class="jv-file"><label for="f2">File</label><input id="f2" type="file"></div></div>
</form></body></html>"""


@browser
def test_upload_names_come_only_from_words_a_person_sees(tmp_path, monkeypatch):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 100)
    result = form_bot.dry_run(settings(), "https://jobs.example.com/apply", VALUES, [],
                              folder=tmp_path, prepare=_serve(JOBVITE_STYLE),
                              resume=("Madeshwaran_DevOps.pdf", b"%PDF-1.4 x"))
    got = {a.field.label: a for a in result.answers}
    assert set(got) == {"First name", "Resume *", "Cover Letter"}, list(got)
    assert got["Resume *"].source == "resume"
