"""P9 (4 Dec, F25-03 leftovers, F25-13, F25-25, F25-31): one helper shortens a requirement to
the skills it names, for /gaps, the /pending card's Why and Gaps lines, the learning plan and
the Gaps column screening writes. A requirement that names several tools is Strong only when
at least half of them are yours (Dell's "DDI ..., such as Infoblox")."""

import pytest

from jobengine.screen.desk import gaps_line, why_line
from jobengine.screen.models import JobRow, Requirement, plain_role, requirement_skills
from jobengine.screen.tiering import matrix_item


@pytest.mark.parametrize("text, skills", [
    ("Azure Databricks, including workspace", ["Azure Databricks"]),
    ("DevSecOps implementation experience", ["DevSecOps"]),
    ("Certifications such as AZ-400, AZ-104", ["AZ-400", "AZ-104"]),
    ("Istio or Linkerd", ["Istio", "Linkerd"]),
    ("Experience supporting compliance and audit", ["compliance and audit"]),
    ("Golang (modern programming language requirement; candidate has Python and Bash)",
     ["Golang"]),
    ("Strong command line experience", []),  # F26-10: every job asks for it, no tool named
    ("Strong stakeholder management and communication skills", []),
    ("Strong analytical and critical thinking skills", []),
    ("Experience with Azure security solutions such as Microsoft Sentinel, Microsoft Defender, "
     "or Wiz", ["Microsoft Sentinel", "Microsoft Defender", "Wiz"]),
    ("Hands-on experience with cloud infrastructure management",
     ["cloud infrastructure management"]),
    ("Kubernetes (AKS)", ["Kubernetes (AKS)"]),
    ("DevOps", []),
    ("2-4+ years of experience in Cybersecurity, Cloud Security, Security Governance, or "
     "Security Compliance", ["Cybersecurity", "Cloud Security", "Security Governance",
                             "Security Compliance"]),
    ("Experience designing and maintaining CI/CD pipelines at scale", []),
])
def test_requirement_to_skill(text, skills):
    assert requirement_skills(text) == skills


def test_the_card_lines_are_short():
    row = JobRow(page_id="p", company="Lufthansa Systems Poland",
                 role="Integration Systems Engineer (Security & Compliance) @ Lufthansa Systems "
                      "Poland",
                 gaps="Istio or Linkerd; Strong stakeholder management and communication "
                      "skills; Certifications such as AZ-400, AZ-104")
    assert gaps_line(row) == "Gaps: Istio; Linkerd; AZ-400 and 1 more"
    body = ["Screening (V16, 2026-12-04)",
            "Strong | Strong knowledge of Azure Kubernetes Service (AKS) and Kubernetes | AKS"]
    assert why_line(row, body) == ("Why: strong on Azure Kubernetes Service (AKS) and "
                                   "Kubernetes")
    assert plain_role(row.role, row.company) == ("Integration Systems Engineer (Security & "
                                                 "Compliance)")
    assert plain_role("DevOps Engineer", "Acme") == "DevOps Engineer"


class Ref:
    def __init__(self, owned):
        self.owned = owned

    def lookup(self, term):
        from jobengine.reference import Backing

        return Backing(kind="skill", level="Production", row_id="x", name=term) \
            if term in self.owned else None

    def category_backing(self, term):
        return None


def test_strong_needs_half_of_the_named_tools():
    ddi = Requirement(text="Hands-on production experience with DDI (DNS, DHCP and IPAM), such "
                           "as Infoblox", terms=["DDI", "DNS", "DHCP", "IPAM", "Infoblox"],
                      kind="tool")
    assert matrix_item(ddi, Ref({"DNS"}), True).strength == "Transferable"
    assert matrix_item(ddi, Ref({"DNS", "DHCP", "IPAM"}), True).strength == "Strong"
    one = Requirement(text="Terraform", terms=["Terraform"], kind="tool")
    assert matrix_item(one, Ref({"Terraform"}), True).strength == "Strong"
