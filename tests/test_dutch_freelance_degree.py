"""SCREEN-07 (14 Dec, full test): Schuberg Philis "Freelance Windows DevOps Engineer" (NL), its
advert written in Dutch and offered as "Freelance / ZZP", was Apply normal and first in the
list; Nasdaq's Gaps said "Bachelor's degree in computer science, Engineering, or equivalent
practical experience" although you have an engineering degree."""

from pathlib import Path

import pytest

from jobengine.screen.gates import pre_gate
from jobengine.screen.models import JobRow, ScreenResult, clean_gaps, requirement_skills
from jobengine.screen.runner import plan_props
from jobengine.sweep import fit

ADVERT = (Path(__file__).parents[1] / "fixtures/screen/schuberg_freelance_dutch.txt").read_text(
    encoding="utf-8")
TITLE = "Freelance Windows DevOps Engineer"


def test_a_dutch_advert_with_an_english_footer_is_written_in_dutch():
    assert fit.written_in(ADVERT) == "Dutch"
    assert fit.cannot_take("Netherlands", ADVERT, None, TITLE) == "Dutch required"
    hit = pre_gate(JobRow(page_id="p", company="Schuberg Philis", role=TITLE,
                          country="Netherlands"), None, jd=ADVERT)
    assert hit is not None and hit.reason == "Dutch required"


def test_an_english_advert_with_a_dutch_line_stays_english():
    english = "\n".join([
        "We are looking for a DevOps Engineer to join our platform team in Amsterdam.",
        "You will build and run our Kubernetes clusters on AWS with Terraform and Argo CD.",
        "You work with the developers of the product teams and you are on call in turns.",
        "What we offer: a good salary, a pension and 30 days of holiday.",
        "Wij zijn een bedrijf met een open cultuur en een team van de beste engineers.",
        "Apply with your CV and a short letter about the work you are proud of."])
    assert fit.written_in(english) is None


@pytest.mark.parametrize("description, title, expected", [
    (ADVERT.replace("freelance ", ""), "Windows DevOps Engineer", True),  # the contract line
    ("A great team. We are an equal employment opportunity employer.", TITLE, True),
    ("Contract: freelance or permanent employment", "DevOps Engineer", False),
    ("We offer a permanent contract.", TITLE, False),
    ("Our contractors and employees work together.", "DevOps Engineer", False),
    ("You will review contract terms with suppliers.", "DevOps Engineer", False),
])
def test_freelance_only(description, title, expected):
    assert fit.freelance_only(description, title) is expected


def test_freelance_only_is_a_free_skip():
    english = "A great team building cloud platforms.\nContract: Freelance / ZZP"
    assert fit.cannot_take("Netherlands", english, None, TITLE) == fit.FREELANCE_ONLY
    hit = pre_gate(JobRow(page_id="p", company="X", role=TITLE, country="Netherlands"), None,
                   jd=english)
    assert hit is not None and hit.gate == 3 and hit.reason == "Other"


@pytest.mark.parametrize("text", [
    "Bachelor's degree in computer science, Engineering, or equivalent practical experience",
    "BSc in Computer Science", "Master's degree in IT", "University degree in a technical field",
    "Degree in Engineering", "MSc or PhD in a related field"])
def test_a_degree_is_not_a_skill_gap(text):
    assert requirement_skills(text) == []


def test_skills_next_to_a_degree_stay():
    assert requirement_skills("Scrum Master") == ["Scrum Master"]
    assert clean_gaps(["BSc in Computer Science", "Terraform"]) == ["Terraform"]


def test_the_gaps_field_keeps_no_degree():
    row = JobRow(page_id="p", company="Nasdaq", role="DevOps Engineer", country="Ireland",
                 gaps="Bachelor's degree in computer science")
    degree = ("Bachelor's degree in computer science, Engineering, or equivalent practical "
              "experience")
    props = plan_props(ScreenResult(page_id="p", verdict="Apply normal", gaps=[degree]), row)
    assert props["Gaps"] == ""  # the old degree gap is cleared
    both = ScreenResult(page_id="p", verdict="Apply normal", gaps=[degree, "Terraform"])
    assert plan_props(both, row)["Gaps"] == "Terraform"
