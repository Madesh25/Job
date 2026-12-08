"""AI-MIX-06 (8 Dec, MongoDB on DeepSeek, AI-MIX-02 retest): "Kubernetes certifications"
was Strong from Kubernetes (AKS) experience, "We mostly use Golang" Strong from the Term Map
row "scripting and automation" (your row: never claim Go itself), and "Linux distributions"
a Gap although Linux is yours."""

from dataclasses import replace

from jobengine.reference import Reference, Skill, TermRow
from jobengine.screen.models import Extraction, Requirement
from jobengine.screen.tiering import build_matrix, is_certification

BASE = Reference.fake()
GO_ROW = TermRow(row_id="tm-go", jd_terms=("Go", "Golang"),
                 truthful_equivalent="scripting and automation", status="Active",
                 category="Scripting", notes="Never claim Go itself.")
REF = Reference(skills=[*BASE.skills,
                        Skill(row_id="sk-cka", name="CKA certification", level="Production",
                              category="Certification")],
                term_map=[*BASE.term_map, GO_ROW], companies=BASE.companies)


def req(text, *terms, kind="tool"):
    return Requirement(text=text, terms=list(terms), kind=kind, quote=text)


def strengths(*reqs, ref=REF):
    return [(m.strength, m.backing) for m in build_matrix(
        Extraction(mandatory_requirements=list(reqs)), ref)]


def test_a_certification_needs_a_certification():
    assert strengths(req("Kubernetes certifications", "Kubernetes", kind="certification"),
                     ref=BASE) == [("Gap", None)]
    # the model called it a tool, the text says certification
    assert strengths(req("Kubernetes certifications (CKA, CKAD)", "Kubernetes"),
                     ref=BASE) == [("Gap", None)]
    assert strengths(req("CKA certification", "CKA certification",
                         kind="certification")) == [("Strong", "CKA certification")]
    assert is_certification(req("AWS Certified Solutions Architect", "AWS"))


def test_experience_with_the_tool_is_still_strong():
    assert strengths(req("Kubernetes", "Kubernetes"), ref=BASE) == [("Strong", "Kubernetes")]


def test_a_language_backed_by_an_adjacency_is_transferable():
    assert strengths(req("We mostly use Golang", "Golang")) == [
        ("Transferable", "scripting and automation")]
    assert strengths(req("Go", "Go")) == [("Transferable", "scripting and automation")]


def test_a_platform_row_naming_another_tool_stays_strong():
    assert strengths(req("EKS", "Amazon EKS"), ref=BASE) == [("Strong", "Kubernetes on AWS")]


def test_a_language_you_have_is_strong():
    python = replace(next(s for s in BASE.skills if s.name == "Python"), level="Production")
    ref = Reference(skills=[s for s in BASE.skills if s.name != "Python"] + [python],
                    term_map=BASE.term_map)
    assert strengths(req("Python", "Python"), ref=ref) == [("Strong", "Python")]


def test_linux_distributions_is_linux():
    assert strengths(req("Linux distributions", "Linux distributions"), ref=BASE) == [
        ("Strong", "Linux")]
    assert strengths(req("Linux distros", "Linux distros"), ref=BASE) == [("Strong", "Linux")]
