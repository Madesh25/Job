"""P17 / F25-16 (4 Dec, DEV on Cloud Run): the Logs Explorer "Warning+" filter showed nothing
from the bot (plain text lines), and every start logged "sender=" with your full address."""

import json
import logging

from test_telegram_bot import settings

from jobengine import logsetup
from jobengine.main import banner, sender_label


def test_cloud_run_lines_are_json_with_a_severity():
    record = logging.LogRecord("jobengine.sweep", logging.WARNING, "x.py", 1,
                               "%s skipped: %s", ("jooble", "JOOBLE_API_KEY missing"), None)
    line = json.loads(logsetup.CloudJson().format(record))
    assert line == {"severity": "WARNING", "message": "jooble skipped: JOOBLE_API_KEY missing",
                    "logger": "jobengine.sweep"}


def test_json_only_on_cloud_run(monkeypatch):
    root = logging.getLogger()
    saved = root.handlers[:]
    try:
        monkeypatch.setenv("K_SERVICE", "job-engine-dev")
        logsetup.setup()
        assert isinstance(root.handlers[0].formatter, logsetup.CloudJson)
    finally:
        root.handlers[:] = saved
    monkeypatch.delenv("K_SERVICE")
    assert not logsetup.on_cloud_run()


def test_the_start_line_names_the_mailbox_not_the_address():
    s = settings()
    dev = s.model_copy(update={"gmail_sender": s.dev_sender})
    assert sender_label(dev) == "m02" and "sender=m02" in banner(dev)
    assert "@" not in banner(dev)
    assert sender_label(s.model_copy(update={"gmail_sender": ""})) == "none"
