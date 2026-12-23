"""AUTO-MON-09 (23 Dec 12:49 IST, /runnow autopilot on DEV): the summary said "Drafts are in
Gmail" in a dry run, and "the jobs were screened now instead" with 0 screened; the Form rules
table the bot could not see was "Page gone (404)" in the Error Log (22 Dec)."""

from datetime import date

from test_autopilot import make_desk

from jobengine.apply import form_rules
from jobengine.screen import autopilot, batch
from jobengine.screen.runner import fake_deps
from jobengine.settings import load_settings
from jobengine.track.error_log import cause_of


class Report:
    def __init__(self, drafts):
        self.approved, self.drafts, self.verdict = True, drafts, "Apply high"
        self.resume = "resume saved"

    def line(self, i):
        return f"{i}. job: {self.drafts}"


def test_the_drafts_line_says_what_happened(tmp_path):
    desk = make_desk(tmp_path)
    text = autopilot._summary(desk, [Report("2 Gmail drafts")], 0)
    assert autopilot.DRAFTS_IN_GMAIL in text
    dry = autopilot._summary(desk, [Report("DRY RUN: 3 drafts not created")], 0)
    assert autopilot.DRAFTS_DRY_RUN in dry and "Drafts are in Gmail" not in dry
    none = autopilot._summary(desk, [Report("no drafts (no contacts found)")], 0)
    assert autopilot.NO_DRAFTS in none and "Drafts are in Gmail" not in none


def test_no_batch_line_when_the_ai_screened_nothing():
    s = load_settings("local", environ={})
    deps = fake_deps(s)
    deps.llm(None).batch_ok = lambda _stage: False
    batch.submit(s, deps, date(2026, 10, 1))  # screens every job now
    again = batch.submit(s, deps, date(2026, 10, 1))  # nothing left to screen
    assert not any("half-price batch" in e for e in again.errors)


def test_a_form_rules_table_the_bot_cannot_see():
    def refused():
        raise RuntimeError("HTTP 404 for POST https://api.notion.com/v1/data_sources/x/query")

    rules = form_rules.load(refused)
    assert rules.error == form_rules.NOT_CONNECTED_NOTE
    assert "Connections" in rules.error and "Page gone" not in rules.error

    def down():
        raise RuntimeError("HTTP 503 Service Unavailable")

    assert form_rules.load(down).error.startswith("Form rules not read (HTTP 503")


def test_the_error_log_names_a_notion_table_not_connected():
    want = "Notion table not connected to the bot (404)"
    assert cause_of("form rules not read: HTTP 404 for POST "
                    "https://api.notion.com/v1/data_sources/43d6/query") == want
    assert cause_of("Notion said object_not_found") == want
    assert cause_of("careers page not read gamma.io: HTTP 404") == "Page gone (404)"
