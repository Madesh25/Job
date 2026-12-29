"""F26-13 (7 Dec, Full test 1): the small wording fixes, one PR."""

from datetime import date

from jobengine import next_steps
from jobengine import telegram_bot as tb
from jobengine.apply import answers
from jobengine.bot_state import FakeBotState
from jobengine.outreach import planner
from jobengine.screen.desk import gap_key
from jobengine.screen.models import plain_role
from jobengine.sweep.models import MAX_DROPPED_PER_REASON, LossReport
from jobengine.track import audit
from jobengine.track.commands import overdue


def test_unknown_command_names_the_closest_and_plain_text_points_to_next():  # G-07
    assert tb.unknown_text("fetchh") == ("Unknown command /fetchh. Did you mean /fetch? Send "
                                         "/help for all.")
    assert tb.unknown_text("xyz") == "Unknown command /xyz. Send /help to see the commands."
    assert "/next for what to do now" in tb.PLAIN_TEXT
    assert "--fake" not in tb.reply_for("/restart", tb_settings())  # G-06


def tb_settings():
    from test_telegram_bot import settings

    return settings()


def test_followups_say_how_late():  # F-02
    assert overdue(date(2026, 11, 4), date(2026, 12, 7)) == " (33 days overdue)"
    assert overdue(date(2026, 12, 6), date(2026, 12, 7)) == " (1 day overdue)"
    assert overdue(date(2026, 12, 9), date(2026, 12, 7)) == ""


def test_audit_names_the_error_log_rows():  # G-02
    assert audit.logged_line({"Error": 2, "Warning": 40, "Site problem": 6}, 0) == \
        "Error Log: 2 error rows, 46 warning or site rows"
    assert audit.logged_line(None, 3) == "3 errors logged"


def test_end_stops_without_the_failure_mark():  # G-05
    edits = []

    class Client:
        def edit_message(self, chat_id, message_id, text, buttons=None, column=False):
            edits.append(text)

    progress = tb.ProgressMessage.__new__(tb.ProgressMessage)
    progress.client, progress.chat_id, progress.s = Client(), "1", tb_settings()
    progress.message_id, progress.name, progress.clock = 5, "/fetch", lambda: 0.0
    progress.stopped()
    assert edits[-1].endswith("⏹ /fetch stopped by /end.") and "❌" not in edits[-1]


def test_fetchreport_keeps_jobs_not_postings_and_no_screen_with_0_new():  # B-03
    loss = LossReport()
    for city in range(30):
        loss.add("adzuna", "same job in another city", "Job A | Co")
        loss.add("adzuna", "same job in another city", f"Job {city} | Co")
    kept = [e for e in loss.dropped if e[1] == "same job in another city"]
    assert len(kept) == MAX_DROPPED_PER_REASON  # 25 jobs, not 25 postings of 2 jobs
    assert next_steps.hint("fetchreport", "", "🆕 0 new · 🔁 95 seen before") == \
        "/pending for the jobs already screened."


def test_role_without_the_register_name():  # B-05
    assert plain_role("DevOps Engineer with Data @ Acaisoft Poland Sp. z o.o.", "Acaisoft") == \
        "DevOps Engineer with Data"


def test_saved_answers_that_ask_the_same_are_one_line():  # D-02
    state = FakeBotState()
    state.set(answers.KEY, {"items": [
        {"q": "Driving licence", "a": "Yes"}, {"q": "Driver license", "a": "yes"},
        {"q": "Current employer", "a": "Acme"}, {"q": "Current company", "a": "Acme"},
        {"q": "Notice period", "a": "1 month"}]})
    lines = answers.pack_lines(state)
    assert len(lines) == 2 + 3
    assert any(line.startswith("- Driving licence / Driver license") for line in lines)


def test_gap_spellings_are_one_gap():  # D-09
    assert gap_key("AWS certifications") == gap_key("AWS certification")
    assert gap_key("Azure Kubernetes Service (AKS)") == gap_key("Azure Kubernetes Service")
    assert gap_key("AWS") == "aws" and gap_key("Kubernetes") == gap_key("kubernetes")


def test_outreach_names_what_is_missing():  # E-05
    text = planner.status_text(FakeBotState(), _Config(), date(2026, 12, 7))
    assert "Tomba not set" not in text
    assert "Tomba no credit count (no Notion Config credits.tomba row)" in text


class _Config:
    def get(self, key):
        return None

    def get_int(self, key, default=None):
        return default

    def updated(self, key):
        return None
