"""P8 / F25-21 (4 Dec, DEV): /contacts with EY's job link without ?feedId=...&utm_... saved
"Ey, Azure DevOps Engineer" as a new job, 12 minutes after the same job was approved."""

from jobengine.mail.fill import job_link, same_job_key
from jobengine.notion_repo import FakeJobsRepo
from jobengine.screen.add_link import company_from_host
from jobengine.screen.runner import find_row

EY = "https://careers.ey.com/ey/job/Wroclaw-Azure-DevOps-Engineer/1462596133/"


def test_tracking_parts_are_not_part_of_the_job():
    assert job_link(EY + "?feedId=12345&utm_source=linkedin&utm_medium=x") == EY
    assert same_job_key("https://boards.greenhouse.io/acme/jobs/1?gh_src=abc") == (
        same_job_key("https://boards.greenhouse.io/acme/jobs/1/"))
    assert "gh_src" in job_link("https://boards.greenhouse.io/acme/jobs/1?gh_src=abc")
    assert job_link("https://boards.greenhouse.io/acme?gh_jid=77") == (
        "https://boards.greenhouse.io/acme?gh_jid=77")  # the job's own id stays


def test_the_short_link_finds_the_existing_job():
    repo = FakeJobsRepo([{"page_id": "ey", "Company": "EY", "Role": "Azure DevOps Engineer",
                          "URL": EY + "?feedId=12345&utm_source=linkedin"}])
    assert find_row(repo, EY).page_id == "ey"
    assert find_row(repo, EY.rstrip("/")).page_id == "ey"  # without the trailing slash too


def test_a_two_letter_company_is_written_in_capitals():
    assert company_from_host(EY) == "EY"
    assert company_from_host("https://sii.pl/en/job-ads/id/38180/") == "Sii"
