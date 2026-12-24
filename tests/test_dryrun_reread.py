"""APPLY-01 (8 Dec, /dryrun MongoDB on Greenhouse): one run filled 0 of 18, every text field
"the form did not take the answer" and every dropdown "no option matches"; the run right
after filled 13 of 18. The form was replaced between reading and filling. When most fields
fail, the form is read again and those fields are filled once more. Still no click and no
key: the same fill as the first time."""

from types import SimpleNamespace

from test_form_bot import _serve, browser, settings

from jobengine.apply import form_bot
from jobengine.apply.form_bot import FILL_FAILED, Answer, Field, Result, report


class Locator:
    def __init__(self, frame, ref):
        self.frame, self.ref = frame, ref

    def fill(self, value, timeout):
        if self.ref not in self.frame.live:
            raise TimeoutError(f"no element {self.ref}")
        self.frame.values[self.ref] = value

    def select_option(self, index, timeout):
        self.fill(str(index), timeout)


class Frame:
    """The form as it is now: `live` refs exist; reading it marks `fields` afresh."""

    def __init__(self, fields, live):
        self.fields, self.live, self.values, self.reads = fields, set(live), {}, 0

    def locator(self, selector):
        return Locator(self, selector.split('"')[1])

    def evaluate(self, js, arg=None):
        if js is form_bot.READ_JS:
            self.reads += 1
            self.live = {f["ref"] for f in self.fields}
            return {"fields": self.fields, "title": "Apply", "blockers": [], "applyLinks": []}
        return None


def page_with(frame):
    return SimpleNamespace(frames=[frame], wait_for_timeout=lambda ms: None)


def answer(ref, label, value, kind="text", options=(), option=None):
    return Answer(Field(ref, kind, label, options=tuple(options)), value=value,
                  option=option, source="profile")


NEW = [{"ref": "10", "kind": "text", "label": "First Name"},
       {"ref": "11", "kind": "text", "label": "Last Name"},
       {"ref": "12", "kind": "email", "label": "Email"},
       {"ref": "13", "kind": "select", "label": "Country", "options": ["India", "Ireland"]}]


def old_answers():
    return [answer("0", "First Name", "Madeshwaran"), answer("1", "Last Name", "Example"),
            answer("2", "Email", "me@example.com", kind="email"),
            answer("3", "Country", "India", kind="select", options=["India", "Ireland"],
                   option=0)]


def test_a_replaced_form_is_read_again_and_filled_once_more():
    frame = Frame(NEW, live=())  # the marks of the first read are gone
    page = page_with(frame)
    answers = old_answers()
    tried = form_bot.filled(answers)
    form_bot._fill(page, answers)
    assert [a.note for a in answers] == [FILL_FAILED] * 4
    assert form_bot._refill_failed(page, answers, tried) == 4
    assert frame.reads == 1
    assert frame.values == {"10": "Madeshwaran", "11": "Example", "12": "me@example.com",
                            "13": "0"}
    assert len(form_bot.filled(answers)) == 4


def test_a_few_failed_fields_are_not_a_reason_to_read_again():
    frame = Frame(NEW, live={"0", "1", "2"})  # only Country failed
    page = page_with(frame)
    answers = old_answers()
    tried = form_bot.filled(answers)
    form_bot._fill(page, answers)
    assert form_bot._refill_failed(page, answers, tried) == 0
    assert frame.reads == 0 and answers[3].note == FILL_FAILED


def test_a_field_missing_from_the_new_form_stays_listed():
    frame = Frame(NEW[:2], live=())
    page = page_with(frame)
    answers = old_answers()
    tried = form_bot.filled(answers)
    form_bot._fill(page, answers)
    assert form_bot._refill_failed(page, answers, tried) == 2
    # APPLY-20 A: the report says they were not found again on the new form
    assert [a.note for a in answers[2:]] == [form_bot.NOT_FOUND_AGAIN] * 2


def test_the_report_says_the_form_was_read_again():
    result = Result(url="https://jobs.example.com/apply", answers=old_answers(), refilled=4)
    assert "read again and 4 field(s) filled once more" in report(result)
    assert "read again" not in report(Result(url="u", answers=old_answers()))


# The form is replaced right after the bot marks its fields (once), as MongoDB's seemed to be.
REPLACED_FORM = """<!doctype html><html><head><title>Apply</title></head><body>
<form id=f></form><script>
const html = `<label for=fn>First Name</label><input id=fn name=first_name>
<label for=ln>Last Name</label><input id=ln name=last_name>
<label for=em>Email</label><input id=em type=email name=email>`;
f.innerHTML = html;
let replaced = false;
new MutationObserver(() => {
  if (!replaced) { replaced = true; setTimeout(() => { f.innerHTML = html; }, 0); }
}).observe(f, {attributes: true, subtree: true, attributeFilter: ['data-je-field']});
</script></body></html>"""
VALUES = {"first_name": "Madeshwaran", "last_name": "Example", "email": "me@example.com"}


@browser
def test_a_form_replaced_after_reading_is_filled_in_the_browser(tmp_path, monkeypatch):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 100)
    seen = {}

    def check(page):
        seen.update(page.evaluate("() => ({fn: fn.value, ln: ln.value, em: em.value})"))

    result = form_bot.dry_run(settings(), "https://jobs.example.com/apply", VALUES, [],
                              folder=tmp_path, prepare=_serve(REPLACED_FORM), check=check)
    assert not result.stopped, result.stopped
    assert result.refilled == 3
    assert seen == {"fn": "Madeshwaran", "ln": "Example", "em": "me@example.com"}
    assert "read again" in report(result)
