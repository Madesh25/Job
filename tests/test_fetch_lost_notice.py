"""P22 (F25-32 A, 5 Dec): the 4 Dec 15:13 /fetch on DEV was lost without a word when the
deploy of #455 replaced the Cloud Run instance, and the next /fetch started fresh with no
"already running". A running /fetch is now noted in Bot State: the next start-up says it was
stopped, and a second /fetch while it runs says it is already running."""

from datetime import datetime

from test_telegram_bot import Clock, FakeTelegram, settings

from jobengine import telegram_bot as tb
from jobengine.screen.desk import FETCH_RUNNING_KEY, fake_desk
from jobengine.sweep.fakes import FAKE_TODAY

SUMMARY = "Job search finished\nNew jobs added to Notion: 4"


def desk_at(hour, minute):
    d = fake_desk(settings(), FAKE_TODAY, now=Clock())
    d._track_now = lambda: datetime(2026, 12, 4, hour, minute)
    return d


def texts(fake):
    return [text for _, text in fake.sent]


def test_a_fetch_notes_itself_and_clears_the_note_when_it_ends():
    d = desk_at(15, 13)
    seen = []

    def fetch(progress):
        seen.append(d.state.get(FETCH_RUNNING_KEY))
        return SUMMARY

    tb.run_fetch(tb.TelegramClient(FakeTelegram()), settings(), "1", fetch, desk=d)
    assert seen == [{"at": "2026-12-04T15:13"}]
    assert not d.state.get(FETCH_RUNNING_KEY)
    assert d.interrupted_fetch() is None  # it finished: nothing to say


def test_a_failed_fetch_clears_the_note_too():
    d = desk_at(15, 13)

    def fails(progress):
        raise RuntimeError("Notion down")

    tb.run_fetch(tb.TelegramClient(FakeTelegram()), settings(), "1", fails, desk=d)
    assert not d.state.get(FETCH_RUNNING_KEY)


def test_a_fetch_the_last_instance_died_in_is_told_once_at_start_up():
    d = desk_at(15, 40)
    d.state.set(FETCH_RUNNING_KEY, {"at": "2026-12-04T15:13"})  # the instance was replaced
    [note] = d.interrupted_notes()
    assert note.text == ("⚠️ The /fetch started at 15:13 was stopped by a restart (a deploy "
                         "or Cloud Run) before it finished. Send /fetch again.")
    assert d.interrupted_notes() == []  # told once


def test_the_polling_bot_says_it_at_start_up():
    d = desk_at(15, 40)
    d.state.set(FETCH_RUNNING_KEY, {"at": "2026-12-04T15:13"})
    fake = FakeTelegram()
    tb.run(settings(), tb.TelegramClient(fake), max_polls=0, desk=d)
    assert any("The /fetch started at 15:13 was stopped by a restart" in t
               for t in texts(fake))


def test_a_second_fetch_while_one_runs_says_already_running():
    d = desk_at(15, 20)
    d.state.set(FETCH_RUNNING_KEY, {"at": "2026-12-04T15:13"})
    fake = FakeTelegram()
    asked = []
    tb.run_fetch(tb.TelegramClient(fake), settings(), "1", lambda p: asked.append(1) or SUMMARY,
                 desk=d)
    assert asked == []
    assert texts(fake) == ["[LOCAL] /fetch is already running (started 15:13). Its result "
                           "comes here when it ends."]
    assert d.state.get(FETCH_RUNNING_KEY) == {"at": "2026-12-04T15:13"}  # not cleared


def test_an_old_note_does_not_block_a_new_fetch():
    d = desk_at(16, 0)
    d.state.set(FETCH_RUNNING_KEY, {"at": "2026-12-04T15:13"})  # 47 minutes ago
    asked = []
    tb.run_fetch(tb.TelegramClient(FakeTelegram()), settings(), "1",
                 lambda p: asked.append(1) or SUMMARY, desk=d)
    assert asked == [1]
