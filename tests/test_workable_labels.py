"""APPLY-07 (15 Dec, /dryrun BETBY Infrastructure Engineer on Workable): 5 of 12 fields were
named "SVGs not supported by this browser." (an icon's fallback text) or "CA_56753" (the
custom question's id), and the report asked for "/answer SVGs not supported by this browser.
= ...". The question is the text of the field's box."""

from test_form_bot import VALUES, _serve, browser, settings

from jobengine.apply import form_bot
from jobengine.apply.form_bot import Field

ICON = "<svg><title>check</title><text>SVGs not supported by this browser.</text></svg>"
WORKABLE_CUSTOM = f"""<!doctype html><html><head><title>Apply</title></head><body><form>
<label for="fn">First name</label><input id="fn" name="firstname">
<label for="em">Email</label><input id="em" name="email" type="email">
<div class="q"><span>Are you willing to work from our Limassol office?</span>
<div><label for="CA_56753">{ICON}</label><textarea id="CA_56753" name="CA_56753"></textarea>
</div></div>
<div class="q"><div>How many years of Kubernetes do you have?</div>
<div><input id="CA_56811" name="CA_56811"></div></div>
<div class="q"><span>Which shift suits you?</span>
<label><input type="radio" name="CA_57000" value="a">{ICON}Day</label>
<label><input type="radio" name="CA_57000" value="b">{ICON}Night</label></div>
<div><input name="CA_99999"></div>
</form></body></html>"""


@browser
def test_workable_questions_are_read_from_their_box(tmp_path, monkeypatch):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 100)
    result = form_bot.dry_run(settings(), "https://jobs.example.com/apply", VALUES, [],
                              folder=tmp_path, prepare=_serve(WORKABLE_CUSTOM))
    assert not result.stopped, result.stopped
    labels = [a.field.label for a in result.answers]
    assert labels == ["First name", "Email",
                      "Are you willing to work from our Limassol office?",
                      "How many years of Kubernetes do you have?",
                      "Which shift suits you?", "CA_99999"]
    [shift] = [a.field for a in result.answers if a.field.kind == "radio"]
    assert shift.options == ("Day", "Night")
    text = form_bot.report(result)
    assert "SVGs" not in text
    assert "/answer CA_" not in text
    assert f"CA_99999: {form_bot.UNREAD_NOTE}" in text


def test_a_field_named_only_by_its_id_is_not_offered_to_answer():
    fields = [Field(ref="0", kind="text", label="CA_56753"),
              Field(ref="1", kind="text", label=""),
              Field(ref="2", kind="text", label="Notice period?")]
    answers = form_bot.plan(fields, {}, [])
    assert [a.note for a in answers] == [form_bot.UNREAD_NOTE, form_bot.UNREAD_NOTE,
                                         "no answer yet"]
