"""FEAT-05 (your choice, 8 Dec): an urgent Telegram message for what needs you at once, and
one pinned "To do now" list that keeps itself up to date and is unpinned when empty."""

from datetime import date, datetime
from types import SimpleNamespace

import pytest

from jobengine import llm
from jobengine import telegram_bot as tb
from jobengine.bot_state import FakeBotState
from jobengine.config_store import ConfigStore
from jobengine.contacts import connections
from jobengine.settings import load_settings
from jobengine.track import todo_now

S = load_settings("local", {})
NOW = datetime(2026, 12, 8, 7, 30)
ALL_SALARIES = ConfigStore.from_values({"apply.salary.poland": "PLN 20000 a month",
                                        "apply.salary.netherlands": "EUR 65000 a year",
                                        "apply.salary.ireland": "EUR 60000 a year"})


def keys(state, config=ALL_SALARIES):
    return [i.key for i in todo_now.items(state, S, config, NOW)]


def test_nothing_open_is_an_empty_list():
    assert keys(FakeBotState()) == []


def test_ai_gmail_salary_and_the_key_end():
    state = FakeBotState()
    state.set(llm.CREDIT_KEY, {"at": "2026-12-08T07:00", "kind": "key", "reason": "HTTP 401"})
    state.set(todo_now.TOKENS_KEY, {"day": "2026-12-08", "problems": {"m02": "invalid_grant",
                                                                     "mm": None}})
    config = ConfigStore.from_values({"apply.salary.ireland": "EUR 60000 a year",
                                      todo_now.KEY_ENDS: "2026-12-12"})
    found = {i.key: i for i in todo_now.items(state, S, config, NOW)}
    assert set(found) == {"ai", "gmail.m02", "salary", "keyend"}
    assert found["ai"].urgent and "the Anthropic key was refused" in found["ai"].text
    assert "Gmail token m02 does not work (invalid_grant)" in found["gmail.m02"].text
    # APPLY-27 B: only Poland has no visa minimum to use
    assert "Config for Poland: add apply.salary.poland" in found["salary"].text
    assert found["salary"].urgent
    assert not found["keyend"].urgent and "ends on 12 Dec" in found["keyend"].text


def test_a_form_waiting_for_an_answer():
    state = FakeBotState()
    state.set("dryrun.runs", {"items": [
        {"id": "a", "at": "2026-12-08T06:00:00", "job": "MongoDB, SRE", "status": "new",
         "open": ["How did you hear about us?"]},
        {"id": "b", "at": "2026-12-08T06:10:00", "job": "Acme, SRE", "status": "approved",
         "open": ["Visa?"]}]})
    [item] = todo_now.items(state, S, ALL_SALARIES, NOW)
    assert item.key == "forms" and item.urgent
    assert "MongoDB, SRE waits for an answer" in item.text and "How did you hear" in item.text


def test_the_linkedin_export_has_a_done_button(monkeypatch):
    state = FakeBotState()
    monkeypatch.setattr(connections, "last_import", lambda st: (date(2026, 10, 23), 4524))
    [item] = todo_now.items(state, S, ALL_SALARIES, NOW)
    assert item.key == "linkedin" and item.done_button and not item.urgent
    todo_now.mark_done(state, "linkedin", NOW.date())
    assert todo_now.items(state, S, ALL_SALARIES, NOW) == []


class Client:
    def __init__(self):
        self.calls, self.next_id = [], 100

    def send_message(self, chat, text, buttons=None, column=False, silent=False):
        self.next_id += 1
        self.calls.append(("send", text, silent))
        return self.next_id

    def edit_message(self, chat, message_id, text, buttons=None, column=False):
        self.calls.append(("edit", message_id, text))

    def pin_message(self, chat, message_id):
        self.calls.append(("pin", message_id))

    def unpin_message(self, chat, message_id):
        self.calls.append(("unpin", message_id))


def test_the_pinned_list_lives_and_goes():
    state, client = FakeBotState(), Client()
    ai = todo_now.Item("ai", "AI stopped.", urgent=True)
    gmail = todo_now.Item("gmail.mm", "Gmail token mm does not work.", urgent=True)
    tb._show_todo(client, S, state, [ai], NOW)
    assert [c[0] for c in client.calls] == ["send", "send", "pin"]
    assert client.calls[0][1].endswith("Needs you now: AI stopped.") and not client.calls[0][2]
    assert "To do now" in client.calls[1][1] and client.calls[1][2]  # silent
    client.calls.clear()
    tb._show_todo(client, S, state, [ai], NOW)
    assert client.calls == []  # the same list: nothing sent, no sound
    tb._show_todo(client, S, state, [ai, gmail], NOW)
    assert [c[0] for c in client.calls] == ["send", "edit"]  # only the new item rings
    client.calls.clear()
    tb._show_todo(client, S, state, [], NOW)
    assert [c[0] for c in client.calls] == ["unpin", "edit"]
    assert client.calls[1][2].endswith("Nothing needs you now.")


@pytest.mark.todo_now
def test_the_done_button_clears_the_item(monkeypatch):
    state, client = FakeBotState(), Client()
    desk = SimpleNamespace(state=state, s=S, deps=SimpleNamespace(config=lambda: ALL_SALARIES),
                           tracking_now=lambda: NOW)
    monkeypatch.setattr(connections, "last_import", lambda st: (date(2026, 10, 23), 4524))
    monkeypatch.setattr(todo_now, "check_tokens", lambda *a, **k: None)
    tb.refresh_todo(client, S, desk, force=True)
    assert any("LinkedIn connections export" in c[1] for c in client.calls if c[0] == "send")
    query = {"id": "q", "from": {"id": S.telegram_chat_id}, "data": "td:linkedin",
             "_answered": True}
    tb.handle_callback(client, S, query, desk)
    assert client.calls[-1][0] in ("unpin", "edit") and "Nothing needs you now" in str(
        client.calls[-1])


def test_tokens_are_checked_once_a_day():
    state, asked = FakeBotState(), []
    s = S.model_copy(update={"gmail_alerts_token_json_mm": "{}"})

    def check(token):
        asked.append(token)
        return "invalid_grant"

    todo_now.check_tokens(state, s, NOW.date(), check)
    todo_now.check_tokens(state, s, NOW.date(), check)
    assert len(asked) >= 1 and len(asked) <= 2  # m02 (when set) and mm, once
    assert state.get(todo_now.TOKENS_KEY)["problems"]["mm"] == "invalid_grant"
