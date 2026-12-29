"""FETCH-36 part A (28 Dec): "DevOps Engineer (Azure)" and "DevOps Engineer (AWS)" counted as one
job for an Adzuna row, because words in brackets are left out of the main words. Reperio has
both. The platforms two titles name must agree. Made-up company "Dune Data"."""

import pytest
from test_fetch23a_adzuna_titles import JOB, adzuna_row, run
from test_job_links import CAREERS, careers_page, job_page

from jobengine.sweep import job_links

TEXT = "You run our platform in Amsterdam with Terraform and pipelines for product teams. " * 15


@pytest.mark.parametrize("a, b, same", [
    ("DevOps Engineer (Azure)", "DevOps Engineer (AWS)", False),
    ("DevOps Engineer - Azure", "DevOps Engineer | AWS", False),
    ("DevOps Engineer: Kubernetes", "DevOps Engineer (Azure)", False),
    ("DevOps Engineer (Azure)", "DevOps Engineer (Microsoft Azure)", True),
    ("DevOps Engineer (GCP)", "DevOps Engineer | Google Cloud", True),
    ("DevOps Engineer (AWS/Azure)", "DevOps Engineer (Azure)", True),
    ("DevOps Engineer (Azure)", "DevOps Engineer", True),  # one says nothing: as before
    ("Cloud Platform Engineer (P-3)", "Azure Cloud Platform Engineer | Digital", True),
])
def test_the_platforms_must_agree(a, b, same):
    assert job_links.loose_title(a, b) is same and job_links.loose_title(b, a) is same


def test_the_aws_job_is_not_taken_for_the_azure_row():
    aws = ("DevOps Engineer (AWS)", "Amsterdam, Netherlands", JOB)
    azure = ("DevOps Engineer (Azure)", "Amsterdam, Netherlands", "https://x.example/azure")
    pages = {JOB: job_page("DevOps Engineer (AWS)", text=TEXT),
             "https://x.example/azure": job_page("DevOps Engineer (Azure)", text=TEXT)}
    row = adzuna_row("DevOps Engineer | Microsoft Azure, Hybrid")
    _d, result = run([row], [aws], pages=pages)
    assert result.labels == []
    d, result = run([row], [aws, azure], pages=pages)  # both open: the right one
    assert len(result.labels) == 1 and d.repo.rows["p0"]["URL"] == "https://x.example/azure"


@pytest.mark.parametrize("shown, page_title", [
    ("DevOps Engineer | AWS", "DevOps Engineer | AWS"),  # on the list already
    ("DevOps Engineer", "DevOps Engineer | AWS")])  # only the job's own page says it
def test_a_link_or_page_that_names_the_other_platform_is_not_taken(shown, page_title):
    job = "https://www.dunedata.com/careers/devops-engineer"
    page = careers_page((job, shown), ("/data", "Data Engineer"), ("/qa", "QA Engineer"))
    for title, found in ((page_title, 0), (page_title.replace("AWS", "Azure"), 1)):
        html = job_page("DevOps Engineer", text=TEXT).replace(
            "<title>DevOps Engineer | Dune Data Careers", f"<title>{title} | Dune Data")
        assert title in html
        listed = page.replace("AWS", "Azure") if found else page
        _d, result = run([adzuna_row("DevOps Engineer: Azure Landing Zones")],
                         pages={CAREERS: listed, job: html}, careers={"dune data": CAREERS})
        assert len(result.labels) == found, title
