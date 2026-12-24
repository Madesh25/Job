"""AUTO-MON-02 (14 Dec): /runnow <step> runs a scheduled step now, the way the schedule runs
it, so the autopilot can be tested whenever there is time; the scheduled run still comes."""

from datetime import datetime

from test_autopilot_schedule import Clock, Fetch, make_desk
from test_telegram_bot import ButtonTelegram, settings, update

from jobengine import telegram_bot as tb
from jobengine.screen import check, run_now, schedule
from jobengine.track import apply_today, daily_report, health_report, nudge, timed


def test_the_menu_lists_every_step_with_its_time_and_switch(tmp_path):
    d = make_desk(tmp_path, on=False)
    [menu] = d.run_now_command("")
    text = menu.text
    assert text.startswith("▶️ Run a scheduled step now, to test it (Asia/Kolkata times):")
    for word in run_now.STEPS:
        assert f"/runnow {word} - " in text
    assert ("/runnow autopilot - Autopilot, 07:00 Mon to Sat and 19:30 Mon to Fri "
            "(off: Config schedule.autopilot)") in text
    assert "/runnow report - Daily report, 21:45:" in text
    assert "/runnow nudge - Apply nudge, 22:00:" in text
    assert "does not count as today's run" in text
    [wrong] = d.run_now_command("lunch")
    assert wrong.text.startswith('No step called "lunch". Send /runnow <step>')
    assert run_now.step_of("health") == "morning" and run_now.step_of("/report") == "report"
    assert "runnow" in [c["command"] for c in tb.bot_commands()]
    assert "runnow" in tb.STALE_COMMANDS  # a /runnow sent before a restart is not run again


def test_autopilot_now_runs_with_the_schedule_off_and_the_0700_run_still_comes(tmp_path):
    clock = Clock(hour=11, minute=20)  # outside both start windows, schedule off
    d = make_desk(tmp_path, on=False, clock=clock)
    fetch = Fetch()
    assert d.autopilot_scheduled(fetch) is None  # the schedule itself: nothing now
    head, *replies = d.run_now_command("autopilot", fetch)
    assert fetch.calls == 1
    assert head.text.startswith("▶️ Run now: Autopilot (by hand, the scheduled code). The "
                                "scheduled run still comes at 07:00 Mon to Sat")
    assert replies[0].text.startswith("Job search done: 3 new jobs.")
    assert d.state.get(schedule.LAST_KEY) is None  # not counted as a scheduled run
    d2 = make_desk(tmp_path, on=True, clock=Clock(hour=7, minute=0))
    d2.run_now_command("autopilot", Fetch())
    assert d2.autopilot_scheduled(fetch) is not None  # 07:00 still runs
    assert fetch.calls == 2


def test_report_now_sends_and_mails_and_the_evening_report_still_comes(tmp_path):
    d = make_desk(tmp_path)
    d._track_now = lambda: datetime(2026, 10, 1, 10, 0)  # 10:00, the report is at 21:45
    assert d.daily_report_tick() == []
    head, report = d.run_now_command("report")
    assert "Daily report" in head.text and "still comes at 21:45" in head.text
    assert report.text.startswith("📊 Daily report, Thu 01 Oct")
    assert d.mails[-1][0] == "Job Engine daily report 01 Oct (run now)"
    assert d.state.get(daily_report.SENT_KEY) is None
    d._track_now = lambda: datetime(2026, 10, 1, 21, 50)
    assert d.daily_report_tick()[0].text.startswith("📊 Daily report")  # still comes
    assert d.mails[-1][0] == "Job Engine daily report 01 Oct"


def test_morning_check_now_does_not_use_up_todays(tmp_path):
    d = make_desk(tmp_path)
    d._track_now = lambda: datetime(2026, 10, 1, 15, 0)
    head, morning = d.run_now_command("health")
    assert head.text.startswith("▶️ Run now: Morning check")
    assert morning.text.startswith("🩺 Morning check")
    assert d.state.get(health_report.SENT_KEY) is None


def test_nudge_now_is_not_counted_and_says_when_nothing_is_ready(tmp_path):
    d = make_desk(tmp_path)
    d._track_now = lambda: datetime(2026, 10, 1, 13, 0)
    _, quiet = d.run_now_command("nudge")
    assert quiet.text == run_now.QUIET["nudge"]
    for page_id in list(d.repo.rows)[:2]:
        d.repo.rows[page_id]["Status"] = "Resume built"
    _, first = d.run_now_command("nudge")
    assert first.text.startswith("🎯 2 job(s) ready to apply")
    assert [data for _, data in first.buttons][:3] == ["en:low", "en:ok", "en:high"]
    assert d.state.get(nudge.EVENING_KEY) is None  # tonight's nudge is untouched
    d._track_now = lambda: datetime(2026, 10, 1, 22, 0)
    assert d.nudge_tick()[0].text.startswith("🎯 2 job(s) ready")


def test_afternoon_check_now_fetches_and_screens_unmarked(tmp_path):
    d = make_desk(tmp_path, on=False, clock=Clock(hour=10, minute=12))
    fetch = Fetch()
    head, first, screened, *_ = d.run_now_command("check", fetch)
    assert "Afternoon check" in head.text
    assert first.text.startswith("Afternoon check (run now, 10:12 Asia/Kolkata): new jobs")
    assert screened.text.startswith("Screening done:")
    assert d.state.get(check.LAST_KEY) is None and fetch.calls == 1
    _, busy = d.run_now_command("check", None)  # no /fetch here
    assert busy.text == run_now.QUIET["check"]


def test_apply_and_daily_now(tmp_path):
    d = make_desk(tmp_path)
    d._track_now = lambda: datetime(2026, 10, 1, 16, 0)
    _, apply = d.run_now_command("autoapply")
    assert apply.text == run_now.QUIET["apply"]  # apply.auto off, nothing queued
    assert d.state.get(apply_today.SENT_KEY) is None
    head, *daily = d.run_now_command("daily")
    assert head.text.startswith("▶️ Run now: Daily check")
    assert daily
    assert d.state.get(timed.LAST_KEY) is None


def test_runnow_from_telegram_gets_its_run_log_row(tmp_path):
    clock = Clock(hour=11, minute=20)
    d = make_desk(tmp_path, on=False, clock=clock)
    fake = ButtonTelegram([[update(1, "/runnow autopilot")]])
    tb.poll_once(tb.TelegramClient(fake), settings(), Fetch(), desk=d)
    texts = [m[1] for m in fake.sent]
    assert any("Autopilot started (run now)" in t for t in texts)
    assert any("▶️ Run now: Autopilot" in t for t in texts)
    assert d.run_log_table.created[-1]["Step"] == "/runnow autopilot"
    assert d.run_log_table.created[-1]["Result"] != "Failed"
    fake = ButtonTelegram([[update(2, "/runnow")]])
    tb.poll_once(tb.TelegramClient(fake), settings(), Fetch(), desk=d)
    assert "▶️ Run a scheduled step now" in fake.sent[-1][1]
