"""SCREEN-21 (29 Dec, TeamQuest): an advert with a list "Języki" and the lines "Polski" and
"Angielski" had Language required = Unknown, and nothing said that Polish is asked for."""

from datetime import date

import pytest

from jobengine.screen import runner
from jobengine.screen.desk import fake_desk
from jobengine.screen.models import Extraction, JobRow, Language
from jobengine.settings import load_settings
from jobengine.sweep import fit
from jobengine.sweep.normalize import canon

TODAY = date(2026, 10, 1)
LIST = "Wymagania:\nDocker, Kubernetes\n\nJęzyki\n\nPolski\nAngielski\n\nOferujemy\nPrywatna opieka"


@pytest.mark.parametrize("text, found", [
    (LIST, {"Polish": "", "English": ""}),
    ("Języki: Polski, Angielski", {"Polish": "", "English": ""}),
    ("Languages:\n- English (C1)\n- Dutch", {"English": "strong", "Dutch": ""}),
    ("Języki obce\n• Polski - C1\n• Niemiecki - mile widziany",
     {"Polish": "strong", "German": "optional"}),
    ("Talen: Nederlands en Engels", {"Dutch": "", "English": ""}),
    ("Languages: Python, Go, Bash", {}),
    ("Languages\nPython\nPolish market knowledge", {}),
    ("Benefits\nLanguage courses (English, Polish)\nMultisport", {}),
    ("Languages\nEnglish lessons\nPolish lessons", {}),
    ("We work in many languages: our clients are Polish and Dutch companies.", {})])
def test_a_list_of_languages_is_read(text, found):
    assert {k: v[0] for k, v in fit.listed_languages(text).items()} == found


def test_only_a_listed_language_with_a_level_skips_the_job():
    assert fit.language_block(LIST) is None
    assert fit.language_block("Languages:\nEnglish\nPolish: native") == "Polish"
    assert fit.language_block("Languages:\nEnglish: fluent") is None


def test_the_ais_mandatory_from_the_bare_line_is_only_listed():
    ext = Extraction(languages=[Language(language="Polish", level="mandatory", quote="Polski")])
    note = runner.add_listed_languages(ext, LIST)
    assert note.startswith("the advert lists Polish among its languages")
    assert runner.language_required(ext) == "Polish"
    sure = Extraction(languages=[Language(language="Polish", level="mandatory",
                                          quote="Fluent Polish is a must")])
    assert runner.add_listed_languages(sure, LIST) == ""
    assert sure.languages[0].level == "mandatory"
    english = Extraction()
    assert runner.add_listed_languages(english, "Języki: Angielski") == ""
    assert runner.language_required(english) == "English"


def test_the_job_is_needs_review_and_the_card_says_polish():
    s = load_settings("local", environ={})
    deps = runner.fake_deps(s)
    body = deps.repo.rows["pl-clean"]["body"]
    body[-1] += "\n\nJęzyki\nPolski\nAngielski"
    runner.screen_pending(s, deps, TODAY)
    row = deps.repo.rows["pl-clean"]
    assert (row["Language required"], row["Screen verdict"]) == ("Polish", "Needs review")
    desk = fake_desk(s, TODAY)
    desk.deps.repo = deps.repo
    job = JobRow(page_id="pl-clean", company="Acme", role="DevOps Engineer",
                 screen_verdict="Needs review")
    for full in (True, False):
        card = desk.card(job, 0, 1, full=full, body=row["body"])
        assert "🗣 The advert lists Polish among its languages, without a level" in card.text
    assert canon("Języki") == "jezyki"
