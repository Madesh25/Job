"""REMIND-01 (29 Dec, your ask): a mail and a message before a key expires, a credit runs out or
a bill is due."""

from datetime import date, datetime, timedelta

import pytest
from test_telegram_bot import Clock, settings

from jobengine import http, llm, safety
from jobengine import telegram_bot as tb
from jobengine.bot_state import FakeBotState
from jobengine.config_store import ConfigStore
from jobengine.screen.desk import fake_desk
from jobengine.settings import load_settings
from jobengine.sweep.fakes import FAKE_TODAY
from jobengine.track import bills, costs
from jobengine.track.problem_rows import FakeProblemTable

DAY = date(2026, 12, 29)
NOW = datetime(2026, 12, 29, 9, 0)
CONFIG = ConfigStore.from_values({})


def row(name="Claude plan (the app)", **values):
    return {"Service": name, "What it is": "Subscription", "Repeats": "Monthly",
            "What stops without it": "Coding chats", "Pay or renew here": "https://pay.example",
            **values}


def check(table, state, day=DAY, asker=lambda r: None):
    return bills.check(table, settings(), CONFIG, state,
                       datetime.combine(day, datetime.min.time()), asker)


def whats(report):
    return [w.what for w in report.warnings]


# ------------------------------------------------------------------------------ dates

def test_a_date_warns_7_days_2_days_and_on_the_day_then_weekly():
    table, state = FakeProblemTable([row(**{"Next date": DAY + timedelta(days=10)})]), \
        FakeBotState()
    said = [n for n in range(35) if check(table, state, DAY + timedelta(days=n)).warnings]
    assert said == [3, 8, 10, 17, 24, 31]


@pytest.mark.parametrize("days, words", [(2, "is due 31 Dec 2026, in 2 days"),
                                         (0, "is due 29 Dec 2026, today"),
                                         (-3, "is due 26 Dec 2026, 3 day(s) late")])
def test_a_row_found_late_is_said_at_once(days, words):
    table = FakeProblemTable([row(**{"Next date": DAY + timedelta(days=days)})])
    state = FakeBotState()
    assert whats(check(table, state)) == [words]
    assert whats(check(table, state)) == []  # the same day again: nothing
    assert table.pages[0]["values"]["Status"] == ("Expired or empty" if days < 0 else "Due soon")


def test_new_credits_of_a_free_plan_are_no_bill():
    table = FakeProblemTable([row("Hunter", **{"What it is": "Free plan credits",
                                               "Next date": date(2026, 12, 23)})])
    report = check(table, FakeBotState(), asker=lambda r: bills.Asked("30 of 50 left", 30))
    assert report.text == "" and table.pages[0]["values"]["Next date"] == date(2027, 1, 23)


def test_date_missing_is_said_once_a_month():
    table, state = FakeProblemTable([row(), row("Google Cloud"), row("Old", Status="Not used")]), \
        FakeBotState()
    first = check(table, state)
    assert "Date missing (said once a month): Claude plan (the app), Google Cloud." in first.text
    assert check(table, state, DAY + timedelta(days=1)).text == ""
    assert check(table, state, date(2027, 1, 2)).text


# --------------------------------------------------------------------------- balances

def balance(table, state, number, day=DAY):
    return check(table, state, day, lambda r: bills.Asked(f"{number:.2f} USD", number))


def test_a_low_balance_warns_once_and_again_when_empty():
    table = FakeProblemTable([row("DeepSeek API", **{"Warn below": "2 USD"})])
    state = FakeBotState()
    assert whats(balance(table, state, 5.0)) == []
    assert table.pages[0]["values"]["Balance now"] == "5.00 USD"
    assert table.pages[0]["values"]["Last checked"] == DAY
    assert whats(balance(table, state, 1.5)) == ["1.50 USD: under your limit (2 USD)"]
    assert whats(balance(table, state, 1.4)) == []
    assert whats(balance(table, state, 0.0)) == ["nothing is left"]
    assert whats(balance(table, state, 9.0)) == []  # topped up: it can warn again
    assert whats(balance(table, state, 1.0)) == ["1.00 USD: under your limit (2 USD)"]


def test_deepseek_is_asked_and_a_refused_key_is_named_without_the_key(caplog):
    s = settings(DEEPSEEK_API_KEY="sk-secret-value")
    answer = {"is_available": True, "balance_infos": [
        {"currency": "CNY", "total_balance": "9"}, {"currency": "USD", "total_balance": "1.25"}]}
    r = bills.Row("p", row("DeepSeek API", **{"Warn below": "2 USD"}))
    got = bills.ask(r, s, CONFIG, FakeBotState(), DAY, None, get=lambda url, **kw: answer)
    assert (got.text, got.number) == ("1.25 USD", 1.25)

    def refuse(url, **kw):
        raise http.HttpError("GET https://x?api_key=sk-secret-value: HTTP 401", 401)

    table, state = FakeProblemTable([r.values]), FakeBotState()
    report = check(table, state, asker=lambda x: bills.ask(x, s, CONFIG, state, DAY, None,
                                                           get=refuse))
    assert whats(report) == ["the key was refused (HTTP 401)"]
    assert table.pages[0]["values"]["Status"] == "Expired or empty"
    everything = report.text + caplog.text + str(table.pages) + str(state.get(bills.KEY))
    assert "secret" not in everything


def test_a_service_that_does_not_answer_is_no_warning():
    def down(url, **kw):
        raise http.HttpError("HTTP 503", 503)

    s = settings(DEEPSEEK_API_KEY="k")
    r = bills.Row("p", row("DeepSeek API", **{"Next date": DAY + timedelta(days=90)}))
    assert bills.ask(r, s, CONFIG, FakeBotState(), DAY, None, get=down) is None


def test_gmail_tokens_that_google_refuses():
    r = bills.Row("p", row("Gmail tokens (m02, mm and sender)", **{"What it is": "Key or token"}))
    got = bills.ask(r, settings(), CONFIG, FakeBotState(), DAY, None, failing=lambda s: ["mm"])
    assert got.refused and got.text == "not working: mm"
    fine = bills.ask(r, settings(), CONFIG, FakeBotState(), DAY, None, failing=lambda s: [])
    assert fine.text == "working" and not fine.refused


# ----------------------------------------------------------------------------- Claude

def test_claude_is_your_top_up_minus_the_cost_the_bot_counts():
    state = FakeBotState()
    costs.record(state, DAY, "check", 1.0)  # before you typed the top-up
    typed = "20 USD, topped up 29 Dec"
    assert bills.claude_left(state, typed, DAY).number == 20
    costs.record(state, DAY, "check", 3.0)
    assert bills.claude_left(state, typed, DAY).number == 17
    costs.record(state, DAY, "check", 2.0)
    january = date(2027, 1, 2)
    costs.record(state, january, "check", 4.0)
    left = bills.claude_left(state, typed, january)
    assert left.number == 11  # the end of December counts too
    assert "about 11.00 USD left" in left.text
    assert bills.claude_left(state, "30 USD, 3 Jan", january).number == 30  # a new top-up


def test_your_typed_top_up_stays_in_the_table():
    table = FakeProblemTable([row("Claude API (Anthropic Console)", **{
        "Balance now": "20 USD", "Warn below": "2 USD"})])
    state = FakeBotState()
    check(table, state, asker=lambda r: bills.ask(r, settings(), CONFIG, state, DAY, None))
    values = table.pages[0]["values"]
    assert (values["Balance now"], values["Status"]) == ("20 USD", "OK")


def test_a_call_refused_for_credit_warns_at_once_in_the_bot_that_mails():
    prod, state = settings("prod"), FakeBotState()
    assert bills.due_now(prod, CONFIG, state, NOW)
    table = FakeProblemTable([row("Claude API (Anthropic Console)")])

    def ask(r):
        return bills.ask(r, prod, CONFIG, state, DAY, None)

    check(table, state, asker=ask)
    assert not bills.due_now(prod, CONFIG, state, NOW)  # checked today
    state.set(llm.CREDIT_KEY, {"at": "2026-12-29T10:00", "reason": "credit", "kind": "credit"})
    assert bills.due_now(prod, CONFIG, state, NOW)
    assert whats(check(table, state, asker=ask)) == ["nothing is left"]
    assert not bills.due_now(prod, CONFIG, state, NOW)
    assert not bills.due_now(settings("dev"), CONFIG, FakeBotState(), NOW)  # DEV: by hand only


# ------------------------------------------------------------------------- in the bot

def bot(*rows):
    d = fake_desk(settings(), FAKE_TODAY, now=Clock())
    d._track_now = lambda: NOW
    d.bills_table = FakeProblemTable(rows)
    return d


def test_one_mail_and_one_message_for_all_warnings_of_a_day():
    d = bot(row(**{"Next date": DAY + timedelta(days=2)}),
            row("Google Cloud", **{"Next date": DAY}))
    replies = d.bills_command("check")
    assert len(d.mails) == 1 and len(replies) == 1
    mail = str(d.mails[0])
    for text in (mail, replies[0].text):
        assert "is due 31 Dec 2026, in 2 days" in text and "is due 29 Dec 2026, today" in text
        assert "What stops: Coding chats" in text and "https://pay.example" in text
    assert [b[0] for b in replies[0].buttons] == ["✅ Paid / renewed: Claude plan",
                                                 "✅ Paid / renewed: Google Cloud"]
    assert "nothing is due" in d.bills_command("check")[0].text and len(d.mails) == 1


def test_paid_moves_the_date_one_month_on_and_only_once():
    d = bot(row(**{"Next date": DAY + timedelta(days=2)}))
    [reply] = d.bills_command("check")
    data = reply.buttons[0][1]
    assert len(data) <= 64
    assert d.tap(data)[0].text.startswith("✅ Claude plan (the app): the next date is 31 Jan 2027")
    assert d.bills_table.pages[0]["values"]["Next date"] == date(2027, 1, 31)
    assert "already done" in d.tap(data)[0].text
    assert d.bills_table.pages[0]["values"]["Next date"] == date(2027, 1, 31)


@pytest.mark.parametrize("due, repeats, new", [
    (date(2027, 1, 31), "Monthly", date(2027, 2, 28)),
    (date(2026, 10, 15), "Monthly", date(2027, 1, 15)),  # late by months: into the future
    (date(2026, 12, 30), "Yearly", date(2027, 12, 30)), (DAY, "One time", None)])
def test_the_next_date(due, repeats, new):
    assert bills.next_date(due, repeats, DAY) == new


def test_a_one_time_date_is_done_after_the_tap():
    d = bot(row(Repeats="One time", **{"Next date": DAY}))
    [reply] = d.bills_command("check")
    assert "It does not repeat" in d.tap(reply.buttons[0][1])[0].text
    assert check(d.bills_table, d.state, DAY + timedelta(days=8)).warnings == []


def test_bills_lists_the_next_due_first():
    d = bot(row("Google Cloud"), row("Later", **{"Next date": DAY + timedelta(days=60)}),
            row("Soon", **{"Next date": DAY + timedelta(days=3), "Balance now": "4 USD"}))
    [reply] = d.bills_command("")
    lines = reply.text.splitlines()
    assert lines[1:4] == ["- Soon: 1 Jan 2027, in 3 days; 4 USD",
                          "- Later: 27 Feb 2027, in 60 days", "- Google Cloud: no date"]
    assert "bills" in {c["command"] for c in tb.bot_commands()}


def test_only_prod_checks_by_itself_and_the_pc_does_not_write():
    daily = {env: load_settings(env, {}).bills.get("daily") for env in ("dev", "prod", "local")}
    assert daily == {"dev": False, "prod": True, "local": False}
    assert safety.bills_write_target(load_settings("local", {})) is None
    assert safety.bills_write_target(load_settings("dev", {})) == \
        safety.bills_write_target(load_settings("prod", {}))
    assert bot(row(**{"Next date": DAY})).bills_tick() == []


def test_a_table_that_refuses_the_write_still_warns():
    table = FakeProblemTable([row(**{"Next date": DAY})])
    table.update = lambda *a: (_ for _ in ()).throw(http.HttpError("HTTP 400", 400))
    assert whats(check(table, FakeBotState())) == ["is due 29 Dec 2026, today"]
