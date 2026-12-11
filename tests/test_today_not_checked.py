"""F26-11 (7 Dec, Full test 1 F-01): /today said "Nothing new since the last check." though
both Gmail tokens had failed and no mail was read."""

from datetime import date, datetime

from jobengine.track.runner import DailyReport

FAILED = "the secret holds the token and then more text"


def report(sender):
    return DailyReport(day=date(2026, 12, 7), since=datetime(2026, 12, 2, 10, 57),
                       last_check=datetime(2026, 12, 3, 10, 57),
                       tokens={"alerts": FAILED, "sender": sender})


def test_a_failed_token_says_the_mail_was_not_checked():
    text = report(FAILED).short_text()
    assert "Nothing new since the last check." not in text
    assert text.endswith("Mail not checked: the Gmail token failed (see above, /gmailtoken). "
                         "Nothing is lost: the next check reads from 03 Dec 10:57.")
    assert "Mail not checked" in report(FAILED).text()  # the Run Log page says it too


def test_with_the_sender_token_working_the_mail_is_read():
    text = report(None).short_text()
    assert text.endswith("Nothing new since the last check.")
    assert "Mail not checked" not in text
