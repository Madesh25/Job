"""SCREEN-09 (15 Dec, 05:03 IST, also 14 Dec 21:52): after each /fetch /status said "7 to
screen, 145 waiting"; /screen screened 1 and the other 6 waited for /jd again (0 to screen,
151 waiting). The /fetch had written a short piece of their advert, and every row with any new
text stopped waiting. A row now stops waiting only with a full description on its page."""

from datetime import date

from jobengine.bot_state import FakeBotState
from jobengine.notion_repo import FakeJobsRepo
from jobengine.screen import waiting
from jobengine.sweep import backfill

TODAY = date(2026, 12, 15)
FULL = " ".join(["Kubernetes, Terraform and AWS every day in our platform team."] * 20)


def row(page_id, body):
    return {"page_id": page_id, "Company": f"Co {page_id}", "Role": "DevOps Engineer",
            "Board": "LinkedIn", "URL": "https://www.linkedin.com/jobs/view/1",
            "Country": "Poland", "Screen verdict": "Unscreened", "body": body}


def test_only_a_full_description_takes_the_jd_mark_off():
    repo = FakeJobsRepo([
        row("snippet", ["Description source: Adzuna (snippet only)", "Run our cloud."]),
        row("full", ["Description source: company site", FULL]),
        row("pasted", [FULL]),  # an old /jd paste: no source line, long
        row("short", ["Description source: Jooble", "Run our cloud."]),
    ])
    state = FakeBotState()
    waiting.note(state, ["snippet", "full", "pasted", "short"], TODAY)
    with_body = {"snippet", "full", "pasted", "short"}  # this /fetch wrote text to all four
    backfill.fill_waiting(repo, lambda url: (url, ""), with_body, state=state, today=TODAY,
                          full_min=600)
    assert sorted(waiting.noted(state)) == ["short", "snippet"]  # still wait for /jd


def test_a_page_that_cannot_be_read_keeps_waiting():
    class Down(FakeJobsRepo):
        def read_body(self, page_id):
            raise RuntimeError("Notion 503")

    repo = Down([row("full", ["Description source: company site", FULL])])
    state = FakeBotState()
    waiting.note(state, ["full"], TODAY)
    backfill.fill_waiting(repo, lambda url: (url, ""), {"full"}, state=state, today=TODAY)
    assert list(waiting.noted(state)) == ["full"]
