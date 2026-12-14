"""JD-01 (14 Dec): /jd with the LinkedIn link of a job the bot had listed itself (EY, Junior
Cloud Engineer/DevOps) said "This job is not in Notion yet" and asked for the company and
role: a paste would have made a second row. A job from an alert mail is saved with the posting
ID "gmail:<id>", and /jd only looked for "linkedin:<id>"."""

import pytest
from test_review_one_at_a_time import make_desk

LINK = "https://www.linkedin.com/jobs/view/4500507193/"


def alert_row(d, **changes):
    pid = next(iter(d.repo.rows))
    d.repo.rows[pid].update({"URL": LINK, "Posting IDs": "gmail:4500507193", **changes})
    return pid


@pytest.mark.parametrize("link", [
    LINK, LINK.rstrip("/"), LINK + "?trk=email",
    "https://www.linkedin.com/comm/jobs/view/4500507193/?trackingId=abc",
    "https://www.linkedin.com/jobs/search/?currentJobId=4500507193"])
def test_jd_finds_the_alert_job_by_its_link(link):
    d = make_desk()
    pid = alert_row(d)
    count = len(d.repo.rows)
    text = d.jd(link)[0].text
    assert "not in Notion yet" not in text and "Collecting the job description" in text
    assert d.captures.get().page_id == pid
    assert len(d.repo.rows) == count


def test_also_when_the_row_moved_to_the_companys_own_link():
    d = make_desk()
    pid = alert_row(d, URL="https://careers.example.com/job/1")
    assert d._find(LINK).page_id == pid


def test_another_linkedin_job_is_still_a_new_one():
    d = make_desk()
    alert_row(d)
    assert d._find("https://www.linkedin.com/jobs/view/4500507194/") is None
