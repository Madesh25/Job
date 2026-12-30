"""RESUME-15 (30 Dec, prod): a plain Rebuild took Kaizo's resume from 87% to 67%, and the better
version could not be approved any more."""

import pytest
from test_resume13_skill_rows import plan
from test_resume_render import FakeMeasure
from test_resume_render import M as PAGE
from test_telegram_bot import desk  # noqa: F401

from jobengine.apply import cover
from jobengine.resume import builder
from jobengine.resume.models import Plan
from jobengine.resume.render import fit

FIRST = "00000001000040008000000000000001"
SECOND = "00000002000040008000000000000002"


@pytest.mark.parametrize("label, short", [
    ("CI/CD (Continuous Integration / Continuous Delivery) Pipelines", "CI/CD Pipelines"),
    ("CI/CD (Continuous Integration / Continuous Delivery)", "CI/CD"),
    ("Infrastructure as Code (IaC) & Configuration", "Infrastructure as Code & Configuration"),
    ("Cloud (AWS)", "Cloud (AWS)"), ("(IaC)", "(IaC)")])
def test_the_long_label_is_short_before_the_page_is_fitted(label, short):
    p = plan()
    p.skills_main[0].label = label
    builder.short_labels(p)
    assert p.skills_main[0].label == short


def test_the_long_label_was_the_cause():
    """The same page with the AI's long label loses a tool; shortened first, it loses none."""
    def fitted(shorten):
        p = Plan.unchanged(PAGE)
        row = next(r for r in p.skills_main + p.skills_also if "CI/CD" in r.label)
        row.label = "CI/CD (Continuous Integration / Continuous Delivery) Pipelines"
        p.priority.skill_items_low_relevance = [i for r in p.skills_also for i in r.items]
        if shorten:
            builder.short_labels(p)
        done = fit(PAGE, p, None, FakeMeasure(95.0), full_labels=True)
        return [x for x in done.steps if x.startswith("overflow")], done

    lost, _done = fitted(shorten=False)
    assert lost
    lost, done = fitted(shorten=True)
    assert lost == [] and any(r.label.startswith("CI/CD") and "Continuous" not in r.label
                              for r in done.plan.skills_main + done.plan.skills_also)


# ------------------------------------------------------------------------ on the card

def named(monkeypatch, *counts):
    """What each rendered PDF names, in the order the cards are made."""
    tools = ["kubernetes", "terraform", "aws", "docker", "jenkins", "helm", "linux", "python"]
    real, left = cover.named_terms, list(counts)
    monkeypatch.setattr(cover, "pdf_text", lambda pdf: "text")
    monkeypatch.setattr(cover, "named_terms", lambda terms, text: (
        tools[:left.pop(0)] if left else real(terms, text)))


def card(desk, data):  # noqa: F811
    return next(r for r in desk.tap(data) if r.document)


@pytest.fixture
def plain(desk, monkeypatch):  # noqa: F811
    """A bot whose card has only the line under test."""
    kind = type(desk)
    monkeypatch.setattr(kind, "resume_ats", lambda self, outcome: None)
    monkeypatch.setattr(kind, "resume_match", lambda self, outcome: (None, []))
    return desk


def test_a_weaker_rebuild_says_so_and_the_older_one_comes_back(plain, monkeypatch):
    named(monkeypatch, 7, 4, 7, 7)
    first = card(plain, "ap:pl-clean")
    assert "Weaker" not in first.text
    second = card(plain, "rb:pl-clean")
    assert ("Weaker than version 1: that one names 7 of the job's tools, this one 4 (not on it: "
            "jenkins, helm, linux).") in second.text
    assert second.buttons[1] == ("Back to version 1", f"ro:{FIRST}")
    said, back = plain.tap(f"ro:{FIRST}")
    assert said.text == "Version 1 is back, as version 3. Check it and tap Approve resume."
    assert back.document and "Weaker" not in back.text
    log = plain.resume.resume_log
    newest = back.buttons[0][1].removeprefix("ra:")
    assert back.buttons[0][0] == "Approve resume" and newest not in (FIRST, SECOND)
    assert log.read_body(newest)[1] == log.read_body(FIRST)[1]  # the same plan, no AI call
    assert log.get(newest)["Revision"] == 3 and log.get(newest)["Approved"] is False
    # approving it works: it is the newest version
    texts = [r.text for r in plain.tap(f"ra:{newest}")]
    assert any(t.startswith("Resume approved and saved.") for t in texts)


def test_a_second_tap_adds_no_second_copy(plain, monkeypatch):
    named(monkeypatch, 7, 4, 7, 7)
    card(plain, "ap:pl-clean")
    card(plain, "rb:pl-clean")
    plain.resume.resume_log.rows[next(k for k in plain.resume.resume_log.rows
                                      if builder.hex_id(k) == SECOND)]["body"][1] = (
        plain.resume.resume_log.read_body(SECOND)[1].replace("Jenkins", "Jenkins X", 1))
    plain.tap(f"ro:{FIRST}")
    count = len(plain.resume.resume_log.rows)
    plain.tap(f"ro:{FIRST}")
    assert len(plain.resume.resume_log.rows) == count


def test_as_good_or_better_says_nothing(plain, monkeypatch):
    named(monkeypatch, 5, 5)
    card(plain, "ap:pl-clean")
    again = card(plain, "rb:pl-clean")
    assert "Weaker" not in again.text and not any("Back to" in b for b, _ in again.buttons)


def test_a_version_from_before_this_rule_is_read_once(plain, monkeypatch):
    named(monkeypatch, 7)
    card(plain, "ap:pl-clean")
    plain.state.delete("resume.versions")
    named(monkeypatch, 3, 6)  # the new one, then version 1 rendered again
    assert "Weaker than version 1: that one names 6" in card(plain, "rb:pl-clean").text


def test_the_card_comes_when_the_comparison_fails(plain, monkeypatch):
    monkeypatch.setattr(cover, "pdf_text", lambda pdf: 1 / 0)
    assert card(plain, "ap:pl-clean").document


def test_a_version_that_is_gone_is_said(plain):
    [reply] = plain.tap("ro:000000ff0000400080000000000000ff")
    assert "could not be brought back" in reply.text


# ------------------------------------------------------------------------ the ATS line

def test_the_ats_line_names_add_keywords_only_when_there_is_something_to_add():
    page = "Cloud (AWS): EC2, IAM, ELB, Auto Scaling\nKubernetes"
    terms = ["kubernetes", "aws", "bicep"]
    line = cover.ats_line(terms, page, yours=["AWS ELB / Auto Scaling", "AWS IAM"])
    assert "Add keywords" not in line and "names 2 of the 3 tools" in line
    assert "Add keywords puts them in" in cover.ats_line(terms, page, yours=["Terraform"])
