"""P24 (F25-25 leftovers, 5 Dec): what requirement_skills still kept, checked on develop:
"similar" as a skill with a /gaps button, "particularly Privilege Cloud", "AWS
certification(s)", fields and duties as skills, and nothing from "(PAM) environment"."""

import pytest

from jobengine.screen.models import clean_gaps, requirement_skills, short_requirement


@pytest.mark.parametrize(("text", "skills"), [
    ("Prometheus, Grafana or similar", ["Prometheus", "Grafana"]),
    ("Terraform, Ansible, etc.", ["Terraform", "Ansible"]),
    ("Kafka or others", ["Kafka"]),
    ("CyberArk, particularly Privilege Cloud", ["CyberArk", "Privilege Cloud"]),
    ("Ideally Kubernetes", ["Kubernetes"]),
    ("AWS certification(s)", ["AWS certification"]),
    ("Privileged Access Management (PAM) environment", ["Privileged Access Management (PAM)"]),
    ("Experience with a Privileged Access Management (PAM) environment",
     ["Privileged Access Management (PAM)"]),
    ("Understanding of Identity and Access Management (IAM) concepts and identity governance",
     ["Identity and Access Management (IAM)"]),
    ("cloud compliance/auditing/monitoring tools", []),
    ("responsible for monitoring", []),
])
def test_only_skills_come_out(text, skills):
    assert requirement_skills(text) == skills


def test_an_acronym_followed_by_a_named_tool_keeps_it():
    # The card line (P9) still shows the whole name when a real tool follows.
    text = "Strong knowledge of Azure Kubernetes Service (AKS) and Kubernetes"
    assert short_requirement(text) == "Azure Kubernetes Service (AKS) and Kubernetes"


def test_the_why_line_and_gaps_get_the_short_form():
    assert short_requirement("Understanding of Identity and Access Management (IAM) concepts "
                             "and identity governance") == "Identity and Access Management (IAM)"
    assert clean_gaps(["Prometheus, Grafana or similar", "Kafka or others",
                       "responsible for monitoring"]) == ["Prometheus", "Grafana", "Kafka"]
