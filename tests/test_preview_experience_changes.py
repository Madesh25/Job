"""RESUME-07 (14 Dec, resume test): McKesson's preview said "3 words added in 2 bullets" and
"full list in Resume Log"; that "using Terraform" was added to a bullet about your own work was
not shown. The skills changes give way first, the experience changes stay."""

from types import SimpleNamespace as NS

from jobengine.resume import gate
from jobengine.resume.builder import CAPTION_MAX, CUT_NOTE, caption, with_lines

NOTES = ['XERAGO bullet 1: "production." -> "production using Terraform."',
         'XERAGO bullet 6: added "CI/CD"']
ATS = "ATS check: " + "the resume names some of the tools the job names, " * 7
MATCH = "Resume match: shows 11 of 11 job keywords you have."


def preview(notes=NOTES, skills=None, gaps=("Bicep", "ARM Templates", "SAST", "DAST")):
    skills = skills or [f"-Old skill number {i}" for i in range(6)] + [
        f"+New skill number {i}" for i in range(6)] + ["CI/CD -> CI/CD Pipelines",
                                                       "Azure row to main table"]
    changes = gate.Changes(words=3, bullets=len(notes), skills=skills, bullet_notes=list(notes))
    return caption(1, {"Company": "McKesson", "Role": "DevSecOps Engineer"}, 93.2, changes,
                   NS(gaps_reported=list(gaps), forced_skills=[]), "a" * 32,
                   usage="AI used: 3 calls")


def test_the_experience_changes_are_shown_and_the_skills_are_cut():
    text = with_lines(preview(), [ATS, MATCH])
    assert len(text) <= CAPTION_MAX
    assert all(f"- {note}" in text for note in NOTES)
    skills = text.split("\nSkills\n")[1].split("\n\n")[0].split("\n")
    assert skills[-1] == CUT_NOTE and text.count(CUT_NOTE) == 1
    assert ATS in text and MATCH in text and "Ref RL-aaaaaaaa" in text


def test_nothing_is_cut_when_it_fits():
    text = with_lines(preview(skills=["Azure row to main table"]), [MATCH])
    assert CUT_NOTE not in text and all(f"- {note}" in text for note in NOTES)


def test_very_many_experience_changes_are_cut_last_and_say_so():
    notes = [f"COMPANY bullet {i}: added \"{'x' * 40}\"" for i in range(30)]
    for text in (preview(notes), with_lines(preview(notes), [ATS, MATCH])):
        assert len(text) <= CAPTION_MAX
        experience = text.split("\nExperience: ")[1].split("\n\n")[0].split("\n")
        assert experience[1].startswith("- COMPANY bullet 0") and experience[-1] == CUT_NOTE
        assert "Ref RL-aaaaaaaa" in text
