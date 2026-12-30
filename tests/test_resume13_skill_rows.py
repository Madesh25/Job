"""RESUME-13 (29 Dec, Kaizo's resume): "ELB, Auto Scaling, Route 53, AWS ELB / Auto Scaling" in
one row, Kafka under Databases, "provisioned with Terraform" turned into "provisioned with
Infrastructure as Code", and the full words of CI/CD in 2 of 3 resumes."""

import pytest
from test_resume_render import FakeMeasure

from jobengine.reference import Reference, Skill
from jobengine.resume import builder
from jobengine.resume.models import (
    Bullet,
    BulletEdit,
    MasterResume,
    Plan,
    PlanRow,
    SkillRow,
)
from jobengine.resume.render import fit

LONG = "CI/CD (Continuous Integration / Continuous Delivery)"
REF = Reference(skills=[Skill(str(n), name, "Hands-on", category=kind) for n, (name, kind) in
                        enumerate([("AWS ELB / Auto Scaling", "Cloud"), ("AWS IAM", "Cloud"),
                                   ("Kafka", "Data"), ("Terraform", "IaC"), ("AWS", "Cloud"),
                                   ("Ansible", "IaC"), ("MariaDB", "Databases")])], term_map=[])
MAIN = [("Cloud (AWS)", ("EC2", "IAM", "ELB", "Auto Scaling", "Route 53")),
        ("Infrastructure as Code", ("Terraform", "Ansible")), ("CI/CD", ("Jenkins", "GitLab")),
        ("Systems & Scripting", ("Linux", "Bash"))]
ALSO = [("Databases", ("PostgreSQL", "MySQL"))]
FIRST = "Met recovery targets on AWS, provisioned with Terraform and configured with Ansible."
MASTER = MasterResume(html="", frozen_html="", skills_main=[SkillRow(a, b) for a, b in MAIN],
                      skills_also=[SkillRow(a, b) for a, b in ALSO], subhead_html="",
                      bullets=[Bullet(id="j0b0", job=0, company="x", text=FIRST)], companies=["x"],
                      version="t")


def plan(*edits):
    return Plan(skills_main=[PlanRow(label=a, items=list(b)) for a, b in MAIN],
                skills_also=[PlanRow(label=a, items=list(b)) for a, b in ALSO],
                bullet_edits=[BulletEdit(id="j0b0", text=t) for t in edits])


def rows(p):
    return {r.label: r.items for r in p.skills_main + p.skills_also}


def test_a_keyword_with_a_slash_is_not_said_twice():
    p = plan()
    before = list(rows(p)["Cloud (AWS)"])
    builder.place_keywords(p, REF, ["AWS ELB / Auto Scaling", "AWS IAM"])
    assert "AWS ELB / Auto Scaling" in rows(p)["Cloud (AWS)"]  # what the resume said
    builder.plain_names(p, MASTER)
    builder.tidy_rows(p, MASTER)
    assert rows(p)["Cloud (AWS)"] == before  # nor "AWS IAM" in the row "Cloud (AWS)"


def test_kafka_goes_to_systems_and_scripting_wherever_the_ai_put_it():
    p = plan()
    builder.place_keywords(p, REF, ["Kafka", "MariaDB"])
    assert rows(p)["Systems & Scripting"][-1] == "Kafka"
    assert rows(p)["Databases"] == ["PostgreSQL", "MySQL", "MariaDB"]
    p = plan()
    p.skills_also[0].items.append("Kafka")
    builder.rehome(p, MASTER, REF)
    assert "Kafka" not in rows(p)["Databases"] and "Kafka" in rows(p)["Systems & Scripting"]


def test_a_tool_of_your_bullet_stays_in_it():
    p = plan(FIRST.replace("Terraform", "Infrastructure as Code"))
    builder.keep_tools(p, MASTER, REF)
    assert "provisioned with Infrastructure as Code (Terraform) and" in p.bullet_edits[0].text
    p = plan(FIRST.replace("Ansible", "configuration management"))
    builder.keep_tools(p, MASTER, REF)
    assert p.bullet_edits == []  # your own bullet stays
    better = FIRST.replace("Met recovery", "Met disaster recovery")
    p = plan(better)
    builder.keep_tools(p, MASTER, REF)
    assert p.bullet_edits[0].text == better


@pytest.mark.parametrize("tip, wanted", [
    ("Write CI/CD (Continuous Integration / Continuous Delivery) once in full", True),
    ("Use the full words for abbreviations", True), ("Keep the resume on one page", False)])
def test_the_full_words_need_your_adopted_tip(tip, wanted):
    assert builder.wants_full_words([tip]) is wanted


class Room(FakeMeasure):
    """A page where each text of `long` adds a line."""

    def __init__(self, base, **lines):
        super().__init__(base)
        self.lines = lines

    def __call__(self, html):
        m = super().__call__(html)
        m.fill += sum(extra for text, extra in
                      ((LONG.partition("(")[2], self.lines.get("full", 0)),
                       ("(Continuous Integration &", self.lines.get("short", 0)))
                      if text.replace("&", "&amp;") in html or text in html)
        return m


def full_labels(measure):
    from test_resume_render import M as FAKE

    done = fit(FAKE, Plan.unchanged(FAKE), None, measure, full_labels=True)
    return FAKE, [r.label for r in done.plan.skills_main + done.plan.skills_also], done


def test_the_full_words_are_set_by_the_code_and_never_cost_a_row():
    master, labels, _done = full_labels(FakeMeasure())
    assert "Infrastructure as Code (IaC)" in labels
    assert any(x.endswith("(Continuous Integration / Continuous Delivery)") for x in labels)
    assert len(labels) == len(master.skills_main + master.skills_also)
    _m, labels, _done = full_labels(Room(91.0, full=20))
    assert any(x.endswith("(Continuous Integration & Delivery)") for x in labels)
    _m, labels, done = full_labels(Room(91.0, full=20, short=20))
    assert not any("Continuous" in x for x in labels) and done.measure.fill < 94
    assert sum(len(r.items) for r in done.plan.skills_main) == sum(
        len(r.items) for r in master.skills_main)


def test_the_ais_long_labels_are_short_while_the_page_is_fitted():
    p = plan()
    p.skills_main[1].label, p.skills_main[2].label = "Infrastructure as Code (IaC)", LONG
    builder.short_labels(p)
    assert [r.label for r in p.skills_main] == [a for a, _items in MAIN]


PAGE = "Cloud (AWS): EC2, IAM, ELB, Auto Scaling, Route 53\nCI/CD: Jenkins"


@pytest.mark.parametrize("term, shown", [
    ("AWS ELB / Auto Scaling", True), ("AWS IAM", True), ("CI/CD", True),
    ("AWS Lambda", False), ("AWS ELB / Lambda", False),
    ("Azure IAM", False)])  # the page names no Azure
def test_a_long_name_is_on_the_page_when_its_parts_are(term, shown):
    """Retest of 29 Dec: the card offered "Add 2 keywords" for the first two."""
    from jobengine.apply import cover

    have, left = cover.cover([term], PAGE)
    assert (have, left) == (([term], []) if shown else ([], [term]))
    line = cover.cover_line([term], PAGE)
    assert ("not on it" in line) is not shown
