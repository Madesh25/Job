"""F25-06 (3 Dec, DEV bot): small text fixes.
(1) Only the first part of a long message started with [DEV].
(2) /timetable said "Gmail tokens every 7 days" after the Google app was published.
(3) /gmailtoken on Cloud Run only said the tokens are in Secret Manager.
(4) /contacts said "Apollo 2/75" while /credits said 0/75: the DEV spend is simulated.
(5) /report said "Problems 0" and "Nothing ran today" while both Gmail tokens failed."""

from datetime import date
from types import SimpleNamespace

from jobengine import gmail_renew
from jobengine.config_store import ConfigStore
from jobengine.contacts.credits import CreditBook
from jobengine.screen import timetable
from jobengine.telegram_bot import MESSAGE_LIMIT, TelegramClient
from jobengine.track import daily_report


def test_every_part_of_a_long_message_has_the_label():
    sent = []
    client = TelegramClient.__new__(TelegramClient)
    client._call = lambda method, payload, **kw: sent.append(payload["text"]) or {}
    text = "[DEV] " + "\n".join(f"line {i:04d} " + "x" * 60 for i in range(150))
    client.send_message("1", text)
    assert len(sent) > 1
    assert all(part.startswith("[DEV] ") for part in sent)
    assert all(len(part) <= MESSAGE_LIMIT for part in sent)
    sent.clear()
    client.send_message("1", "no label " + "y" * 5000)
    assert not any(part.startswith("[DEV]") for part in sent)


def test_timetable_token_line_follows_config():
    assert timetable._token_part(ConfigStore.from_values({"gmail.token_days": "0"})) == ""
    assert timetable._token_part(ConfigStore.from_values({})) == "; Gmail tokens every 7 days"


def test_gmailtoken_on_cloud_run_shows_each_token():
    s = SimpleNamespace(app_env="dev", gmail_alerts_token_json_m02='{"a": 1}',
                        gmail_alerts_token_json=None, gmail_sender_token_json=None,
                        gmail_alerts_token_json_mm=None,
                        dev_sender="m02@example.com", prod_sender="mm@example.com")
    text = gmail_renew.cloud_status(s, check=lambda token: "invalid_grant")
    assert "Gmail tokens (Cloud Run, from Secret Manager):" in text
    assert "m02" in text and "NOT working (invalid_grant)" in text
    assert "mm" in text and "not set" in text
    assert "gcloud secrets versions add gmail-m02-token --data-file=<the file>" in text
    assert gmail_renew.failing_tokens(s, check=lambda token: "invalid_grant") == ["m02"]
    assert gmail_renew.failing_tokens(s, check=lambda token: None) == []


def test_simulated_credits_say_so():
    book = CreditBook(ConfigStore.from_values({"credits.apollo": "0/75"}), date(2026, 12, 3))
    assert "simulated" not in book.line()
    book.spend("apollo", 2)
    assert "Apollo 2/75" in book.line()
    assert "simulated outside prod, not written; /credits shows the stored counts" in book.line()


def test_report_says_no_fetch_or_screen():
    text = daily_report.text({}, date(2026, 12, 3), month_cost="", credits="Credits: -")
    assert "No /fetch or /screen today" in text and "Nothing ran today" not in text
