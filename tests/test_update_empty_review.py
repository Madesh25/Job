"""F26-12 (7 Dec, Full test 1 G-01, G-03): /update said "You still have 1 to review ... every
tip is adopted or rejected" for a month with no tips (the 1 was the Confirm review button), the
button stayed after the tap, and /resume named the autopilot while it was off."""

from datetime import date

from test_holiday import FakeBotState
from test_strategy_runner import deps

from jobengine.strategy import runner
from jobengine.track import holiday


def test_an_open_empty_month_says_so():
    d = deps(key="update_empty")
    run_id = runner.run_update(d).cards[0].buttons[0][1][3:]
    again = runner.run_update(d)
    started = d.state.get(runner.RUN_KEY)["started"]
    assert again.messages == [runner.EMPTY_OPEN.format(started=started)]
    assert again.messages[0].startswith(f"The review of {started} found no tips and is not "
                                        "confirmed yet. Tap Confirm review")
    assert "to review" not in again.messages[0]
    assert [label for label, _ in again.cards[0].buttons] == ["Confirm review"]
    assert runner.confirm_review(d, run_id)[0].startswith("Strategy updated.")


class Desk:
    """strategy_tap without the rest of the desk."""

    def __init__(self, strategy):
        self.strategy = strategy


def test_the_confirm_button_goes_after_the_tap():
    from jobengine.screen.desk import Desk as RealDesk

    d = deps(key="update_empty")
    run_id = runner.run_update(d).cards[0].buttons[0][1][3:]
    replies = RealDesk.strategy_tap(Desk(d), "sc", run_id)
    assert replies[0].edit and replies[0].buttons == []
    assert replies[0].text == "No new tips this month. Review confirmed."
    assert replies[1].text.startswith("Strategy updated.")
    from jobengine.telegram_bot import keyboard

    assert keyboard([]) == {"inline_keyboard": []}  # Telegram removes the buttons


def test_resume_names_the_autopilot_only_when_it_is_on():
    today = date(2026, 12, 7)
    state = FakeBotState()
    holiday.pause(state, "5d", today)
    off = holiday.resume(state, today, autopilot=False)
    assert "the autopilot approves" not in off and "the autopilot is off" in off
    holiday.pause(state, "5d", today)
    assert "the autopilot approves jobs" in holiday.resume(state, today, autopilot=True)
