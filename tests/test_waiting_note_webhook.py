"""BOT-01 (14 Dec, 21:41 IST): on Cloud Run five commands sent while /fetch ran were answered
about 10 minutes later, all together, and nothing said they wait. The webhook now says so at
once, as the bot on your PC does; the command still runs after the job."""

import threading

from test_web_app import CHAT, Harness, message

from jobengine import telegram_bot as tb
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


def press(update_id, data="rb:job", message_id=77):
    return {"update_id": update_id, "callback_query": {
        "id": f"cb{update_id}", "from": {"id": int(CHAT)}, "data": data,
        "message": {"message_id": message_id, "chat": {"id": int(CHAT)}}}}


def test_a_tap_during_a_fetch_is_answered_at_once_and_runs_once_after_it(monkeypatch):
    """BOT-02 (31 Dec): Rebuild tapped at 10:03 during /fetch looked dead until 10:14."""
    h, notes, ran, fetch_ends = Harness(), [], [], threading.Event()
    record = h.telegram.__call__

    def call(method, payload, timeout):
        if method == "answerCallbackQuery":
            notes.append(payload)
        return record(method, payload, timeout)

    h.app.state.worker.submit(lambda: fetch_ends.wait(5))
    monkeypatch.setattr(tb.TelegramClient, "_call", lambda self, method, payload=None, **kw: call(
        method, payload or {}, None)["result"])
    monkeypatch.setattr(tb, "handle_one", lambda client, s, update, *a: ran.append(
        update["update_id"]))
    with CONTROL.job("/fetch"):
        said = f"Waiting: this runs after /fetch, started {CONTROL.started}."
        for n in (1, 2):  # the same button twice
            h.post_update(press(n))
        assert ran == [] and h.telegram.sent == []  # no message in the chat
        assert notes[0] == {"callback_query_id": "cb1", "text": said, "show_alert": True}
        assert notes[1]["text"].startswith("It waits already") and "show_alert" not in notes[1]
        fetch_ends.set()
    h.drain()
    assert ran == [1]
    tb.WAITING_TAPS.starts(press(1)["callback_query"])
