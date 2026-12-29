"""FETCH-18 step 3 (23 Dec): the /fetch summary says "full description for X of Y new jobs",
with the reason for each new job without one."""

from jobengine.notion_repo import FakeJobsRepo
from jobengine.sweep import runner
from jobengine.sweep.models import SweepSummary

FULL = ["Description source: company site", " ".join(["Kubernetes and Terraform."] * 60)]


def test_full_descriptions_of_new_jobs_and_the_reasons():
    repo = FakeJobsRepo([
        {"page_id": "a", "Company": "Acme", "Role": "SRE", "body": list(FULL)},
        {"page_id": "b", "Company": "Bayer", "Role": "Cloud Engineer",
         "body": ["Company site check (2026-12-23): Bayer's own site could not be checked."]},
        {"page_id": "c", "Company": "Cyclad", "Role": "Cloud Engineer",
         "body": ["Description source: adzuna (snippet only)", "Short."]},
    ])
    summary = SweepSummary()
    labels = {"a": "Acme, SRE (Kraków)", "b": "Bayer, Cloud Engineer (Warszawa)",
              "c": "Cyclad, Cloud Engineer (Warszawa)"}
    runner._new_descriptions(summary, repo, labels,
                             {"b": "its job list did not answer the bot (HTTP 429)"}, 600)
    assert (summary.new_checked, summary.new_full) == (3, 1)
    assert summary.new_without == [
        "Bayer, Cloud Engineer (Warszawa): its job list did not answer the bot (HTTP 429)",
        "Cyclad, Cloud Engineer (Warszawa): no full description on its page"]
    short = summary.short_text()
    assert "Descriptions: 1 of 3 new jobs. Go-live needs 90%." in short  # FETCH-26 A
    assert "2 new job(s) without a full description wait for /jd" in short
    full = summary.friendly_text()
    assert "- Bayer, Cloud Engineer (Warszawa): its job list did not answer the bot" in full
