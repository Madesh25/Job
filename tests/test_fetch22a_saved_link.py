"""FETCH-22 part A (24 Dec): a job's text already reached the bot and was lost. A NoFluffJobs
copy with the full text (Devire, Sii, Reply Polska) was dropped because the row's page held
a snippet or a "Company site check" note; the saved links of the newest jobs wait behind the
old pile; and the note "its page could not be read" did not say why (Capgemini)."""

from datetime import date

from test_job_links import BOARDS, CAREERS, deps, list_page, row

from jobengine.notion_repo import FakeJobsRepo
from jobengine.settings import load_settings
from jobengine.sweep import backfill, fakes, job_links
from jobengine.sweep.models import RawPosting, SourceResult
from jobengine.sweep.runner import SweepDeps, run_sweep

S = load_settings("local", {})
TODAY = date(2026, 10, 1)  # the fixtures' strategy date allows a /fetch on this day
FULL = ("We run Kubernetes and Terraform on Azure for a bank. You build CI/CD in GitLab and "
        "keep the platform healthy. " * 10)
NOTE = ("Company site check (2026-11-23): Devire own site could not be checked (no job list "
        "found on its site, or the site did not answer).")


def sweep(rows, posting):
    repo = FakeJobsRepo(rows)
    deps_ = SweepDeps(
        config=fakes.config, companies=lambda: [], repo=repo,
        gmail=lambda: SourceResult("gmail"), adzuna=lambda: SourceResult("adzuna"),
        ats=lambda companies, keep, state=None: SourceResult("ats"),
        nofluffjobs=lambda: SourceResult("nofluffjobs", postings=[posting]))
    summary = run_sweep(S, deps_, TODAY, sources=("gmail", "adzuna", "nofluffjobs", "ats"))
    assert not summary.blocked
    return repo


def nfj(description=FULL, snippet=False):
    return RawPosting(source="nofluffjobs", board="NoFluffJobs", title="DevOps Engineer",
                      company="Devire", location_text="Warszawa",
                      url="https://nofluffjobs.com/pl/job/devops-engineer-devire-warszawa",
                      posting_id="ABC123", description=description,
                      description_is_snippet=snippet)


def alert_row(refs="gmail:4491908422", body=(NOTE,)):
    return {"page_id": "devire", "Company": "Devire", "Role": "DevOps Engineer",
            "City": "Warszawa", "Country": "Poland", "Board": "LinkedIn",
            "URL": "https://www.linkedin.com/jobs/view/4491908422",
            "Dedupe key": "devire|devops engineer|warszawa", "Posting IDs": refs,
            "Times seen": 1, "First seen": date(2026, 9, 28), "Status": "New",
            "Screen verdict": "Unscreened", "body": list(body)}


def test_a_full_copy_is_kept_on_a_row_with_only_a_note():
    repo = sweep([alert_row()], nfj())
    body = repo.rows["devire"]["body"]
    assert body[0] == NOTE
    assert any(b.startswith("Description source: nofluffjobs") for b in body)
    assert any("We run Kubernetes and Terraform on Azure" in b for b in body)
    assert "nofluffjobs:ABC123" in repo.rows["devire"]["Posting IDs"]


def test_a_full_copy_replaces_an_adzuna_snippet():
    snippet = ["Description source: adzuna (snippet only)", "Kubernetes, Terraform, Azure..."]
    repo = sweep([alert_row("gmail:1, adzuna:2", snippet)], nfj())
    assert any("We run Kubernetes" in b for b in repo.rows["devire"]["body"][2:])


def test_a_row_with_its_full_text_or_a_snippet_copy_is_left_alone():
    full = ["Description source: company site", FULL]
    repo = sweep([alert_row(body=full)], nfj())
    assert not any(b.startswith("Description source: nofluffjobs")
                   for b in repo.rows["devire"]["body"])  # (old texts may be tidied: DEV)
    repo = sweep([alert_row()], nfj("Kubernetes and Azure.", snippet=True))
    assert repo.rows["devire"]["body"] == [NOTE]  # a snippet still only fills an empty page


def test_saved_links_of_the_newest_jobs_are_read_first():
    rows = [{"page_id": f"old{n}", "Company": f"Old {n}", "Role": "SRE",
             "URL": f"https://jobs.example.com/old{n}", "Screen verdict": "Unscreened",
             "First seen": date(2026, 9, 1)} for n in range(5)]
    rows.append({"page_id": "new", "Company": "Reply Polska", "Role": "DevOps Engineer",
                 "URL": "https://nofluffjobs.com/pl/job/devops-engineer-reply",
                 "Screen verdict": "Unscreened", "First seen": date(2026, 9, 30)})
    read = []

    def page(url):
        read.append(url)
        raise job_links.http.HttpError("GET failed: HTTP 404", 404)

    backfill.fill_waiting(FakeJobsRepo(rows), page, set(), max_pages=1)
    assert read == ["https://nofluffjobs.com/pl/job/devops-engineer-reply"]


def test_the_note_says_why_the_page_could_not_be_read():
    page = list_page("DevOps Engineer", "Data Engineer", "QA Engineer")
    d = deps([row()], pages={CAREERS: page}, careers={"dune data": CAREERS})
    job_links.run(d, BOARDS)
    assert ("the job is on its job list, but its page could not be read (HTTP 404)"
            in d.repo.rows["p0"]["body"][-1])
