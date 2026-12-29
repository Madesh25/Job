import socket

import pytest


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Tests never touch the network: any real socket connection fails the test."""

    def refuse(*args, **kwargs):
        raise AssertionError("tests must not open network connections")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


@pytest.fixture(autouse=True)
def any_posting_age(request, monkeypatch):
    """The sweep fixtures carry fixed posted dates, so tests keep postings of any age unless
    they are marked `posting_age` (tests of sweep.max_posted_age_days itself)."""
    if request.node.get_closest_marker("posting_age") is None:
        monkeypatch.setattr("jobengine.sweep.runner.max_posted_age", lambda s: None)


@pytest.fixture(autouse=True)
def no_skill_match(request, monkeypatch):
    """The sweep fixtures' counts predate sweep.min_skill_match, so tests skip that check
    unless they are marked `skill_match` (tests of the check itself)."""
    if request.node.get_closest_marker("skill_match") is None:
        monkeypatch.setattr("jobengine.sweep.runner.skill_share", lambda job, rules: None)


@pytest.fixture(autouse=True)
def workday_gate(monkeypatch):
    """Workday's one-at-a-time gate (http.SLOW_HOSTS) starts fresh in every test and waits
    no time between requests unless a test sets SLOW_GAP itself."""
    from jobengine import http

    http.reset_slow_hosts()
    http.reset_polite_hosts()
    monkeypatch.setattr(http, "SLOW_GAP", 0.0)
    monkeypatch.setattr(http, "POLITE_HOSTS", dict.fromkeys(http.POLITE_HOSTS, 0.0))
    yield
    http.reset_slow_hosts()
    http.reset_polite_hosts()


@pytest.fixture(autouse=True)
def error_log_fresh():
    """The Error Log's memory, table and Telegram hook start empty in every test, and a
    collector a test's real desk added is taken off again."""
    import logging

    from jobengine.track import error_log

    error_log.reset()
    yield
    error_log.reset()
    root = logging.getLogger()
    for handler in list(root.handlers):
        if isinstance(handler, error_log.Collector):
            root.removeHandler(handler)


@pytest.fixture(autouse=True)
def fetch_gate():
    """P30: the one-/fetch-at-a-time claim (telegram_bot.FETCH_GATE) starts free in every
    test, so a /fetch one test claims and never runs cannot answer "already running" in the
    next."""
    from jobengine import telegram_bot

    telegram_bot.FETCH_GATE.release()
    yield
    telegram_bot.FETCH_GATE.release()


@pytest.fixture(autouse=True)
def no_todo_list(request, monkeypatch):
    """FEAT-05: the pinned To do now list (and its urgent messages and daily Gmail token
    check) would add messages to every test that counts them. Tests marked `todo_now` keep
    it."""
    if request.node.get_closest_marker("todo_now") is None:
        monkeypatch.setattr("jobengine.telegram_bot.refresh_todo", lambda *a, **k: None)


@pytest.fixture(autouse=True)
def no_working_line(request, monkeypatch):
    """F26-03: the "Working on it..." line comes after 2.5 s; a slow CI machine must not add
    it to tests that count messages. Tests marked `working_line` keep the real delay."""
    if request.node.get_closest_marker("working_line") is None:
        monkeypatch.setattr("jobengine.telegram_bot.WORKING_AFTER", 3600)


@pytest.fixture(autouse=True)
def freehire_quiet(monkeypatch):
    """freehire.me (FETCH-27) is never asked in tests: a fresh client that answers no jobs and
    never waits, unless a test gives it its own answers."""
    from jobengine.sweep import freehire

    client = freehire.Client(get=lambda url, params, headers: {"data": [], "meta": {}},
                             sleep=lambda seconds: None)
    monkeypatch.setattr(freehire, "CLIENT", client)
    return client
