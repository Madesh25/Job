"""P26 (F25-32 D, E, F, 5 Dec): /dryrun ABN answered with a raw Notion HTTP 400; on Cloud Run
the dry run screenshot showed the job text above a long form; the Tenstorrent card said
"Match: 0 strong, 0 transferable, 0 gaps" when the AI gave no screening table."""

import dataclasses

from test_review_one_at_a_time import make_desk

from jobengine.apply.form_bot import Answer, Field, show_form
from jobengine.screen import desk as desk_module
from jobengine.screen.runner import DESCRIPTION_HEADER

EMPTY = {"Strong": 0, "Transferable": 0, "Gap": 0}


def test_dryrun_with_a_company_name_asks_for_the_link():
    d = make_desk()
    for word in ("ABN", "ABN AMRO"):
        [reply] = d.dry_run_job(word)
        assert reply.text == (f"Send the job link or the row's page id: \"{word}\" looks like a "
                              "company name. /pending shows the jobs with their links.")


class Frame:
    def __init__(self, hidden=()):
        self.hidden = set(hidden)
        self.scrolled = []

    def locator(self, selector):
        frame = self

        class First:
            def scroll_into_view_if_needed(self, timeout):
                if selector in frame.hidden:
                    raise TimeoutError("not visible")
                frame.scrolled.append(selector)

        return type("L", (), {"first": First()})()


def answer(ref, kind="text", value="x", option=None, note=""):
    return Answer(Field(ref, kind, ref.title()), value=value, option=option, note=note)


def test_the_screenshot_on_cloud_run_starts_at_the_form():
    frame = Frame(hidden={'[data-je-field="f1"]'})
    page = type("P", (), {"frames": [frame]})()
    show_form(page, [answer("f0", value=None), answer("f1"), answer("f2", kind="radio",
                                                                    option=1)])
    assert frame.scrolled == ['[data-je-field="f2-1"]']  # f0 empty, f1 hidden


def test_show_form_never_raises():
    page = type("P", (), {"frames": []})()
    show_form(page, [answer("f1")])


def test_an_empty_screening_table_says_not_screened():
    d = make_desk()
    row = dataclasses.replace(d.ranked()[0], gaps=None, url="https://jobs.example/tt/1",
                              sponsorship=None)
    body = [f"{DESCRIPTION_HEADER} company site", "x" * 900, "Screening (V16, 2026-12-04)",
            "Verdict: Apply low"]
    assert d.match_lines(row, body, EMPTY) == [
        "Match: not screened (the AI gave no table). /screen https://jobs.example/tt/1 to try "
        "again"]
    assert desk_module.why_line(row, body) == "Why: not screened (the AI gave no table)"
