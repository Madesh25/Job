"""/runnow <step>: a scheduled step now, the way the schedule runs it (AUTO-MON-02, 14 Dec).

Why: the autopilot runs by itself at fixed times (07:00 and 19:30 India time, the 21:45
report, the 22:00 nudge, ...). To test it, or to look at it whenever you want, a step must
run when you (or Claude Code on your Telegram) have the time, not only at its time. Each
step here calls the same code as the schedule (the Cloud Run task and the laptop tick),
with only the time check skipped:

- it runs even when its Config switch is off (to test it before you turn it on);
- it is NOT counted as today's run: the scheduled one still comes at its time;
- every other rule stays: /pause, the day's approval limit, apply.submit (a dry run stays
  a dry run), the blocked sites;
- it gets its Run Log row with Step "/runnow <step>", told apart from the scheduled rows.

/runnow alone lists the steps with their times.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from jobengine.jobctl import CONTROL
from jobengine.screen import autopilot, check, schedule

if TYPE_CHECKING:  # pragma: no cover
    from jobengine.screen.desk import Desk, Reply

Fetch = Callable[[Callable[[str], None]], str]

# word -> (the Run Log name of the scheduled step, what it does), in the day's order.
STEPS: dict[str, tuple[str, str]] = {
    "morning": ("Morning check", "Notion, Gmail tokens, credits, what would stop the run"),
    "autopilot": ("Autopilot", "fetch, screen, approve the best, resumes, contacts, drafts"),
    "apply": ("Auto-apply", "the Apply today card, then the queue fills the next form (1 "
              "per run on Cloud Run, up to 3 on your laptop; dry run unless apply.submit is "
              "on)"),
    "check": ("Afternoon check", "/fetch and /screen of the new jobs"),
    "lookup": ("Company look-up", "one more round for the jobs that wait for a description, "
               "without a new search"),
    "daily": ("Daily check", "sent mails, replies, Applied from thank-you mails, follow-ups"),
    "report": ("Daily report", "the evening report, Telegram and email"),
    "nudge": ("Apply nudge", "the 22:00 message with the jobs ready to apply"),
}
ALIASES = {"health": "morning", "autoapply": "apply", "queue": "apply",
           "afternoon": "check", "today": "daily", "tracking": "daily", "evening": "report"}
# The Notion Config switch of each step (off: the step runs now anyway).
SWITCHES = {"morning": "schedule.health", "autopilot": schedule.SWITCH_KEY,
            "apply": "apply.auto", "check": check.SWITCH_KEY, "lookup": check.SWITCH_KEY,
            "daily": "schedule.tracking",
            "report": "schedule.report", "nudge": "schedule.nudge"}
# What a step that ran and had nothing to send means.
QUIET = {
    "morning": "The morning check had nothing to send.",
    "autopilot": "The autopilot had nothing to say (no Notion here?).",
    "apply": ("Nothing to fill: no job with an approved resume waits in the queue (Config "
              "apply.auto must be true for the queue to take new jobs; /autoapply adds them "
              "by hand)."),
    "check": ("Not run: a /fetch, /screen or /autopilot is running (try again when it ends), "
              "or /fetch is not available here."),
    "lookup": "No waiting job is left to look up.",
    "daily": "A quiet check: nothing new. Its Run Log row keeps what it looked at.",
    "report": "The report had nothing to send.",
    "nudge": "No job with a built resume waits to be applied (or /pause is on): no nudge.",
}
USAGE = "Send /runnow <step>, for example /runnow autopilot."


def step_of(args: str) -> str | None:
    word = (args or "").strip().lower().lstrip("/").split(" ")[0]
    word = ALIASES.get(word, word)
    return word if word in STEPS else None


def _on(config: Any, word: str) -> bool:
    default = "false" if word in ("autopilot", "apply", "check",
                                         "lookup") else "true"
    value = str(config.get(SWITCHES[word]) or default).strip().lower()
    return value not in ("false", "off", "no")


def times(desk: Desk) -> dict[str, str]:
    """When each step runs by itself, in the report time zone (India by default)."""
    from jobengine.track import apply_today, daily_report, health_report, nudge, timed

    config = desk.deps.config()

    def at(key: str, default: str) -> str:
        return f"{schedule._time(config.get(key), default):%H:%M}"

    return {
        "morning": at(health_report.TIME_KEY, health_report.DEFAULT_TIME),
        "autopilot": schedule.plan(desk).when_text(),
        "apply": (f"card {at(apply_today.TIME_KEY, apply_today.DEFAULT_TIME)}, "
                  "queue every 15 minutes"),
        "check": ", ".join(f"{t:%H:%M}" for t in check.times(desk)),
        "lookup": "after the afternoon check",
        "daily": " and ".join(f"{t:%H:%M}" for t in timed.times(config)),
        "report": at(daily_report.TIME_KEY, daily_report.DEFAULT_TIME),
        "nudge": at(nudge.TIME_KEY, nudge.DEFAULT_TIME),
    }


def menu_text(desk: Desk) -> str:
    config = desk.deps.config()
    when = times(desk)
    zone = daily_report_zone(config)
    lines = [f"▶️ Run a scheduled step now, to test it ({zone} times):", ""]
    for word, (name, what) in STEPS.items():
        off = "" if _on(config, word) else f" (off: Config {SWITCHES[word]})"
        lines.append(f"/runnow {word} - {name}, {when[word]}{off}: {what}")
    lines += ["", "It runs the same code as the schedule, even when its switch is off. It "
              "does not count as today's run: the scheduled one still comes. Every other "
              "rule stays (/pause, the approval limit, apply.submit, blocked sites). Each "
              "run gets a Run Log row named /runnow <step>."]
    return "\n".join(lines)


def daily_report_zone(config: Any) -> str:
    from jobengine.track import daily_report

    return daily_report.zone(config).key


def head(desk: Desk, word: str) -> str:
    name = STEPS[word][0]
    return (f"▶️ Run now: {name} (by hand, the scheduled code). The scheduled run still "
            f"comes at {times(desk)[word]}.")


def run(desk: Desk, word: str, fetch: Fetch | None,
        progress: Callable[[str], None]) -> list[Reply]:
    """The step's replies (the scheduled step's own, forced); [] when it had nothing."""
    from jobengine.screen.desk import Reply

    if word == "morning":
        return desk.health_report_tick(force=True)
    if word == "autopilot":
        return autopilot.scheduled(desk, fetch, progress, force=True) or []
    if word == "apply":  # AUTO-MON-05: each stage in the progress message
        progress("Apply today card...")
        card = desk.apply_today_tick(force=True)
        progress("Apply today card sent" if card else "Apply today card: nothing to send")
        return [*card, *desk.autoapply_tick(progress=progress)]
    if word == "check":
        return check.scheduled(desk, fetch, progress, force=True) or []
    if word == "lookup":
        busy = CONTROL.running
        if busy is not None:  # FETCH-45 A: one clear reason, not two
            return [Reply(f"Not started: {busy} is running. Send /runnow lookup again when it "
                          "ends (/end stops it).")]
        return check.look_up(desk, progress, force=True) or []
    if word == "daily":
        return desk.tracking_tick(force=True)
    if word == "report":
        return desk.daily_report_tick(force=True)
    if word == "nudge":
        return desk.nudge_tick(force=True)
    raise ValueError(f"unknown step {word}")


def command(desk: Desk, args: str, fetch: Fetch | None,
            progress: Callable[[str], None]) -> list[Reply]:
    """/runnow [step]: the menu, or the step now with a first line that says so."""
    from jobengine.screen.desk import Reply

    word = step_of(args)
    if word is None:
        text = menu_text(desk)
        if (args or "").strip():
            text = f"No step called \"{args.strip()}\". {USAGE}\n\n{text}"
        return [Reply(text)]
    if word == "daily" and desk.track is None:
        return [Reply("The daily check needs tracking (Gmail and Notion): not available "
                      "here (see the startup log).")]
    replies = run(desk, word, fetch, progress)
    return [Reply(head(desk, word)), *(replies or [Reply(QUIET[word])])]
