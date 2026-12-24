"""AUTO-MON-04 (16 Dec, /runnow apply 16:12): Cloud Run fills 1 queued form per 15-minute run
(one browser there, P1), but /autoapply, the No button and /runnow said "3 at a time"."""

from test_apply_queue import make_desk

from jobengine.apply import queue
from jobengine.screen import run_now


def test_how_long_cloud_run_takes():
    assert queue.cloud_time(1) == "about 15 min"
    assert queue.cloud_time(4) == "about 1 h"
    assert queue.cloud_time(6) == "about 1 h 30 min"
    assert queue.cloud_time(0) == "about 0 min"


def test_the_texts_say_one_form_per_run_on_cloud_run():
    d = make_desk(webhook=True)
    [head] = d.autoapply_command("")
    assert ("4 waiting: your laptop if it is on (3 at a time), else Cloud Run, 1 form every 15 "
            "minutes (about 1 h for these).") in head.text
    assert "3 at a time\"" not in head.text
    [ok] = d.tap("lp:no")
    assert ok.text == ("OK: Cloud Run fills them now, 1 form every 15 minutes (one browser "
                       "there): about 1 h for 4 job(s).")
    assert "1 per run on Cloud Run, up to 3 on your laptop" in run_now.STEPS["apply"][1]


def test_on_your_pc_it_is_three_at_a_time():
    d = make_desk()
    [head] = d.autoapply_command("")
    assert "4 waiting: the bot on this machine fills them, 3 at a time." in head.text
