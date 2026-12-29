"""RESUME-05 (14 Dec, resume test): State Street runs on Microsoft Azure; its resume led with
Cloud (GCP) and Cloud (AWS) and kept Azure under "Also worked with". The job's main cloud
leads your clouds in the main table; only the order changes."""

import pytest
from resume_helpers import master, plan

from jobengine.resume import gate
from jobengine.resume.builder import lead_cloud, main_cloud

M = master()
AZURE = ("The platform is built on Microsoft Azure and Kubernetes. Familiarity with Azure "
         "services. Tools: GitHub, Azure DevOps. Some AWS is a plus.")


def labels(rows):
    return [r.label for r in rows]


def items(p):
    return sorted(i for r in p.skills_main + p.skills_also for i in r.items)


@pytest.mark.parametrize(("jd", "cloud"), [
    (AZURE, "azure"),
    ("At least one major cloud platform (AWS, Azure, or Google Cloud). Azure DevOps.", None),
    ("CI/CD with Azure DevOps Pipelines and Azure Boards", None),
    ("Amazon Web Services, EKS and AWS Lambda; GCP is a plus", "aws"),
    ("Google Cloud Platform", "gcp"),
    ("Linux and Ansible", None), ("", None)])
def test_the_jobs_main_cloud(jd, cloud):
    assert main_cloud(jd) == cloud


def test_azure_leads_the_clouds_for_an_azure_job():
    p = plan(M)
    before = items(p)
    clouds = [n for n in labels(p.skills_main) if n.startswith("Cloud")]
    at = labels(p.skills_main).index(clouds[0])
    lead_cloud(p, AZURE)
    assert labels(p.skills_main)[at:at + 1 + len(clouds)] == ["Azure", *clouds]
    assert "Azure" not in labels(p.skills_also)
    assert items(p) == before  # nothing added, nothing lost
    assert "Azure row to main table" in gate.summarise(M, p).skills
    lead_cloud(p, AZURE)
    assert labels(p.skills_main).count("Azure") == 1


def test_the_jobs_cloud_comes_before_the_others_in_the_main_table():
    p = plan(M)
    aws = next(r for r in p.skills_main if r.label == "Cloud (AWS)")
    p.skills_main.remove(aws)
    p.skills_main.append(aws)
    lead_cloud(p, "AWS, AWS and once Azure")
    names = labels(p.skills_main)
    assert names.index("Cloud (AWS)") < names.index("Cloud (GCP)")
    assert "Azure" in labels(p.skills_also)


def test_nothing_changes_without_one_main_cloud():
    p = plan(M)
    lead_cloud(p, "AWS, Azure, or Google Cloud")
    assert p == plan(M)
    lead_cloud(p, "AWS only")  # it leads already
    assert p == plan(M)


def test_also_worked_with_keeps_a_row():
    azure = [(r.label, list(r.items)) for r in M.skills_also if r.label == "Azure"]
    p = plan(M, skills_also=azure)
    lead_cloud(p, AZURE)
    assert labels(p.skills_also) == ["Azure"]


def test_a_row_that_only_holds_a_cloud_tool_is_not_a_cloud_row():
    p = plan(M, skills_also=[("Azure DevOps", ["Harbor"]), ("Databases", ["Oracle"])])
    lead_cloud(p, AZURE)
    assert labels(p.skills_also) == ["Azure DevOps", "Databases"]
