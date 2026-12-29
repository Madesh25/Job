"""AUTO-MON-05 (16 Dec, your ask): "/runnow apply" showed nothing in the chat for 77 s, then
everything at once. Every /runnow step now gets the progress message at once (as /fetch does),
edited with each stage; a quiet step ends in that message; /runnow apply sends each form's
result as soon as it is done."""

from test_apply_queue import make_desk as queue_desk
from test_autopilot_schedule import make_desk
from test_telegram_bot import settings

from jobengine import telegram_bot as tb
from jobengine.screen import run_now


class Chat:
    """Bot API that records sends and edits in order."""

    def __init__(self):
        self.events = []

    def __call__(self, method, payload, timeout):
        if method == "sendMessage":
            self.events.append(("send", payload["text"]))
            return {"ok": True, "result": {"message_id": len(self.events)}}
        if method == "editMessageText":
            self.events.append(("edit", payload["text"]))
            return {"ok": True, "result": True}
        return {"ok": True, "result": True}


def run(desk, word):
    chat = Chat()
    tb.run_now(tb.TelegramClient(chat), settings(), "1", desk, None, word, clock=lambda: 0.0)
    return chat.events


def test_every_step_shows_its_progress_message_first(tmp_path):
    d = make_desk(tmp_path)
    seen = []
    real = d.run_now_command

    def step(*args, **kwargs):
        seen.append(len(chat_events))
        return real(*args, **kwargs)

    for word, name in (("nudge", "Apply nudge"), ("report", "Daily report"),
                       ("morning", "Morning check")):
        chat_events: list = []
        d.run_now_command = step
        events = run(d, word)
        chat_events.extend(events)
        kind, text = events[0]
        assert kind == "send" and f"{name} started (run now)" in text, (word, events)
    d.run_now_command = real


def test_a_quiet_step_ends_in_its_progress_message(tmp_path):
    d = make_desk(tmp_path)
    events = run(d, "nudge")
    assert [kind for kind, _ in events] == ["send", "edit"]
    assert events[-1][1].endswith(f"/runnow nudge done in under a minute: "
                                  f"{run_now.QUIET['nudge']}")


def test_a_failing_step_ends_its_progress_message(tmp_path):
    d = make_desk(tmp_path)

    def broken(*args, **kwargs):
        raise RuntimeError("Notion 503")

    d.run_now_command = broken
    events = run(d, "report")
    assert events[0][0] == "send"
    assert any(kind == "edit" and "❌ /runnow report stopped after" in text
               for kind, text in events)
    assert events[-1] == ("send", "[LOCAL] /runnow report failed: Notion 503")


def test_apply_says_each_stage_and_sends_each_result_at_once():
    d = queue_desk(webhook=True)
    d.autoapply_command("")
    d.autoapply_tick()  # "Is your laptop on?"
    d.tap("lp:no")
    sent, stages = [], []
    d.notify = sent.append
    left = d.autoapply_tick(progress=stages.append)
    assert stages[0].startswith("Filling 1 of 4 on Cloud Run: ")
    assert stages[1].startswith("1 of 4 done: ") and stages[1].endswith("(result sent)")
    assert [r.text for r in sent][:1] and all(r.text.startswith("dry run ") for r in sent)
    assert [r.text for r in left] == [
        "Filled 3 queued form(s) (results above). 1 more wait: Cloud Run fills 1 every 15 "
        "minutes."]


def test_the_queue_question_is_a_stage_too():
    d = queue_desk(webhook=True)
    d.autoapply_command("")
    stages = []
    [ask] = d.autoapply_tick(progress=stages.append)
    assert ask.text.startswith("\U0001F4BB Is your laptop on?")
    assert stages == ["Queue: 4 waiting; asked \"Is your laptop on?\" (Cloud Run fills them "
                      "after 15 minutes without an answer)"]
