"""FETCH-26 parts A and B (24 Dec, your go-live rule: 90% of new jobs with a description):
every /fetch says the rate of the last 7 days, and /jd lists as many waiting jobs as are
needed to reach 90%, best first, each with its link. Made-up jobs, no Notion."""

from datetime import date, timedelta

from test_review_one_at_a_time import make_desk

from jobengine.bot_state import FakeBotState
from jobengine.notion_repo import FakeJobsRepo
from jobengine.screen import backlog
from jobengine.sweep import jd_rate, runner
from jobengine.sweep.fakes import FAKE_TODAY
from jobengine.sweep.models import SweepSummary

TODAY = date(2026, 12, 24)
FULL = ["Description source: company site", " ".join(["Kubernetes and Terraform."] * 60)]


def test_the_count_rechecks_and_keeps_seven_days():
    state = FakeBotState()
    jd_rate.record(state, TODAY - timedelta(days=8), 5, ["old"])  # outside the 7 days
    jd_rate.record(state, TODAY - timedelta(days=1), 3, ["a", "b", "c"])
    jd_rate.record(state, TODAY, 1, ["d"])
    assert jd_rate.counts(state, TODAY) == (4, 8)
    now = {"a": True, "b": False, "c": None}  # a got one, b still none, c was deleted
    assert jd_rate.recheck(state, TODAY, lambda pid: now.get(pid, False)) == 1
    assert jd_rate.counts(state, TODAY) == (5, 7)
    jd_rate.mark_full(state, "d")  # saved with /jd
    assert jd_rate.counts(state, TODAY) == (6, 7)
    assert "old" not in str(state.get(jd_rate.KEY))


def test_a_failed_read_keeps_the_job_and_the_limit_holds():
    state = FakeBotState()
    jd_rate.record(state, TODAY, 0, [f"p{n}" for n in range(5)])

    def broken(pid):
        raise RuntimeError("Notion 502")

    assert jd_rate.recheck(state, TODAY, broken) == 0
    assert jd_rate.counts(state, TODAY) == (0, 5)
    reads = []
    jd_rate.recheck(state, TODAY, lambda pid: reads.append(pid) or True, limit=2)
    assert len(reads) == 2 and jd_rate.counts(state, TODAY) == (2, 5)


def test_the_fetch_line_and_what_is_needed():
    assert jd_rate.needed(37, 89) == 44 and jd_rate.percent(37, 89) == 41
    assert jd_rate.needed(9, 10) == 0 and jd_rate.needed(0, 0) == 0
    assert jd_rate.line(3, 10, 37, 89) == (
        "Descriptions: 3 of 10 new jobs. Last 7 days: 41% (37 of 89). Go-live needs 90%. "
        "44 more with a description reach it (/jd lists them).")
    assert jd_rate.line(9, 9, 90, 100).endswith("Go-live needs 90%. The go-live line is "
                                                "reached.")


def test_every_fetch_counts_and_says_the_rate():
    repo = FakeJobsRepo([
        {"page_id": "a", "Company": "Acme", "Role": "SRE", "body": list(FULL)},
        {"page_id": "b", "Company": "Bayer", "Role": "Cloud Engineer", "Status": "New",
         "body": ["Company site check (2026-12-24): Bayer's own site could not be checked."]},
    ])
    state = FakeBotState()
    jd_rate.record(state, TODAY - timedelta(days=1), 2, ["old-waiting"])
    repo.rows["old-waiting"] = {"Company": "Odra", "Role": "SRE", "Status": "New",
                                "body": list(FULL)}  # filled since: counts now
    summary = SweepSummary()
    runner._new_descriptions(summary, repo, {"a": "Acme, SRE", "b": "Bayer, Cloud Engineer"},
                             {}, 600)
    runner._description_rate(summary, repo, state, TODAY, 600)
    assert summary.new_without_ids == ["b"]
    assert (summary.rate_full, summary.rate_total) == (4, 5)
    assert ("📄 Descriptions: 1 of 2 new jobs. Last 7 days: 80% (4 of 5). Go-live needs 90%. "
            "1 more with a description reach it (/jd lists them).") in summary.short_text()
    assert "Descriptions: 1 of 2 new jobs." in summary.friendly_text()


def test_jd_lists_as_many_as_reach_ninety_percent_with_links():
    d = make_desk()
    waiting = [r.page_id for r in d.jd_rows(backlog.TOP_BOARD)]
    assert waiting  # the fake LinkedIn job waits for its description
    jd_rate.record(d.state, FAKE_TODAY, 8, [f"w{n}" for n in range(12)])  # 8 of 20: 40%
    assert d.jd_top() == 10  # 18 of 20 is 90%
    [menu] = d.jd("")
    assert ("Last 7 days: 40% of the new jobs have a description (8 of 20). 10 more reach "
            "the 90% go-live line: send /jd <company link> for the jobs below.") in menu.text
    assert "https://www.linkedin.com/jobs/view/4012345678" in menu.text  # each with its link
    jd_rate.record(d.state, FAKE_TODAY, 200, [])
    assert d.jd_top() == backlog.TOP  # the line is reached: the usual top 5
    assert "The 90% go-live line is reached." in d.jd("")[0].text


def test_a_description_saved_with_jd_counts_at_once():
    d = make_desk()
    jd_rate.record(d.state, FAKE_TODAY, 0, ["li-no-jd"])
    d.jd("https://www.linkedin.com/jobs/view/4012345678")
    d.captures.save(d.captures.add(d.captures.get(), "Northwind Cloud runs Kubernetes. " * 30))
    d.done()
    assert jd_rate.counts(d.state, FAKE_TODAY) == (1, 1)
