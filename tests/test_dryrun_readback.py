"""P3 / F25-18 (4 Dec, MongoDB on Greenhouse): the report said "Filled 13 of 18" while the
screenshot showed First Name (required) empty, and "If you answered ... Other, please specify
here" got "No, never" although its question was empty. Each field is read back after filling,
and a follow-up question stays empty."""

from types import SimpleNamespace

from jobengine.apply import form_bot
from jobengine.apply.form_bot import Answer, Field

VALUES = {"first_name": "Madeshwaran", "last_name": "Example", "email": "me@example.com"}


def test_a_follow_up_question_stays_empty():
    fields = [Field("0", "text", "How did you learn about this job?"),
              Field("1", "text", "If you answered MongoDB Employee, MongoDB Event, or Other, "
                                 "please specify here"),
              Field("2", "text", "If yes, please give details")]
    saved = [{"q": "If you answered MongoDB Employee, MongoDB Event, or Other, please specify "
                   "here", "a": "No, never"}]
    answers = {a.field.ref: a for a in form_bot.plan(fields, VALUES, saved)}
    assert answers["1"].value is None and answers["1"].note == form_bot.FOLLOW_UP_NOTE
    assert answers["2"].note == form_bot.FOLLOW_UP_NOTE
    assert not form_bot.FOLLOW_UP.search("How did you learn about this job?")


class Frame:
    def __init__(self, values):
        self.values = values

    def evaluate(self, js, refs):
        assert "data-je-field" in js
        return [self.values.get(ref) for ref in refs]


def test_a_field_the_form_cleared_is_not_counted():
    answers = [Answer(Field("0", "text", "First Name", required=True), value="Madeshwaran",
                      source="profile"),
               Answer(Field("1", "text", "Last Name"), value="Example", source="profile"),
               Answer(Field("2", "select", "Sponsorship?", ("Select", "Yes", "No")),
                      value="Yes", option=1, source="profile"),
               Answer(Field("3", "file", "Resume"), value="cv.pdf", source="resume")]
    page = SimpleNamespace(frames=[Frame({"0": "", "1": "Example", "2": "0"})])
    form_bot._read_back(page, answers)
    done = form_bot.filled(answers)
    assert [a.field.label for a in done] == ["Last Name", "Resume"]
    assert answers[0].note.startswith("empty after filling")
    assert answers[2].note.startswith("the form did not keep the choice")
    report = form_bot.report(form_bot.Result(url="u", answers=answers))
    assert "Filled 2 of 4 field(s)." in report
    assert "❗ First Name: empty after filling (the form cleared it): fill it yourself" in report


def test_a_page_that_cannot_be_read_back_keeps_the_count():
    class Broken:
        def evaluate(self, js, refs):
            raise RuntimeError("navigated")

    answers = [Answer(Field("0", "text", "First Name"), value="M", source="profile")]
    form_bot._read_back(SimpleNamespace(frames=[Broken()]), answers)
    assert form_bot.filled(answers) == answers
