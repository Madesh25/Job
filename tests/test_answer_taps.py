"""Buttons answered the moment they arrive (LOG-05, 24 Nov: an Approve tapped while another job
ran was answered late and Telegram said "query is too old and response timeout expired")."""

from test_telegram_bot import settings, tap

from jobengine import telegram_bot as tb
from jobengine.jobctl import CONTROL


class Client:
    def __init__(self, updates=()):
        self.updates = list(updates)
        self.events = []

    def get_updates(self, offset, timeout):
        out, self.updates = self.updates, []
        return out

    def answer_callback(self, callback_id, text=None, alert=False):
        self.events.append(("window" if alert else "answer", callback_id, text))

    def send_message(self, chat_id, text, *args, **kwargs):
        self.events.append(("send", text))

    def typing(self, chat_id):
        pass


def test_a_tap_is_answered_before_it_waits_its_turn():
    client = Client([tap(1, "ap:pl-clean")])
    queued = []

    def dispatch(update):
        client.events.append(("queued", update["update_id"]))
        queued.append(update)

    tb.poll_once(client, settings(), None, dispatch=dispatch)
    assert client.events == [
        ("answer", "cb1", "Checking the job link, then building your resume..."),
        ("queued", 1)]
    assert queued[0]["callback_query"]["_answered"] is True


def test_the_toast_says_when_it_waits_for_a_running_job():
    client = Client()
    with CONTROL.job("/fetch"):
        started = CONTROL.started
        assert tb.answer_tap_now(client, settings(), tap(2, "sk:pl-clean")) is False
        tb.answer_tap_now(client, settings(), tap(3, "nx:1"))
    said = f"Waiting: this runs after /fetch, started {started}."
    assert client.events == [("window", "cb2", said), ("answer", "cb3", said)]


def test_two_taps_on_a_waiting_button_run_once():
    """BOT-02: and a tap after it has started is a new one."""
    client, queued = Client(), []
    with CONTROL.job("/fetch"):
        client.updates = [tap(4, "sk:a"), tap(5, "sk:a"), tap(6, "sk:b")]
        tb.poll_once(client, settings(), None, dispatch=queued.append)
    assert [u["update_id"] for u in queued] == [4, 6]
    assert client.events[1][2].startswith("It waits already: it runs once, after /fetch")
    tb.handle_callback(client, settings(), queued[0]["callback_query"], None)
    tb.handle_callback(client, settings(), queued[1]["callback_query"], None)
    with CONTROL.job("/fetch"):
        assert tb.answer_tap_now(client, settings(), tap(7, "sk:a")) is False
    tb.WAITING_TAPS.starts(tap(7, "sk:a")["callback_query"])


def test_behind_a_job_without_a_name_the_short_note():
    client = Client()
    tb.answer_tap_now(client, settings(), tap(8, "ap:z"), busy=True)
    tb.WAITING_TAPS.starts(tap(8, "ap:z")["callback_query"])
    assert client.events == [("answer", "cb8", "Waiting: this runs after what the bot does now.")]


def test_answered_once_and_only_for_your_chat():
    client = Client()
    update = tap(3, "ap:x")
    tb.answer_tap_now(client, settings(), update)
    tb.answer_tap_now(client, settings(), update)  # already answered
    tb.handle_callback(client, settings(), update["callback_query"], None)  # no second answer
    assert [e for e in client.events if e[0] == "answer"] == [
        ("answer", "cb3", "Checking the job link, then building your resume...")]
    other = Client()
    tb.answer_tap_now(other, settings(), tap(4, "ap:x", user="999"))
    tb.answer_tap_now(other, settings(), {"update_id": 5, "message": {"text": "/help"}})
    assert other.events == []


def test_a_tap_handled_at_once_is_still_answered_there():
    client = Client()
    tb.handle_callback(client, settings(), tap(6, "nx:1")["callback_query"], None)
    assert client.events[0] == ("answer", "cb6", tb.TAP_TOASTS["nx"])
