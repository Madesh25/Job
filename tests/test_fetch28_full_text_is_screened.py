"""FETCH-28 (24 Dec, 9 November jobs) and FETCH-32 part B (Thales): a job whose page holds its
full description does not wait for /jd, is taken by every /screen, and is not set Expired.
Before, its LinkedIn or Adzuna link alone made it "waiting"."""

from datetime import timedelta

from test_telegram_bot import Clock, settings

from jobengine.screen import backlog, runner, waiting
from jobengine.screen.desk import fake_desk
from jobengine.sweep import runner as sweep
from jobengine.sweep.fakes import FAKE_TODAY

FULL = ["Description source: company site", "We run Kubernetes and Terraform on AWS. " * 30]
SNIPPET = ["Description source: adzuna (snippet only)", "Kubernetes, Terraform ..."]
NOTE = "Company site check (2026-09-28): its own site could not be checked. It waits for /jd."


def desk(body, days=4, url="https://www.linkedin.com/jobs/view/4012345678", board="LinkedIn"):
    """The fake LinkedIn job, found `days` days ago, with `body` on its page."""
    d = fake_desk(settings(), FAKE_TODAY, now=Clock())
    d.deps.state = d.state  # one bot_state, as in the real bot
    day = FAKE_TODAY - timedelta(days=days)
    d.repo.rows["li-no-jd"].update({"body": list(body), "URL": url, "Board": board,
                                    "First seen": day, "Swept date": day, "Posted date": day})
    return d


def after_fetch(d, written=()):
    return sweep._find_described(d.repo, d.state, set(written), FAKE_TODAY, 600)


def waits(d):
    return "li-no-jd" in {r.page_id for r in runner.waiting_for_jd(d.repo, d.state)}


def test_a_linkedin_job_with_a_note_and_its_full_text_is_screened():
    d = desk([NOTE, *FULL])
    waiting.note(d.state, ["li-no-jd"], FAKE_TODAY)
    assert waits(d)
    before = runner.work_counts(d.repo, d.state)
    assert after_fetch(d) == 1
    assert not waits(d) and "li-no-jd" not in {r.page_id for r in d.jd_rows(recent=False)}
    after = runner.work_counts(d.repo, d.state)
    assert (after.waiting_jd, after.to_screen) == (before.waiting_jd - 1, before.to_screen + 1)
    # found 4 days ago: the default /screen (today's jobs) takes it all the same
    d.screen_replies("today")
    assert d.repo.rows["li-no-jd"]["Screen verdict"] != "Unscreened"


def test_an_adzuna_job_with_the_full_workday_text_is_screened():
    """Motorola Solutions: the row's link is still the Adzuna one."""
    d = desk([*SNIPPET, *FULL], url="https://www.adzuna.pl/details/5", board="Adzuna")
    assert waits(d)
    after_fetch(d)
    assert not waits(d)


def test_a_job_with_only_a_snippet_still_waits():
    d = desk(SNIPPET, url="https://www.adzuna.pl/details/5", board="Adzuna")
    assert after_fetch(d) == 0 and waits(d)


def test_the_expiry_leaves_a_job_with_its_full_text():
    d = desk(FULL, days=20)  # nothing remembered yet: its page is read before it expires
    d.jd_backlog_tick()
    assert d.repo.rows["li-no-jd"]["Status"] == "New"
    assert "li-no-jd" in waiting.described(d.state) and not waits(d)
    d = desk(SNIPPET, days=20)
    d.jd_backlog_tick()
    assert d.repo.rows["li-no-jd"]["Status"] == "Expired"


def test_pages_written_in_this_fetch_first_and_a_limit():
    from jobengine.bot_state import FakeBotState

    state, read = FakeBotState(), []

    def has_full(page_id):
        read.append(page_id)
        return page_id == "new"

    ids = [f"p{n}" for n in range(100)] + ["new"]
    assert waiting.find_described(state, ids, set(ids), {"new"}, FAKE_TODAY, has_full) == 1
    assert read[0] == "new" and len(read) == waiting.MAX_LOOKS
    read.clear()
    waiting.find_described(state, ids, set(ids), set(), FAKE_TODAY, has_full)
    assert len(read) == 101 - waiting.MAX_LOOKS and "p0" not in read  # not again for a week
    later = FAKE_TODAY + timedelta(days=waiting.LOOK_AGAIN_DAYS)
    read.clear()
    waiting.find_described(state, ids, set(ids), set(), later, has_full)
    assert "p0" in read
    # a screened job is forgotten
    waiting.find_described(state, [], set(), set(), later, has_full)
    assert waiting.described(state) == set()


def test_a_description_from_jd_counts_even_when_screening_fails():
    d = desk([])
    d.screen = lambda ref: "Screening stopped: no AI credit"
    d._save_description("li-no-jd", FULL[1], "pasted")
    assert not waits(d) and backlog.MAX_PER_RUN  # it waits for /screen, not for /jd


def test_a_real_fetch_finds_them():
    from jobengine.sweep.runner import fake_deps, run_sweep

    d = desk(FULL)
    run_sweep(settings(), fake_deps(settings(), repo=d.repo), FAKE_TODAY, state=d.state)
    assert "li-no-jd" in waiting.described(d.state)
