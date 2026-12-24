"""FETCH-18 step 1.2 (23 Dec, DEV): T-Mobile's NoFluffJobs link had 3,299 characters on its
page, but the saved row kept only Adzuna's snippet: the read of saved rows skipped every row
with any text on its page, a snippet or a "Company site check" note included."""

from test_backfill_and_fixes import PAGE, row

from jobengine.notion_repo import FakeJobsRepo
from jobengine.sweep import backfill

LINK = "https://nofluffjobs.com/pl/job/telecom-platform-engineer-t-mobile-polska-warszawa"
SNIPPET = ["Description source: adzuna (snippet only)", "Telecom platform work in Warsaw."]
NOTE = ["Company site check (2026-12-23): T-Mobile Polska's own site could not be checked."]
FULL = ["Description source: nofluffjobs", " ".join(["Kubernetes and Terraform daily."] * 40)]


def test_a_row_with_only_a_snippet_or_a_note_gets_its_page_read():
    repo = FakeJobsRepo([row("snip", "NoFluffJobs", LINK, body=list(SNIPPET)),
                         row("note", "NoFluffJobs", LINK + "-2", body=list(NOTE)),
                         row("full", "NoFluffJobs", LINK + "-3", body=list(FULL))])
    read = []
    filled = backfill.fill_waiting(repo, lambda url: read.append(url) or (url, PAGE), set())
    assert filled == ["Co snip, DevOps Engineer", "Co note, DevOps Engineer"]
    assert LINK + "-3" not in read  # a full description is never read again
    assert repo.rows["snip"]["body"][:2] == SNIPPET  # nothing the row had is lost
    assert any("Kubernetes" in b for b in repo.rows["snip"]["body"][2:])
