"""P11 / F25-23 (4 Dec): LinkedIn notes for EY, ABN AMRO and MongoDB read awkwardly: long
legal names, links, "(on your careers page)", and "Kubernetes, Terraform and AWS" for an
Azure job. Your words stay (Y-6); only these are fixed."""

import pytest

from jobengine.contacts import linkedin_notes as ln
from jobengine.screen.desk import matched_skills


@pytest.mark.parametrize("company, short", [
    ("ABN AMRO International Services B.V.", "ABN AMRO"),
    ("Lufthansa Systems Poland", "Lufthansa Systems"),
    ("EY", "EY"),
    ("MongoDB", "MongoDB"),
    ("Sii Sp. z o.o.", "Sii"),
])
def test_short_company(company, short):
    assert ln.short_company(company) == short


def test_three_notes_under_300_with_the_jobs_stack():
    stack = ln.stack_words(["AKS", "Terraform", "Azure DevOps", "Bash"])
    assert stack == "AKS, Terraform and Azure DevOps"
    for company, url in (("EY", "https://careers.ey.com/ey/job/1462596133/?feedId=null"),
                         ("ABN AMRO International Services B.V.",
                          "https://www.werkenbijabnamro.nl/vacature/1"),
                         ("MongoDB", "https://www.mongodb.com/careers/job/?gh_jid=7")):
        for kind in ("peer", "recruiter", "hiring"):
            text = ln.note(ln.DEFAULTS[kind], name="Anna Nowak", role="Azure DevOps Engineer",
                           company=company, link=url, me="Madeshwaran", stack=stack)
            assert len(text) <= ln.NOTE_LIMIT
            assert "http" not in text and "careers page" not in text and "B.V." not in text
    peer = ln.note(ln.DEFAULTS["peer"], name="Anna", role="Azure DevOps Engineer",
                   company="EY", link="", me="M", stack=stack)
    assert "I work as a DevOps engineer on AKS, Terraform and Azure DevOps." in peer
    assert ln.stack_words([]) == ln.DEFAULT_STACK


def test_matched_skills_come_from_the_newest_screening():
    body = ["Screening (V16, 2026-12-01)", "Strong | old | Old Tool",
            "Screening (V16, 2026-12-04)",
            "Strong | Azure Kubernetes Service | AKS (Azure)",
            "Gap | Istio | none",
            "Transferable | Terraform modules | Terraform"]
    assert matched_skills(body) == ["AKS", "Terraform"]
