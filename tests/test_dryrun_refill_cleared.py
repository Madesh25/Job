"""P31 (F25-37, 5 Dec retest, MongoDB on Greenhouse): "First Name*: empty after filling (the
form cleared it)" while Last Name, Email, Phone and Location kept their values. A field the
form cleared is filled again after the others, then read back once more. Still no click and
no key: the same fill as the first time."""

from types import SimpleNamespace

from test_form_bot import _serve, browser, settings

from jobengine.apply import form_bot
from jobengine.apply.form_bot import CLEARED_NOTE, Answer, Field

# Filling a later field re-renders the form once and resets First Name (what MongoDB's
# Greenhouse form did); filled again after the others, it stays.
RESET_FORM = """<!doctype html><html><head><title>Apply</title></head><body><form>
<label for=fn>First Name*</label><input id=fn name=first_name required>
<label for=ln>Last Name</label><input id=ln name=last_name>
<label for=em>Email</label><input id=em type=email name=email>
</form><script>
let reset = false;
em.addEventListener('input', () => { if (!reset) { reset = true; fn.value = ''; } });
</script></body></html>"""
VALUES = {"first_name": "Madeshwaran", "last_name": "Example", "email": "me@example.com"}


class Locator:
    def __init__(self, frame, ref):
        self.frame, self.ref = frame, ref

    def fill(self, value, timeout):
        self.frame.log.append(("fill", self.ref, value))
        if self.ref not in self.frame.stubborn:
            self.frame.values[self.ref] = value


class Frame:
    def __init__(self, values, stubborn=()):
        self.values, self.stubborn, self.log = values, set(stubborn), []

    def locator(self, selector):
        return Locator(self, selector.split('"')[1])

    def evaluate(self, js, refs):
        return [self.values.get(ref) for ref in refs]


def page_with(frame):
    return SimpleNamespace(frames=[frame], wait_for_timeout=lambda ms: None)


def cleared(ref, label, kind="text", value="Madeshwaran"):
    return Answer(Field(ref, kind, label), value=value, source="profile", note=CLEARED_NOTE)


def test_a_cleared_field_is_filled_again_and_counted():
    frame = Frame({"0": "", "1": "Example"})
    answers = [cleared("0", "First Name"),
               Answer(Field("1", "text", "Last Name"), value="Example", source="profile")]
    form_bot._refill_cleared(page_with(frame), answers)
    assert frame.log == [("fill", "0", "Madeshwaran")]  # only the cleared one
    assert answers[0].note == "" and len(form_bot.filled(answers)) == 2


def test_still_empty_after_the_second_fill_it_stays_listed():
    frame = Frame({"0": ""}, stubborn={"0"})
    answers = [cleared("0", "First Name")]
    form_bot._refill_cleared(page_with(frame), answers)
    assert answers[0].note == CLEARED_NOTE and form_bot.filled(answers) == []


def test_choices_are_not_filled_again():
    frame = Frame({"2": "0"})
    choice = cleared("2", "Sponsorship?", kind="select", value="Yes")
    choice.note = "the form did not keep the choice: choose it yourself"
    form_bot._refill_cleared(page_with(frame), [choice])
    assert frame.log == []


@browser
def test_a_field_a_later_one_reset_is_filled_in_the_browser(tmp_path, monkeypatch):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 100)
    seen = {}

    def check(page):
        seen.update(page.evaluate("() => ({fn: fn.value, ln: ln.value, em: em.value})"))

    result = form_bot.dry_run(settings(), "https://jobs.example.com/apply", VALUES, [],
                              folder=tmp_path, prepare=_serve(RESET_FORM), check=check)
    assert not result.stopped, result.stopped
    first = next(a for a in result.answers if a.field.label.startswith("First Name"))
    assert first.note == "" and first.value == "Madeshwaran"
    assert seen == {"fn": "Madeshwaran", "ln": "Example", "em": "me@example.com"}
