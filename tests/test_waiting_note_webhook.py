"""BOT-01 (14 Dec, 21:41 IST): on Cloud Run five commands sent while /fetch ran were answered
about 10 minutes later, all together, and nothing said they wait. The webhook now says so at
once, as the bot on your PC does; the command still runs after the job."""

from test_web_app import Harness, message

from jobengine.jobctl import CONTROL


def test_a_command_during_a_fetch_is_told_it_waits():
    h = Harness()
    with CONTROL.job("/fetch"):
        started = CONTROL.started
        assert h.post_update(message(1, "/status")).status_code == 200
        assert h.telegram.sent[0] == (f"[LOCAL] Waiting: this runs after /fetch, started "
                                      f"{started} (/end stops /fetch).")
    h.drain()
    assert len(h.telegram.sent) >= 2  # and /status is answered after it


def test_nothing_running_no_note():
    h = Harness()
    h.post_update(message(1, "/status"))
    h.drain()
    assert not any("Waiting:" in (t or "") for t in h.telegram.sent)


def test_another_chat_gets_no_note():
    h = Harness()
    with CONTROL.job("/fetch"):
        h.post_update(message(1, "/status", chat="999"))
        assert not any("Waiting:" in (t or "") for t in h.telegram.sent)
