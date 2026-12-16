"""AUTO-MON-03 D (16 Dec): the Run Log shows how each run started, so "it came at its time,
and once" can be checked for the scheduled steps (RL-03, RL-04) and a /runnow told apart."""

from datetime import datetime

from jobengine import telegram_bot as tb
from jobengine.track import run_log

NOW = datetime(2026, 12, 16, 7, 0)


class Table:
    def __init__(self):
        self.rows = []

    def create(self, row, lines=None):
        self.rows.append((row, lines or []))


def test_a_cloud_scheduler_task_says_so():
    table = Table()
    body = run_log.wrap("Autopilot", lambda: (run_log.note(["Autopilot: done"]) or
                                               {"ok": True}), table, lambda: NOW)
    body()
    [(row, lines)] = table.rows
    assert row["Summary"].splitlines()[0] == \
        "Started by: the schedule (Cloud Scheduler called the task)"
    assert lines[0] == row["Summary"].splitlines()[0]
    assert row["Step"] == "Autopilot"


def test_runnow_and_commands_say_by_hand():
    class Desk:
        run_log_table = Table()

        def tracking_now(self):
            return NOW

    desk = Desk()
    with tb._command_run("/runnow apply", desk) as run:
        run.note(["Nothing to fill"])
    [(row, _lines)] = desk.run_log_table.rows
    assert row["Summary"] == "Started by: by hand: /runnow apply\nNothing to fill"
    assert row["Step"] == "/runnow apply"


def test_an_idle_tick_still_writes_no_row():
    table = Table()
    with run_log.recorded("Auto-apply", table, lambda: NOW, run_log.TICK):
        pass
    assert table.rows == []


def test_a_run_without_a_trigger_is_as_before():
    run = run_log.Run("Daily check", NOW)
    run.note(["one"])
    assert run.row()["Summary"] == "one"
