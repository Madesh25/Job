"""FETCH-07 (15 Dec): IrishJobs rows saved before FETCH-04 (#543) still held the mail tracking
link, in the URL column or an "Earlier link" line. One pass in /fetch tidies them; nothing is
opened, and a row with the company's own link keeps it."""

from jobengine.bot_state import FakeBotState
from jobengine.notion_repo import FakeJobsRepo
from jobengine.sweep import tidy_links

CLICK = "https://click.irishjobs.ie/f/a/LHKRxDHu-9p1slEN_EGGgQ~~/AAAmIhA~/m7D5J5bXVS7Zvxd~~"
OWN = "https://www.reperiohumancapital.com/job/252948/devops-engineer"


def row(page_id, url, body=(), board="IrishJobs.ie", role="DevOps Engineer"):
    return {"page_id": page_id, "Company": f"Co {page_id}", "Role": role, "Board": board,
            "URL": url, "body": list(body)}


def test_old_tracking_links_are_tidied_once():
    repo = FakeJobsRepo([
        row("a", CLICK, role="Site Reliability Engineer"),
        row("b", OWN, body=[f"Earlier link (IrishJobs.ie): {CLICK}", "Description source: x"]),
        row("c", "https://www.irishjobs.ie/jobs/cloud-engineer?sort=2"),
        row("d", "https://click.example.com/x", board="LinkedIn"),
    ])
    state = FakeBotState()
    result = tidy_links.run(repo, state)
    assert repo.rows["a"]["URL"] == \
        "https://www.irishjobs.ie/jobs/site-reliability-engineer?sort=2"
    assert repo.rows["b"]["URL"] == OWN  # the company's own link stays
    assert repo.rows["b"]["body"] == [
        "Earlier link (IrishJobs.ie): its mail tracking link, left out (FETCH-07)",
        "Description source: x"]
    assert repo.rows["c"]["URL"].endswith("cloud-engineer?sort=2")  # already clean
    assert repo.rows["d"]["URL"] == "https://click.example.com/x"  # another board: not here
    assert (result.urls, result.lines, result.failed) == (["Co a, Site Reliability Engineer"], 1,
                                                          0)
    assert tidy_links.done(state)
    repo.rows["a"]["URL"] = CLICK
    assert tidy_links.run(repo, state).urls == []  # done: not again
    assert repo.rows["a"]["URL"] == CLICK


def test_a_row_that_fails_is_tried_at_the_next_fetch():
    class Down(FakeJobsRepo):
        def update(self, page_id, props):
            raise RuntimeError("Notion 503")

    state = FakeBotState()
    result = tidy_links.run(Down([row("a", CLICK)]), state)
    assert result.failed == 1 and not tidy_links.done(state)
