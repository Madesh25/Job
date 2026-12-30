"""APPLY-27 A (30 Dec, prod): "phone" sent while /fetch ran was answered 14 minutes later. A quick
word, /copy and its buttons are answered beside the running job now."""

import logging
import threading

import pytest
from fastapi.testclient import TestClient
from test_telegram_bot import CHAT_ID, Clock, FakeTelegram, settings, update

from jobengine import telegram_bot as tb
from jobengine.apply import answers
from jobengine.bot_state import FakeBotState
from jobengine.jobctl import CONTROL
from jobengine.screen.desk import fake_desk
from jobengine.sweep.fakes import FAKE_TODAY
from jobengine.web.app import Tasks, create_app
from jobengine.web.auth import SECRET_HEADER

SECRET = "hook-secret"
ADDRESS = "7 Dune Street, Arrakeen"


def button(data, sender=CHAT_ID):
    return {"update_id": 9, "callback_query": {"id": "1", "from": {"id": int(sender)},
                                               "data": data}}


@pytest.fixture
def busy():
    """The webhook app while a /fetch is running on its worker."""
    s = settings("dev", TELEGRAM_WEBHOOK_SECRET=SECRET)
    d = fake_desk(s, FAKE_TODAY, now=Clock())
    answers.save(d.state, "Address", ADDRESS)
    fake = FakeTelegram()
    tasks = Tasks(daily=dict, digest=dict, sweep=dict)
    app = create_app(s, tb.TelegramClient(fake), d, tasks, state=FakeBotState())
    http, go, started = TestClient(app), threading.Event(), threading.Event()

    def fetch():
        with CONTROL.job("/fetch"):
            started.set()
            assert go.wait(20)

    app.state.worker.submit(fetch)
    assert started.wait(5)

    def send(note):
        before = len(fake.calls)
        assert http.post("/telegram/webhook", json=note,
                         headers={SECRET_HEADER: SECRET}).status_code == 200
        app.state.quick.join()
        return [p["text"] for m, p in fake.calls[before:] if m == "sendMessage"]

    yield d, send, app
    go.set()
    app.state.worker.join()


def test_a_word_is_answered_while_a_fetch_runs(busy, caplog):
    caplog.set_level(logging.DEBUG)
    _d, send, app = busy
    assert send(update(1, "address")) == [ADDRESS]  # no "Waiting: this runs after /fetch"
    assert send(button("qa:address")) == [ADDRESS]
    assert "Tap one and copy the answer" in send(update(2, "/copy"))[0]
    assert app.state.worker.busy() and CONTROL.running == "/fetch"  # the job goes on
    assert "Dune Street" not in caplog.text


def test_other_messages_still_wait(busy):
    d, send, _app = busy
    assert send(update(3, "/status"))[0].startswith("[DEV] Waiting: this runs after /fetch")
    # a plain word that can be the answer to a question of the bot is not taken here
    note = update(4, "address")
    note["message"]["reply_to_message"] = {"text": "Which city?"}
    assert "Waiting" in send(note)[0]
    d.quick_waits = lambda: True
    assert "Waiting" in send(update(5, "address"))[0]
    assert send(update(6, "/address")) == [ADDRESS]  # with a slash it is always the word


def test_another_chat_gets_nothing():
    s = settings("dev")
    d = fake_desk(s, FAKE_TODAY, now=Clock())
    client = tb.TelegramClient(FakeTelegram())
    assert tb.quick_job(client, s, update(1, "address", chat_id="999"), d) is None
    assert tb.quick_job(client, s, button("qa:address", "999"), d) is None
    assert tb.quick_job(client, s, button("ap:p1"), d) is None
    assert tb.quick_job(client, s, update(1, "address"), None) is None


def test_on_your_pc_it_does_not_wait_either():
    s = settings()
    d = fake_desk(s, FAKE_TODAY, now=Clock())
    answers.save(d.state, "Address", ADDRESS)
    fake, sent, queued = FakeTelegram(), threading.Event(), []

    def call(method, payload, timeout):
        if method == "getUpdates":
            return {"ok": True, "result": [update(1, "address"), update(2, "/status")]}
        out = fake(method, payload, timeout)
        if payload.get("text") == ADDRESS:
            sent.set()
        return out

    with CONTROL.job("/fetch"):
        tb.poll_once(tb.TelegramClient(call), s, None, desk=d, dispatch=queued.append)
        assert sent.wait(5)
    assert [u["update_id"] for u in queued] == [2]


def test_the_two_tables_are_read_once_and_again_after_an_answer():
    d = fake_desk(settings(), FAKE_TODAY, now=Clock())
    reads = []

    class Bank:
        def rows(self):
            reads.append(1)
            return []

    d.answer_bank = Bank()
    d.quick_answer("phone")
    d.quick_answer("city")
    assert len(reads) == 1
    d.answer_command("Address = 7 Dune Street")
    before = len(reads)
    d.quick_answer("address")
    assert len(reads) == before + 1
