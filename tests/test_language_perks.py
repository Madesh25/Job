"""SCREEN-12 (21 Dec, /jd PSI Polska): "language courses (English and German)" in the perks
skipped the job as German required, and its card said only "Skip (Other)"."""

import pytest
from test_telegram_bot import Clock, settings

from jobengine.screen.desk import fake_desk, gate_note
from jobengine.sweep.fakes import FAKE_TODAY
from jobengine.sweep.fit import language_block

PSI = ("We are looking for a Site Reliability Engineer.\n"
       "Requirements: 2+ years with GCP, Terraform and Kubernetes. English at C1 level.\n"
       "What we offer: Access to technology conferences, training, and language courses "
       "(English and German).")


@pytest.mark.parametrize("text", [
    PSI, "German lessons offered.", "Benefits: Polish classes for the whole team.",
    "We offer language learning (English and Dutch)."])
def test_a_language_offered_is_not_required(text):
    assert language_block(text) is None


@pytest.mark.parametrize("text,lang", [
    ("Fluent English and German required.", "German"),
    ("English and German required.", "German"),
    ("You speak English and German fluently.", "German"),
    ("Very good command of English and German, written and spoken.", "German"),
    ("Polish and English at C1 level.", "Polish")])
def test_english_and_another_language_next_to_a_requirement(text, lang):
    assert language_block(text) == lang


def test_the_card_of_a_free_skip_says_why():
    d = fake_desk(settings(), FAKE_TODAY, now=Clock())
    page_id = next(iter(d.repo.rows))
    d.repo.rows[page_id].update({"Screen verdict": "Skip", "Skip reason": "Other",
                                 "Status": "Skipped"})
    d.repo.append_body(page_id, ["Screening (V16, 2026-12-21)", "Verdict: Skip (Other)",
                                 "Note: gate 2: German required (no AI used)"])
    [reply] = d._card_for(page_id)
    assert reply.text.endswith(": Skip: German required (rule, no AI)")


def test_the_newest_gate_note_counts():
    body = ["Note: gate 2: Dutch required (no AI used)", "Verdict: Skip (Other)",
            "Note: gate 8: remote job, you want office or hybrid (no AI used)"]
    assert gate_note(body) == "remote job, you want office or hybrid"
    assert gate_note(["Verdict: Apply"]) == ""
