"""F26-03 (7 Dec, Full test 1): /status, /health, /next, /pending, /prep, /stats, /digest and
others answered after 8 to 20 s with nothing shown first ("typing" did not show in Telegram
Web). A command still running after 2.5 s sends "Working on it..."; the answer replaces it."""

import time

import pytest
from test_telegram_bot import CHAT_ID, settings

from jobengine import telegram_bot as tb
from jobengine.screen.desk import Reply

pytestmark = pytest.mark.working_line


class Bot:
    """A fake Bot API that records sends, edits and deletes."""

    def __init__(self):
        self.log = []

    def __call__(self, method, payload, timeout):
        if method == "sendMessage":
            self.log.append(("send", payload["text"]))
            return {"ok": True, "result": {"message_id": len(self.log)}}
        if method == "editMessageText":
            self.log.append(("edit", payload["message_id"], payload["text"]))
        elif method == "deleteMessage":
            self.log.append(("delete", payload["message_id"]))
        return {"ok": True, "result": True}


def run(delay, replies):
    bot = Bot()
    working = tb.Working(tb.TelegramClient(bot), settings(), CHAT_ID, after=0.05)
    with working:
        time.sleep(delay)
    working.deliver(replies)
    return bot.log


def test_a_quick_command_sends_only_its_answer():
    assert run(0, [Reply("Status: all fine")]) == [("send", "[LOCAL] Status: all fine")]


def test_a_slow_command_shows_the_line_then_its_answer_replaces_it():
    log = run(0.2, [Reply("Weekly digest ..."), Reply("Run Log row")])
    assert log == [("send", "[LOCAL] ⏳ Working on it..."),
                   ("edit", 1, "[LOCAL] Weekly digest ..."),
                   ("send", "[LOCAL] Run Log row")]


def test_a_file_answer_removes_the_line_and_sends_the_file():
    log = run(0.2, [Reply("resume", document=("cv.pdf", b"%PDF"))])
    assert log[0] == ("send", "[LOCAL] ⏳ Working on it...")
    assert log[1] == ("delete", 1)


def test_the_bot_uses_it_for_commands(monkeypatch):
    monkeypatch.setattr(tb, "WORKING_AFTER", 0.05)
    bot = Bot()

    class SlowDesk:
        def __getattr__(self, name):
            raise AttributeError(name)

    def slow(update, s, desk):
        time.sleep(0.2)
        return [Reply("Daily report, Mon 07 Dec")]

    monkeypatch.setattr(tb, "desk_replies", slow)
    update = {"update_id": 1, "message": {"chat": {"id": int(CHAT_ID)}, "text": "/report"}}
    tb._handle_one(tb.TelegramClient(bot), settings(), update, None, SlowDesk())
    sends = [entry for entry in bot.log if entry[0] in ("send", "edit")]
    assert sends[0] == ("send", "[LOCAL] ⏳ Working on it...")
    assert sends[1][0] == "edit" and "Daily report, Mon 07 Dec" in sends[1][2]
