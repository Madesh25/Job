"""P30 (F25-36, 5 Dec retest of P22): a second /fetch sent 20 s into the first was not told
"already running": the bot answers one update at a time, so it waited in the queue and ran a
whole second sweep at 18:50, after the first had cleared its note. A /fetch is now claimed
when its update arrives (webhook and polling); a second one is answered at once and dropped."""

import threading

from test_web_app import CHAT, SECRET, Recorder, message, settings, verify

from jobengine import telegram_bot as tb
from jobengine.bot_state import FakeBotState
from jobengine.web import app as web
from jobengine.web.auth import SECRET_HEADER


def test_the_gate_claims_once_until_released():
    gate = tb.FetchGate()
    assert gate.claim() is None
    assert gate.claim() is not None  # the start time of the running one, "18:47"
    gate.release()
    assert gate.claim() is None


def test_a_claim_left_by_a_crash_ends_after_three_hours():
    now = [0.0]
    gate = tb.FetchGate(clock=lambda: now[0])
    assert gate.claim() is None
    now[0] += tb.FetchGate.STALE - 1
    assert gate.claim() is not None
    now[0] += 2
    assert gate.claim() is None


def test_the_webhook_answers_a_second_fetch_at_once():
    from fastapi.testclient import TestClient

    s = settings()
    telegram = Recorder()
    client = tb.TelegramClient(telegram)
    running, release = threading.Event(), threading.Event()
    runs = []

    def fetch(progress):
        runs.append(1)
        running.set()
        release.wait(5)
        return "Job search finished"

    tasks = web.Tasks(daily=lambda: {}, digest=lambda: {}, sweep=lambda: {})
    app = web.create_app(s, client, None, tasks, state=FakeBotState(), verify=verify,
                         fetch=fetch)
    http = TestClient(app)
    headers = {SECRET_HEADER: SECRET}
    http.post("/telegram/webhook", json=message(1, "/fetch"), headers=headers)
    assert running.wait(5)
    http.post("/telegram/webhook", json=message(2, "/fetch"), headers=headers)
    busy = [t for t in telegram.sent if "already running" in (t or "")]
    assert len(busy) == 1 and busy[0].startswith("[LOCAL] /fetch is already running (started ")
    release.set()
    app.state.worker.join()
    assert runs == [1]  # the second /fetch never ran
    http.post("/telegram/webhook", json=message(3, "/fetch"), headers=headers)
    app.state.worker.join()
    assert runs == [1, 1]  # after the first ended, a new one runs


def test_polling_drops_a_second_fetch_before_the_queue():
    class Updates(Recorder):
        def __call__(self, method, payload, timeout):
            if method == "getUpdates":
                return {"ok": True, "result": [message(1, "/fetch"), message(2, "/fetch")]}
            return super().__call__(method, payload, timeout)

    telegram = Updates()
    queued = []
    tb.poll_once(tb.TelegramClient(telegram), settings(), None, fetch=lambda p: "done",
                 dispatch=queued.append)
    assert [u["update_id"] for u in queued] == [1]
    assert any("/fetch is already running" in (t or "") for t in telegram.sent)


def test_without_a_fetcher_nothing_is_claimed():
    client = tb.TelegramClient(Recorder())
    assert not tb.fetch_busy_now(client, settings(), message(1, "/fetch"), None)
    assert tb.FETCH_GATE.claim() is None


def test_other_chats_are_not_counted():
    client = tb.TelegramClient(Recorder())
    other = message(1, "/fetch", chat="999")
    assert not tb.fetch_busy_now(client, settings(), other, lambda p: "done")
    assert tb.FETCH_GATE.claim() is None
    assert CHAT != "999"
