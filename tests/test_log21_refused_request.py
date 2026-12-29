"""LOG-21 (29 Dec, first day of prod): Notion refused a filter on the option "Fully remote",
which the new prod table did not have, and /screen answered "No job found for ." with 113 new
jobs there. A refusal is now shown as one, the one-time clean-ups never stop the screening,
/health compares the options, and a closed /fetch gate says what it waits for."""

import logging
from datetime import date, datetime

import httpx
import pytest
from test_review_one_at_a_time import make_desk
from test_telegram_bot import Clock, FakeTelegram, settings

from jobengine import http, notion_repo, table_options, telegram_bot
from jobengine.bot_state import FakeBotState
from jobengine.screen.desk import fake_desk
from jobengine.settings import load_settings
from jobengine.strategy.runner import RUN_KEY
from jobengine.sweep import crossmatch, gate
from jobengine.sweep.fakes import FAKE_TODAY
from jobengine.track import run_log

REFUSED = ("POST https://api.notion.com/v1/data_sources/0228/query failed: HTTP 400 "
           "validation_error: select option \"Fully remote\" not found for property "
           "\"Skip reason\"")


def refuse(monkeypatch, repo, when):
    real = repo.query_rows

    def query(where=None):
        if when(where):
            raise http.HttpError(REFUSED, 400)
        return real(where)

    monkeypatch.setattr(repo, "query_rows", query)


def fresh_desk():
    return fake_desk(settings(), FAKE_TODAY, now=Clock())


# --------------------------------------------------------------------------- C and F: /screen

def test_a_refused_clean_up_does_not_stop_the_screening(monkeypatch, caplog):
    d = fresh_desk()
    refuse(monkeypatch, d.repo, lambda w: "Fully remote" in str(w))
    with caplog.at_level(logging.WARNING):
        text = d.screen()
    assert "No job found" not in text and "could not run" not in text
    assert any(v.get("Screen verdict") == "Apply high" for v in d.repo.rows.values())
    assert "a clean-up before the screening was left out" in caplog.text
    assert "Fully remote" in caplog.text  # Notion's own reason


def test_a_refused_screening_says_so_and_its_run_failed(monkeypatch):
    d = fresh_desk()
    refuse(monkeypatch, d.repo, lambda w: True)
    with run_log.recorded("/screen", None, lambda: datetime(2026, 12, 29, 12, 37), "hand") as run:
        text = d.screen()
    assert text.startswith("Screening could not run: ") and "Fully remote" in text
    assert "No job found" not in text
    assert run.result() == "Failed" and "could not run" in run.failure


def test_a_wrong_job_link_still_says_no_job_found(monkeypatch):
    d = make_desk()

    def values(page_id):
        raise http.HttpError("GET https://api.notion.com/v1/pages/x failed: HTTP 400 "
                             "validation_error: path failed validation", 400)

    monkeypatch.setattr(d.repo, "get_values", values)
    text = d.screen("0123456789abcdef0123456789abcdef")
    assert text.startswith("No job found for 0123456789abcdef0123456789abcdef.")


# ------------------------------------------------------------------------------ D: the client

def client(handler):
    s = settings()
    http.set_transport(httpx.MockTransport(handler))
    return notion_repo.NotionClient("token", s, sleep=lambda seconds: None), s


@pytest.fixture(autouse=True)
def transport():
    yield
    http.set_transport(None)


def test_the_refused_filter_names_the_table_and_the_reason(caplog):
    def answer(request):
        if request.method == "GET":
            return httpx.Response(200, json={"properties": {"Role": {"id": "r"}}})
        return httpx.Response(400, json={"code": "validation_error",
                                         "message": 'select option "Fully remote" not found'})

    c, s = client(answer)
    source = s.notion_write["job_opportunities"]
    with caplog.at_level(logging.WARNING), pytest.raises(http.HttpError) as refused:
        list(c.query(source, {"filter": {}}, ("Role",)))
    assert refused.value.status == 400
    assert str(refused.value).startswith("Notion table job_opportunities: ")
    assert "Fully remote" in str(refused.value)
    assert "column list" not in caplog.text  # the columns were not the cause


def test_a_refused_column_list_is_named_too(caplog):
    def answer(request):
        if request.method == "GET":
            return httpx.Response(200, json={"properties": {"Role": {"id": "r"}}})
        if "filter_properties" in str(request.url):
            return httpx.Response(400, json={"code": "validation_error", "message": "bad id"})
        return httpx.Response(200, json={"results": [{"id": "p1"}], "has_more": False})

    c, s = client(answer)
    with caplog.at_level(logging.WARNING):
        rows = list(c.query(s.notion_write["job_opportunities"], None, ("Role",)))
    assert [r["id"] for r in rows] == ["p1"]
    assert "column list for table job_opportunities" in caplog.text and "bad id" in caplog.text


# ------------------------------------------------------------------------------ F: /health

def table(without=()):
    return {"properties": {
        column: {"select": {"options": [{"name": o} for o in options
                                        if (column, o) not in without]}}
        for column, options in table_options.needed(
            crossmatch.option_boards(load_settings("prod", {}))).items()}}


def test_the_missing_option_of_29_dec_is_found():
    wanted = table_options.needed(crossmatch.option_boards(load_settings("prod", {})))
    assert "Fully remote" in wanted["Skip reason"] and "LinkedIn" in wanted["Board"]
    assert {"New", "Screened", "Applied", "Resume built"} <= set(wanted["Status"])
    assert table_options.missing(table(), wanted) == []
    lacks = table_options.missing(table({("Skip reason", "Fully remote")}), wanted)
    assert lacks == ["Skip reason: Fully remote"]
    assert table_options.missing({"properties": {}}, {"Status": ("New",)}) == [
        "Status (no such select column)"]


@pytest.mark.parametrize("lacks, line, ok", [
    ([], "Notion options: OK", True),
    (["Skip reason: Fully remote"], "Notion options: Job Opportunities lacks Skip reason: "
     "Fully remote (add them as options of the column)", False)])
def test_health_names_the_missing_options(lacks, line, ok):
    from jobengine.track.commands import health_checks

    d = make_desk()
    d.track.jobs.missing_options = lambda wanted: lacks
    assert (line, ok) in health_checks(d.track)


# ----------------------------------------------------------------------- A, B: the closed gate

TODAY = date(2026, 12, 29)


class ClosedConfig:
    def get_date_prefix(self, key):
        return date(2026, 9, 23)

    def get_int(self, key, default=None):
        return 30


def review(tips, decided=0, complete=False):
    return {"run_id": "r", "tips": [{"id": f"t{n}", "tip": f"Tip {n}"} for n in range(tips)],
            "decided": {f"t{n}": "Adopted" for n in range(decided)}, "complete": complete}


@pytest.mark.parametrize("run, wanted", [
    (None, "Run /update first."), (review(7, 7, True), "Run /update first."),
    (review(7), "7 tips of your /update review wait for Adopt or Reject"),
    (review(7, 6), "1 tip of your /update review waits for Adopt or Reject")])
def test_a_closed_gate_names_the_open_tips(run, wanted):
    state = FakeBotState()
    if run:
        state.set(RUN_KEY, run)
    text = gate.strategy_gate(ClosedConfig(), TODAY, state, load_settings("prod", {}))
    assert text.startswith(gate.BLOCKED) and wanted in text


def test_a_blocked_fetch_is_not_called_done():
    fake, edits = FakeTelegram(), []

    def transport(method, payload, timeout):
        if method == "editMessageText":
            edits.append(payload["text"])
            return {"ok": True, "result": {}}
        if method == "sendMessage":
            fake.sent.append((payload["chat_id"], payload["text"]))
            return {"ok": True, "result": {"message_id": len(fake.sent)}}
        return fake(method, payload, timeout)

    s = settings()
    client = telegram_bot.TelegramClient(transport)
    telegram_bot._run_fetch(client, s, "1", lambda progress: f"{gate.BLOCKED}: 7 tips wait.",
                            lambda: 0.0, None)
    assert len(edits) == 1 and "not started. The reason is below" in edits[0]
    assert "7 tips wait" in fake.sent[-1][1]


# ------------------------------------------------------------------------------ G: Jooble

@pytest.mark.parametrize("name, reason, level", [
    ("jooble", "jooble skipped: JOOBLE_API_KEY missing", logging.INFO),
    ("adzuna", "adzuna skipped: ADZUNA_APP_ID or ADZUNA_APP_KEY missing", logging.WARNING),
    ("jooble", "jooble failed: HTTP 500", logging.WARNING)])
def test_a_source_that_is_not_set_up_is_no_warning(caplog, name, reason, level):
    from test_runner import TODAY as DAY
    from test_runner import S as SWEEP

    from jobengine.sweep.models import SourceResult
    from jobengine.sweep.runner import fake_deps, run_sweep

    deps = fake_deps(SWEEP)
    setattr(deps, name, lambda *a, **k: SourceResult(name=name, skipped_reason=reason))
    with caplog.at_level(logging.INFO):
        run_sweep(SWEEP, deps, DAY, sources=(name,), state=FakeBotState())
    assert [r.levelno for r in caplog.records if r.getMessage() == reason] == [level]
