"""F26-05 (7 Dec, Full test 1 B-06): /jd with the Adzuna link a job came in with said "This
job is not in Notion yet": the 7 Dec /fetch had replaced the row's URL with the NoFluffJobs
link (a better one). The row keeps the posting ID of every board, so the old link finds it."""

from test_review_one_at_a_time import make_desk

from jobengine.screen.runner import find_row, link_posting_refs

ADZUNA = "https://www.adzuna.pl/details/5914998945?utm_medium=api"
NOFLUFF = "https://nofluffjobs.com/pl/job/devops-engineer-acme-krakow"


def moved_row(d):
    pid = next(iter(d.repo.rows))
    d.repo.rows[pid].update({"URL": NOFLUFF,
                             "Posting IDs": "adzuna:5914998945, nofluffjobs:ABC12"})
    return pid


def test_links_name_their_posting_ids():
    assert link_posting_refs(ADZUNA) == ["adzuna:5914998945"]
    assert link_posting_refs("https://www.adzuna.nl/land/ad/123?se=x") == ["adzuna:123"]
    assert link_posting_refs("https://www.mongodb.com/careers/job/?gh_jid=8349259") == [
        "ats:8349259"]
    assert link_posting_refs("https://job-boards.greenhouse.io/mongodb/jobs/8349259") == [
        "ats:8349259"]
    assert link_posting_refs("https://www.linkedin.com/jobs/view/4012345678/") == [
        "linkedin:4012345678", "gmail:4012345678"]
    assert link_posting_refs("https://careers.example.com/job/1") == []


def test_the_older_boards_link_finds_the_row():
    d = make_desk()
    pid = moved_row(d)
    assert find_row(d.repo, NOFLUFF).page_id == pid
    assert find_row(d.repo, ADZUNA).page_id == pid


def test_jd_with_the_older_link_opens_the_row():
    d = make_desk()
    pid = moved_row(d)
    text = d.jd(ADZUNA)[0].text
    assert "not in Notion yet" not in text
    assert d.captures.get().page_id == pid
