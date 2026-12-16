"""SCREEN-10 (15 Dec, EY Senior DevOps Engineer, Katowice): the More card's "Use their word"
line offered "Go (your scripting and automation)" and "CircleCI (your CI/CD pipeline
tooling)". A tool name is not the job's word for a general skill: ticked in the Term Map, it
would put Go in the resume. A plain word for a general skill, or a tool name for your own
tool ("EKS" for "Kubernetes on AWS"), is still offered."""

import pytest

from jobengine.reference import Reference, Skill, TermRow
from jobengine.sweep.rank import Ranker, _names_a_tool

REF = Reference(
    skills=[Skill("1", "Python", "Production", category="Scripting"),
            Skill("2", "Kubernetes", "Production"), Skill("3", "Docker", "Production")],
    term_map=[
        TermRow(row_id="go", jd_terms=("Go", "Golang"),
                truthful_equivalent="scripting and automation", status="Active"),
        TermRow(row_id="circle", jd_terms=("CircleCI",),
                truthful_equivalent="CI/CD pipeline tooling", status="Active"),
        TermRow(row_id="eks", jd_terms=("EKS", "Amazon EKS"),
                truthful_equivalent="Kubernetes on AWS", status="Active"),
        TermRow(row_id="cont", jd_terms=("Containerization",),
                truthful_equivalent="Docker and Kubernetes", status="Active"),
        TermRow(row_id="ha", jd_terms=("High availability",),
                truthful_equivalent="multi-zone clusters", status="Active"),
    ])
RANKER = Ranker(REF)

EY = ("Senior DevOps Engineer. You write Go for tooling, build pipelines in CircleCI, run "
      "Amazon EKS, work on containerization and high availability.")


def test_the_ey_card_offers_no_tool_for_a_general_skill():
    words = dict(RANKER.keywords(EY).reword)
    assert "Go" not in words
    assert "CircleCI" not in words


def test_plain_words_and_your_own_tools_are_still_offered():
    words = dict(RANKER.keywords(EY).reword)
    assert words["Amazon EKS"] == "Kubernetes on AWS"
    assert words["EKS"] == "Kubernetes on AWS"
    assert words["Containerization"] == "Docker and Kubernetes"
    assert words["High availability"] == "multi-zone clusters"


@pytest.mark.parametrize("text,named", [
    ("scripting and automation", False), ("CI/CD pipeline tooling", False),
    ("multi-zone clusters", False), ("Kubernetes on AWS", True),
    ("CI/CD pipelines in GitLab CI", True), ("Docker and Kubernetes", True),
    ("Spring Boot services", True), ("", False)])
def test_names_a_tool(text, named):
    assert _names_a_tool(text) is named
