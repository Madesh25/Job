"""ATS-07 (14 Dec, resume test): Funda's "Interested? Let's go" counted as the language Go, a
tool you do not have: 9 of 12 (75%) instead of 9 of 11 (82%)."""

import pytest

from jobengine.reference import Reference, Skill, TermRow
from jobengine.sweep.rank import Ranker, job_text

REF = Reference(
    skills=[Skill("1", "Python", "Production", category="Scripting")],
    term_map=[TermRow(row_id="go", jd_terms=("Go", "Golang"),
                      truthful_equivalent="scripting and automation", status="Active")])
RANKER = Ranker(REF)


def names_go(text):
    found = RANKER.keywords(text)
    return "go" in [*found.have, *found.missing]


@pytest.mark.parametrize("text", [
    "Interested? Let's go\n\u2022 Apply with your CV.", "Let\u2019s go!", "LET'S GO",
    "You are ready to go the extra mile", "our go-to-market team", "Go-live support",
    "Go live weekends", "A Go/No-Go decision", "We go beyond. Go to our careers page.",
    "Go to www.example.com", "we go to production daily"])
def test_the_everyday_word_is_not_the_language(text):
    assert not names_go(text), job_text(text)
    assert not any(term == "Go" for term, _yours in RANKER.keywords(text).reword)


@pytest.mark.parametrize("text", [
    "Experience with Go or Python", "We use Go to build our services", "Go, Python, Bash",
    "Skills: python, go, java", "go/python", "Golang", "Programming (Go)", "written in Go.",
    "Languages:\n\u2022 Go\n\u2022 Rust"])
def test_the_language_still_counts(text):
    found = RANKER.keywords(text)
    assert {"go", "golang"} & {*found.have, *found.missing}, job_text(text)


def test_other_tools_are_untouched():
    text = "Python, MongoDB, Argo CD and Django. Let's go!"
    assert "python" in RANKER.keywords(text).have
    assert {"mongodb", "argo cd", "django"} <= set(RANKER.keywords(text).missing)
