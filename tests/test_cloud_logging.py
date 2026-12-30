"""P17 / F25-16 (4 Dec, DEV on Cloud Run): the Logs Explorer "Warning+" filter showed nothing
from the bot (plain text lines), and every start logged "sender=" with your full address."""

import io
import json
import logging
import re
import sys

import pytest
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


# LOG-20 (29 Dec): 19 lines in a week held a contact's full address.

FULL = re.compile(r"[\w.+-]*\w@[\w-]+\.\w+")


def test_no_line_reaches_the_cloud_with_a_full_address():
    try:
        raise ValueError("Gmail refused o'neil+jobs@mail.acme.co.uk")
    except ValueError:
        record = logging.LogRecord("jobengine.mail", logging.WARNING, "x.py", 1,
                                   "sending to %s failed: %s",
                                   ("jane.doe@acme.com", "<bob_smith@acme.com> is full"),
                                   sys.exc_info())
    message = json.loads(logsetup.CloudJson().format(record))["message"]
    assert message.startswith("sending to ***@acme.com failed: <***@acme.com> is full")
    assert "***@mail.acme.co.uk" in message and not FULL.search(message)
    assert logsetup.mask_emails(None) == "" and logsetup.mask_emails("12:30 @ Cork") == (
        "12:30 @ Cork")


def test_a_dry_run_names_no_contact_in_the_log(tmp_path, caplog):
    """The drafts (/outreach), the sending and the follow-ups (/today), as they run."""
    import test_mail_drafter
    import test_mail_sender
    import test_track_runner

    caplog.set_level(logging.DEBUG)
    test_mail_drafter.test_dry_run_creates_nothing_and_previews(tmp_path)
    test_mail_sender.test_dry_run_checks_but_sends_nothing()
    test_track_runner.test_dry_run_drafts_no_followup_and_applies_no_label()
    said = [r.getMessage() for r in caplog.records]
    for line in ("would create draft to ***@", "would send the draft to ***@",
                 "would draft a follow-up for ***@"):
        assert any(line in m for m in said), line
    assert [m for m in said if FULL.search(m)] == []


# LOG-22 (30 Dec): 1,017 lines in 4 minutes, most of them from the PDF tools.

@pytest.fixture
def cloud_lines(monkeypatch):
    """The lines a bot on Cloud Run would write, with the loggers put back afterwards."""
    root, names = logging.getLogger(), ("fontTools", "weasyprint", "pdfminer")
    handlers, level = root.handlers[:], root.level
    before = {n: (logging.getLogger(n).level, logging.getLogger(n).filters[:]) for n in names}
    out = io.StringIO()
    monkeypatch.setenv("K_SERVICE", "job-engine-prod")
    monkeypatch.setattr(sys, "stderr", out)
    logsetup.setup()
    yield lambda: [json.loads(x) for x in out.getvalue().splitlines()]
    root.handlers[:] = handlers
    root.setLevel(level)
    for name, (old, filters) in before.items():
        logging.getLogger(name).setLevel(old)
        logging.getLogger(name).filters[:] = filters


def test_the_pdf_tools_write_only_warnings(cloud_lines):
    logging.getLogger("fontTools.subset").info("glyf pruned")
    logging.getLogger("weasyprint.progress").info("Step 1 - Fetching and parsing HTML")
    logging.getLogger("weasyprint").warning(
        'Using fontTools instead of HarfBuzz-Subset for font "%s".', "Lato")
    logging.getLogger("weasyprint").warning("Ignored `colour: red` at 1:1, unknown property.")
    logging.getLogger("fontTools.ttLib").error("bad table")
    logging.getLogger("jobengine.resume.render").info("page full")
    assert [x["message"] for x in cloud_lines()] == [
        "Ignored `colour: red` at 1:1, unknown property.", "bad table", "page full"]


@pytest.mark.render
def test_a_real_pdf_writes_no_font_lines(cloud_lines):
    from jobengine.resume.render import render_pdf

    assert render_pdf("<p style='font-family:Lato'>DevOps Engineer</p>").startswith(b"%PDF")
    assert [x for x in cloud_lines() if not x["logger"].startswith("jobengine")] == []
