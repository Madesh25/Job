"""FETCH-05 (11 Dec): /fetch stopped at "Tidying old descriptions: 61 of 74" with no deploy
running, and the chat heard nothing until /status 10 minutes later. The /fetch runs on the
worker thread after Telegram has its answer, so Cloud Run saw no request and could stop the
instance as idle; the P22 note waited for the next instance, which only the next message
started. While the worker has a job the service now asks its own /health once a minute, and
a /fetch still running when Cloud Run stops the instance is told at once."""

import threading
import time

from fastapi.testclient import TestClient
from test_web_app import CHAT, URL, Recorder, settings

from jobengine import telegram_bot as tb
from jobengine.bot_state import FakeBotState
from jobengine.screen.desk import FETCH_RUNNING_KEY, fake_desk
from jobengine.settings import load_settings
from jobengine.sweep.fakes import FAKE_TODAY
from jobengine.web import app as web
from jobengine.web.worker import Worker

NOTE = ("⚠️ The /fetch started at 17:34 was stopped by a restart (a deploy or Cloud Run) "
        "before it finished. Send /fetch again.")


def busy_worker():
    """A worker with one job that runs until the returned event is set."""
    worker, release, started = Worker(), threading.Event(), threading.Event()
    worker.submit(lambda: (started.set(), release.wait(5)))
    started.wait(5)
    return worker, release


def test_the_worker_says_when_it_has_a_job():
    worker, release = busy_worker()
    assert worker.busy()
    release.set()
    worker.join()
    assert not worker.busy()
    worker.stop()


def test_the_service_pings_itself_only_while_the_worker_has_a_job():
    worker, release = busy_worker()
    pings, stop = [], threading.Event()
    thread = threading.Thread(target=web.keep_awake,
                              args=(worker, lambda: pings.append(1), stop, 0.01))
    thread.start()
    time.sleep(0.1)
    assert pings  # busy: pinged
    release.set()
    worker.join()
    time.sleep(0.05)
    count = len(pings)
    time.sleep(0.1)
    assert len(pings) == count  # idle: no more pings
    stop.set()
    thread.join(1)
    worker.stop()


def test_a_failed_ping_never_stops_the_keep_awake():
    worker, release = busy_worker()
    calls, stop = [], threading.Event()

    def ping():
        calls.append(1)
        raise OSError("no network")

    thread = threading.Thread(target=web.keep_awake, args=(worker, ping, stop, 0.01))
    thread.start()
    time.sleep(0.1)
    assert len(calls) > 1
    stop.set()
    release.set()
    thread.join(1)
    worker.stop()


def test_the_ping_is_the_services_own_awake_page(monkeypatch):
    from jobengine import http

    asked = []
    monkeypatch.setattr(http, "get_page",
                        lambda url, s, timeout: asked.append((url, timeout)) or (url, "ok"))
    web.self_ping(settings())()
    assert asked == [(URL + "/awake", 10)]  # through http.get_page: its safety checks
    without = load_settings("local", {"TELEGRAM_CHAT_ID": CHAT})
    assert web.self_ping(without) is None  # a local run: no keep-awake


def test_the_awake_page_is_a_small_web_page():
    app, _ = app_with(None, Worker())
    r = TestClient(app).get("/awake")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")


def app_with(desk, worker):
    telegram = Recorder()
    app = web.create_app(settings(), tb.TelegramClient(telegram), desk,
                         web.Tasks(daily=dict, digest=dict, sweep=dict),
                         state=FakeBotState(), worker=worker)
    return app, telegram


def test_a_fetch_running_when_cloud_run_stops_the_instance_is_told_at_once():
    desk = fake_desk(settings(), FAKE_TODAY)
    desk.state.set(FETCH_RUNNING_KEY, {"at": "2026-12-11T17:34"})
    worker, release = busy_worker()  # the /fetch is still on the worker
    app, telegram = app_with(desk, worker)
    with TestClient(app):
        pass  # Cloud Run sends SIGTERM: the app shuts down
    assert telegram.sent == ["[LOCAL] " + NOTE]  # the env tag on every message
    assert not desk.state.get(FETCH_RUNNING_KEY)  # the next start-up says nothing again
    assert desk.interrupted_notes() == []
    release.set()
    worker.stop()


def test_a_quiet_shutdown_says_nothing():
    desk = fake_desk(settings(), FAKE_TODAY)
    worker = Worker()
    app, telegram = app_with(desk, worker)
    with TestClient(app):
        pass
    assert telegram.sent == []
