"""APPLY-20 part A (23 Dec, /dryrun MongoDB at 16:17): the form reloaded while it was being
filled; 14 fields were filled again, but the resume was not: its upload was called
'AttachAttach' on the first read and 'Resume/CV' on the settled page, and the refill looked
for the same label only."""

from pathlib import Path

from test_dryrun_reread import Frame, Locator, answer, page_with

from jobengine.apply import form_bot
from jobengine.apply.form_bot import FILL_FAILED, Answer, Field


class FileLocator(Locator):
    def set_input_files(self, path, timeout=None):
        self.fill(f"file:{Path(path).name}", timeout)


class FileFrame(Frame):
    def locator(self, selector):
        return FileLocator(self, selector.split('"')[1])


NEW = [{"ref": "10", "kind": "text", "label": "First Name"},
       {"ref": "11", "kind": "text", "label": "Last Name"},
       {"ref": "12", "kind": "email", "label": "Email Address"},  # the label changed too
       {"ref": "13", "kind": "file", "label": "Resume/CV"},
       {"ref": "14", "kind": "file", "label": "Cover Letter"}]


def old_answers():
    resume = Answer(Field("3", "file", "AttachAttach"), value="resume.pdf", source="resume")
    return [answer("0", "First Name", "Madeshwaran"), answer("1", "Last Name", "Example"),
            answer("2", "Email", "me@example.com", kind="email"), resume]


def test_the_resume_is_attached_after_the_form_reloads(tmp_path):
    pdf = tmp_path / "resume.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    frame = FileFrame(NEW, live=())
    page = page_with(frame)
    answers = old_answers()
    tried = form_bot.filled(answers)
    form_bot._fill(page, answers, pdf)
    assert [a.note for a in answers] == [FILL_FAILED] * 4
    assert form_bot._refill_failed(page, answers, tried, pdf) == 4
    assert frame.values["13"] == "file:resume.pdf"  # the resume box, never the cover letter
    assert "14" not in frame.values
    assert frame.values["12"] == "me@example.com"  # same kind, same place
    assert answers[3].field.label == "Resume/CV"


def test_a_field_not_found_again_says_so():
    frame = FileFrame(NEW[:2], live=())  # the email box is gone from the new form
    page = page_with(frame)
    answers = old_answers()[:3]
    tried = form_bot.filled(answers)
    form_bot._fill(page, answers)
    assert form_bot._refill_failed(page, answers, tried) == 2
    assert answers[2].note == form_bot.NOT_FOUND_AGAIN


def test_the_resume_never_goes_to_a_cover_letter_box_by_place():
    before = [Field("3", "file", "AttachAttach")]
    a = Answer(before[0], value="resume.pdf", source="resume")
    cover = Field("14", "file", "Cover Letter")
    assert form_bot._found_again(a, before, [cover], [cover]) is None
