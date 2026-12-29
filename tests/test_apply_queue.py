"""Auto-apply step 4 (Autopilot H8, 25 Oct): the queue, 50 a day since 27 Oct, 3 forms at a
time, the laptop first ("Is your laptop on?") and Cloud Run after 15 minutes."""

import threading
import time
from datetime import datetime, timedelta, timezone

from test_telegram_bot import Clock, settings

from jobengine.apply import queue
from jobengine.bot_state import FakeBotState
from jobengine.config_store import ConfigStore
from jobengine.screen.desk import Reply, fake_desk
from jobengine.sweep.fakes import FAKE_TODAY

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 10, 1, 22, 0, tzinfo=IST)
CONFIG = ConfigStore.from_values({})


def test_fifty_a_day_and_no_job_twice():
    state = FakeBotState()  # 50 since 27 Oct (was 30)
    assert queue.add(state, CONFIG, [f"j{n}" for n in range(60)], NOW) == (50, 0)
    assert queue.add(state, CONFIG, ["j99"], NOW) == (0, 0)  # today's 50 are used
    assert queue.add(state, CONFIG, ["j0", "new"], NOW + timedelta(days=1)) == (1, 49)
    small = ConfigStore.from_values({"apply.daily_limit": "2"})
    assert queue.add(FakeBotState(), small, ["a", "b", "c"], NOW) == (2, 0)


def test_take_three_and_a_stopped_worker_frees_its_jobs():
    state = FakeBotState()
    queue.add(state, CONFIG, ["a", "b", "c", "d"], NOW)
    assert queue.take(state, "laptop", NOW) == ["a", "b", "c"]
    assert queue.waiting(state, NOW) == ["d"]
    queue.finish(state, "a")
    later = NOW + queue.LEASE + timedelta(minutes=1)
    assert queue.waiting(state, later) == ["b", "c", "d"]  # b and c were never finished


def test_the_laptop_first_then_cloud_run():
    state = FakeBotState()
    assert queue.cloud_decision(state, NOW) == "none"
    queue.add(state, CONFIG, ["a"], NOW)
    queue.laptop_seen(state, NOW)
    assert queue.cloud_decision(state, NOW + timedelta(minutes=5)) == "laptop"
    later = NOW + timedelta(minutes=30)
    assert queue.cloud_decision(state, later) == "ask"
    queue.asked(state, later)
    assert queue.cloud_decision(state, later + timedelta(minutes=5)) == "wait"
    queue.answer(state, True)
    assert queue.cloud_decision(state, later + timedelta(minutes=10)) == "wait"
    assert queue.cloud_decision(state, later + timedelta(minutes=16)) == "cloud"
    queue.answer(state, False)
    assert queue.cloud_decision(state, later + timedelta(minutes=1)) == "cloud"


def test_never_more_than_three_browsers_at_once():
    busy, most, lock = [0], [0], threading.Lock()

    def fill(job):
        with lock:
            busy[0] += 1
            most[0] = max(most[0], busy[0])
        time.sleep(0.05)
        with lock:
            busy[0] -= 1
        if job == "bad":
            raise RuntimeError("form broke")
        return job.upper()

    got = queue.run_parallel(["a", "b", "bad", "c", "d"], fill)
    assert most[0] <= queue.PARALLEL
    assert got[:2] == ["A", "B"] and isinstance(got[2], RuntimeError)


def test_auto_submit_stays_off_until_enough_approved_runs():
    assert queue.submit_status(CONFIG, 3, 0) == ("Auto-submit: off (dry runs only): 3 of 10 dry "
                                                 "runs approved.")
    assert "1 marked wrong" in queue.submit_status(CONFIG, 12, 1)
    assert queue.submit_status(CONFIG, 10, 0).startswith(
        "Auto-submit: ready (10 dry runs approved, none wrong lately). Set Notion Config "
        "apply.submit = true")


def make_desk(webhook=False, approved=4):
    s = settings()
    if webhook:
        s = s.model_copy(update={"bot_mode": "webhook"})
    d = fake_desk(s, FAKE_TODAY, now=Clock())
    d._track_now = lambda: NOW
    for n, page_id in enumerate(list(d.repo.rows)[:4]):
        # APPLY-25: only a form the bot can fill is queued
        d.repo.rows[page_id].update({"Status": "Resume built",
                                     "URL": f"https://jobs.lever.co/dune/{n}"})
        # APPLY-03: only a job whose resume you approved is queued
        # APPLY-11: an approved resume has a file the bot can open (a Drive file here)
        d.resume.resume_log.create({"Job": [page_id], "Revision": 1, "File": f"drive-{n}",
                                    "Approved": n < approved}, [])
    d.dry_run_job = lambda ref, form_url=None, submit=False: [Reply(f"dry run {ref}")]
    return d


def test_the_laptop_bot_fills_three_per_tick():
    d = make_desk()
    [head] = d.autoapply_command("")
    assert head.text.startswith("Queued 4 job(s) to fill (submitted only when auto-submit is "
                                "on, else a dry run); 46 more allowed today.")
    assert "Auto-submit: off (dry runs only): 0 of 10" in head.text
    assert len(d.autoapply_tick()) == 3
    assert len(d.autoapply_tick()) == 1
    assert d.autoapply_tick() == []


def test_cloud_run_asks_about_the_laptop():
    d = make_desk(webhook=True)
    d.autoapply_command("")
    [ask] = d.autoapply_tick()
    assert ask.text.startswith("💻 Is your laptop on? 4 job(s) wait")
    assert [data for _, data in ask.buttons] == ["lp:yes", "lp:no"]
    assert d.autoapply_tick() == []  # waiting for the answer
    assert d.tap("lp:no")[0].text.startswith("OK: Cloud Run fills them now")
    assert len(d.autoapply_tick()) == 3


def test_nothing_queued_and_auto_off_touches_nothing():
    """26 Oct: the tick wrote Bot State every few minutes and a Notion 500 became an alert."""
    d = make_desk()
    calls = []
    d.state.get = lambda key: calls.append(("get", key)) or None
    d.state.set = lambda key, value: calls.append(("set", key))
    assert d.autoapply_tick() == []
    assert calls == [("get", queue.KEY)]


def test_a_job_filled_once_is_not_queued_again():
    """16 Nov, Claude's /autoapply test on real forms: a dry run leaves the job "Resume built",
    so the next /autoapply, and every tick with apply.auto = true, queued and filled the same
    jobs again (5 forms every few minutes, up to the 50 a day)."""
    state = FakeBotState()
    queue.add(state, CONFIG, ["a", "b"], NOW)
    for job in queue.take(state, "laptop", NOW):
        queue.finish(state, job)
    assert queue.add(state, CONFIG, ["a", "b", "c"], NOW) == (1, 47)  # only the new job
    later = NOW + timedelta(days=1)
    assert queue.add(state, CONFIG, ["a", "b"], later) == (0, 50)
    # Auto-submit opened since their dry run: one more run each, which may submit.
    assert queue.add(state, CONFIG, ["a", "b"], later, gate_open=True) == (2, 48)
    assert queue.take(state, "laptop", later) == ["c", "a", "b"]
    for job in ("a", "b"):
        queue.finish(state, job, gate_open=True)
    assert queue.add(state, CONFIG, ["a", "b"], later, gate_open=True) == (0, 48)


def test_auto_apply_fills_each_job_once():
    d = make_desk()
    d.deps.config = lambda: ConfigStore.from_values({"apply.auto": "true"})
    assert len(d.autoapply_tick()) == 3
    assert len(d.autoapply_tick()) == 1
    assert d.autoapply_tick() == []
    assert d.autoapply_command("")[0].text.startswith("Queued 0 job(s)")


def test_a_built_resume_you_did_not_approve_is_not_queued():
    """APPLY-03 (9 Dec, final test, your choice a): /dryrun Zinkworks, InterSystems and OPP
    all said "no approved resume for this job": /autoapply queued every Resume built job,
    while the form bot attaches only an approved resume."""
    d = make_desk(approved=1)
    [head] = d.autoapply_command("")
    assert head.text.startswith("Queued 1 job(s) to fill")
    assert "3 built resume(s) wait for your Approve resume: not queued" in head.text
    [status] = d.autoapply_command("status")
    assert "3 built resume(s) wait for your Approve resume" in status.text


def test_no_approved_resume_means_nothing_to_queue():
    d = make_desk(approved=0)
    assert d._apply_ready() == ([], 4)  # the auto-apply tick queues from this list too


def test_jobs_queued_before_the_approval_rule_are_dropped_not_filled():
    """APPLY-04 (9 Dec retest): /autoapply status said "15 waiting" after APPLY-03: the jobs
    queued before it stayed, and the tick would fill them without their CV."""
    d = make_desk(approved=1)
    queue.add(d.state, CONFIG, list(d.repo.rows)[:4], NOW)  # queued before APPLY-03
    assert len(queue.waiting(d.state, NOW)) == 4
    replies = d.autoapply_tick()
    assert len(replies) == 1  # only the job whose resume you approved
    assert queue.waiting(d.state, NOW) == []
    assert d.autoapply_tick() == []


def test_autoapply_status_says_what_it_dropped():
    d = make_desk(approved=1)
    queue.add(d.state, CONFIG, list(d.repo.rows)[:4], NOW)
    [status] = d.autoapply_command("status")
    assert "Removed 3 queued job(s) whose resume you have not approved" in status.text
    assert "\n1 waiting:" in status.text
    [again] = d.autoapply_command("status")
    assert "Removed" not in again.text


def test_prune_keeps_taken_and_done_jobs():
    state = FakeBotState()
    queue.add(state, CONFIG, ["a", "b", "c"], NOW)
    queue.take(state, "laptop", NOW, 1)  # "a" is being filled
    assert queue.prune(state, ["b"]) == ["c"]
    assert queue.waiting(state, NOW) == ["b"]
    assert queue.prune(state, ["b"]) == []
