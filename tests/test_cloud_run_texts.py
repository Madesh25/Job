"""P15 / F25-15 and F25-26 (4 Dec, DEV on Cloud Run): the /fetch Workday line said "it
refused this PC", and "Still working on it" told you to read and restart the bot window,
with no [DEV] label. On Cloud Run they say so."""

from datetime import UTC, datetime

from test_telegram_bot import settings

from jobengine import telegram_bot as tb
from jobengine.sweep.sources.ats import WorkdayTurns

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)


def test_the_workday_line_names_cloud_run():
    turns = WorkdayTurns({}, None, NOW, "Cloud Run")
    turns.total = 31
    turns.refused_until = NOW.replace(hour=16)
    assert "it refused Cloud Run earlier" in turns.line()
    assert "this PC" not in turns.line()


def test_still_working_on_cloud_run_is_labelled_and_names_the_logs():
    sent = []

    class Client:
        def send_message(self, chat, text, *a, **kw):
            sent.append(text)

    s = settings().model_copy(update={"app_env": "dev", "env_label": "[DEV]"})
    tb.SlowWatch(Client(), "1", "ap:x", seconds=0.01, s=s)._fire()
    assert sent[0].startswith("[DEV] Still working on it")
    assert "send /bug" in sent[0] and "bot window" not in sent[0]
    sent.clear()
    tb.SlowWatch(Client(), "1", "ap:x", seconds=0.01, s=settings())._fire()
    assert "bot window" in sent[0]
