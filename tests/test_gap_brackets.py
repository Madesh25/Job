"""SCREEN-11 (16 Dec, /screen 10:31 IST): gaps split inside brackets. Riot Games: "ITIL)",
"BS in Computer Science", "code reviews and testing", and "Site Reliability Engineering
(SRE)" next to "Use their word: SRE". Vattenfall: "IBM) is advantageous", "OneView is
advantageous". HCLTech: the short card said "Gaps: none", the More card "Azure DevOps
Engineer Expert certification is preferred."."""

import pytest

from jobengine.reference import Reference, Skill, TermRow
from jobengine.screen.desk import gaps_line
from jobengine.screen.models import JobRow, ScreenResult, clean_gaps, requirement_skills
from jobengine.screen.runner import plan_props


@pytest.mark.parametrize("text,skills", [
    ("Familiarity with ITSM frameworks (e.g. ServiceNow, ITIL)", ["ServiceNow", "ITIL"]),
    ("Knowledge of server hardware (Dell, HPE, IBM) is advantageous", ["Dell", "HPE", "IBM"]),
    ("Experience with SolarWinds, OpenManage, OneView is advantageous",
     ["SolarWinds", "OpenManage", "OneView"]),
    ("Azure DevOps Engineer Expert certification is preferred.",
     ["Azure DevOps Engineer Expert certification"]),
    ("Terraform would be a plus", ["Terraform"]),
    ("BS in Computer Science", []),
    ("code reviews and testing", []),
    # unchanged
    ("Active Directory, DNS, DHCP, certificates", ["Active Directory", "DNS", "DHCP",
                                                   "certificates"]),
    ("Kubernetes (AKS)", ["Kubernetes (AKS)"]),
    ("Istio or Linkerd", ["Istio", "Linkerd"]),
])
def test_gap_skills_are_whole(text, skills):
    assert requirement_skills(text, pairs=True) == skills


def test_the_riot_gaps():
    assert clean_gaps(["code reviews and testing", "BS in Computer Science",
                       "Familiarity with ITSM frameworks (e.g. ServiceNow, ITIL)",
                       "Site Reliability Engineering (SRE)"]) == [
        "ServiceNow", "ITIL", "Site Reliability Engineering (SRE)"]


REF = Reference(
    skills=[Skill("1", "Kubernetes", "Production")],
    term_map=[TermRow(row_id="sre", jd_terms=("SRE", "Site Reliability Engineering"),
                      truthful_equivalent="production on-call and incident triage",
                      status="Active")])


def test_a_gap_the_term_map_says_you_have_is_not_saved():
    row = JobRow(page_id="p", company="Riot Games", role="SRE", country="Ireland")
    result = ScreenResult(page_id="p", verdict="Apply normal",
                          gaps=["Site Reliability Engineering (SRE)", "ServiceNow"])
    assert plan_props(result, row, ref=REF)["Gaps"] == "ServiceNow"
    only = ScreenResult(page_id="p", verdict="Apply normal",
                        gaps=["Site Reliability Engineering (SRE)"])
    assert plan_props(only, row, ref=REF).get("Gaps", "") == ""
    assert "SRE" in plan_props(result, row)["Gaps"]  # without the reference, as before


def test_the_short_card_and_the_gaps_cell_agree():
    row = JobRow(page_id="p", company="HCLTech", role="Azure DevOps Technical Specialist",
                 country="Poland", gaps="Azure DevOps Engineer Expert certification is preferred.")
    assert gaps_line(row) == "Gaps: Azure DevOps Engineer Expert certification"
