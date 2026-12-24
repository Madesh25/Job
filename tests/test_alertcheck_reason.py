"""F26-04 (7 Dec, Full test 1 B-04): /alertcheck said "Reading Gmail failed: m02:
JSONDecodeError: Extra data: line 2 column 1 (char 418)" where /health and /gmailtoken say it
plainly; /fetch said only "Email alerts: failed this time" (B-01)."""

import json

from jobengine.settings import load_settings
from jobengine.sweep.sources import gmail_alerts

TOKEN = json.dumps({"refresh_token": "made-up", "client_id": "x"})


def reason_for(raw):
    try:
        json.loads(raw)
    except json.JSONDecodeError as exc:
        return gmail_alerts._failure(exc)
    raise AssertionError("not an error")


def test_a_secret_with_extra_text_is_said_plainly():
    assert reason_for(f"{TOKEN}\n{TOKEN}") == (
        f"the token secret holds the token and then more text (from line 2, character "
        f"{len(TOKEN) + 1}): add a new secret version with only the one JSON object "
        "(/gmailtoken shows how)")
    assert reason_for("not json").startswith("the token secret is not valid JSON")


def test_an_expired_token_is_said_plainly():
    exc = RuntimeError("('invalid_grant: Token has been expired or revoked.', {...})")
    assert gmail_alerts._failure(exc).startswith("Google refused the token (invalid_grant")
    assert gmail_alerts._failure(TimeoutError("slow")) == "TimeoutError: slow"


def test_alertcheck_gives_the_plain_reason():
    def broken():
        json.loads(f"{TOKEN}\nextra")

    text = gmail_alerts.check(load_settings("local", {}), load_messages=broken)
    assert text.startswith("Reading Gmail failed: the token secret holds the token and then "
                           "more text")
    assert "JSONDecodeError" not in text


def test_fetch_says_which_fix_email_alerts_need():
    from datetime import date

    from jobengine.sweep.models import SourceResult
    from jobengine.sweep.runner import fake_deps, run_sweep

    s = load_settings("local", {})
    deps = fake_deps(s)
    deps.gmail = lambda: SourceResult("gmail", skipped_reason=(
        "gmail failed: m02: the token secret holds the token and then more text (from line "
        "2, character 418): add a new secret version with only the one JSON object "
        "(/gmailtoken shows how)"))
    summary = run_sweep(s, deps, date(2026, 10, 1))
    assert "Email alerts: failed: a Gmail token needs a fix (/gmailtoken)" in summary.not_checked
