"""/timetable (5 Nov, the autopilot timetable): when everything runs, in your time and
theirs, from the settings in force (yaml and Notion Config), plus your part.

Times are in the report time zone (India by default); the mail windows are shown in your
time for today, so a European clock change (last Sunday of March and October) shows itself.
"""

from __future__ import annotations

from datetime import datetime, time
from typing import TYPE_CHECKING, Any

from jobengine.mail import timing
from jobengine.screen import check, schedule
from jobengine.track import apply_today, daily_report, health_report, nudge, timed

if TYPE_CHECKING:
    from jobengine.screen.desk import Desk


def _window_here(w: timing.Window, country: str, local: datetime) -> str:
    """The recipient's window today, in your time ("12:30 to 15:30")."""
    tz = timing.zone(country)
    day = local.astimezone(tz).date()
    start = datetime.combine(day, w.start, tzinfo=tz).astimezone(local.tzinfo)
    end = datetime.combine(day, w.end, tzinfo=tz).astimezone(local.tzinfo)
    return f"{start:%H:%M} to {end:%H:%M}"


def _start(window: str) -> time:
    """The start of a "12:30 to 15:30" window."""
    hour, minute = window.split(" ", 1)[0].split(":")
    return time(int(hour), int(minute))


def _token_part(config: Any) -> str:
    """F25-06 (3 Dec): "Gmail tokens every 7 days" only while Config gmail.token_days says
    so; the Google app was published on 12 Nov (token_days 0)."""
    from jobengine.gmail_renew import token_days

    days = token_days(config)
    return f"; Gmail tokens every {days} days" if days > 0 else ""


def text(desk: Desk) -> str:
    config = desk.deps.config()
    local = daily_report.local(desk.tracking_now(), config)
    p = schedule.plan(desk)
    w = timing.window(desk.s.mail, config)
    from jobengine.screen import autopilot

    lines = [f"🗓 Timetable ({local.tzname() or 'your time'}; today {local:%a %d %b})", "",
             "Every day:"]
    # 3 Dec (Phase 24): the lines came in the order of the code (06:30, 07:30, 21:30, 12:30,
    # 08:30 ...); each item now keeps its time and its own sub-lines, and they are sorted.
    day: list[tuple[time, list[str]]] = []
    untimed: list[str] = []  # shown after the timed ones
    health = schedule._time(config.get(health_report.TIME_KEY), health_report.DEFAULT_TIME)
    day.append((health, [f"{health:%H:%M} Morning check (tokens, keys, Notion, AI credit) and "
                         "today's steps"]))
    if p.on:
        for i, at in enumerate(p.starts):
            item = [f"{at:%H:%M} Autopilot ({p.days_text(p.days_for(at))}): fetch, screen, "
                    "approve the best, resumes, contacts, drafts"]
            if i == 0:
                item.append(f"   Approvals: {autopilot.day_approvals(desk)} a day; a morning "
                            f"run uses at most {autopilot.share(desk)}% of the day.")
            day.append((at, item))
    else:
        day.append((p.starts[0] if p.starts else time(0),
                    [f"Autopilot: off (it would run {p.when_text()}); Config "
                     f"{schedule.SWITCH_KEY} = true turns it on."]))
    for at in timed.times(config) if timed.enabled(config) else ():
        quiet = " (a quiet morning one sends nothing)" if at.hour < 12 else ""
        day.append((at, [f"{at:%H:%M} Daily check (replies, applications, rejections, "
                         f"follow-ups){quiet}"]))
    if check.status_text(desk).startswith("Afternoon check: on"):
        first = check.times(desk)
        day.append((first[0] if first else time(15), [check.status_text(desk)]))
    if w.enabled:
        pl = _window_here(w, "Poland", local)
        ie = _window_here(w, "Ireland", local)
        day.append((_start(pl), [f"{pl} Mails to Poland and the Netherlands "
                                 f"({w.start:%H:%M} to {w.end:%H:%M} their time, "
                                 f"{w.days_text_short()})"]))
        item = [f"{ie} Mails to Ireland. Follow-ups Tue to Thu only; public holidays "
                "skipped; a mail waits until you applied."]
        ahead = timing.holidays_ahead(w, local.date())
        if ahead:  # TT-01 (6 Nov): name the days, as /mailqueue does
            item.append("   No mails on these public holidays (next 14 days): "
                        + "; ".join(ahead) + ".")
        elif w.holidays:
            item.append("   No public holiday in Poland, the Netherlands or Ireland in the "
                        "next 14 days.")
        day.append((_start(ie), item))
    else:
        untimed.append("Mails: sent at once (Config mail.send_window = off).")
    if apply_today.is_on(config):
        at = schedule._time(config.get(apply_today.TIME_KEY), apply_today.DEFAULT_TIME)
        day.append((at, [f"{at:%H:%M} Apply today: the 3 to 5 best fresh jobs"]))
    day.append((time(7), ["07:00 to 23:45 Reply pings every 15 minutes (with Send in their "
                          "morning)"]))
    report = daily_report.report_time(config)
    day.append((report, [f"{report:%H:%M} Daily report (Telegram and email)"]))
    if (config.get(nudge.SWITCH_KEY) or "true").strip().lower() != "false":
        at = schedule._time(config.get(nudge.TIME_KEY), nudge.DEFAULT_TIME)
        day.append((at, [f"{at:%H:%M} Apply nudge: you apply to tonight's jobs"]))
    for _at, item in sorted(day, key=lambda entry: entry[0]):  # stable: same time, same order
        lines += item
    lines += untimed
    lines += ["", "Every week:",
              "Sat 11:00 New companies from the visa sponsor lists (/newcompanies)",
              "Sun 09:00 Link check (closed jobs Expired), 10:00 job board check",
              "Sun 19:30 Screening check (10 verdicts to tick in Notion)",
              "Sun 20:00 Weekly digest, spot check (2 resumes) and the Weekly Audit page",
              "", "Every month:",
              "Friday evening before /fetch closes: /update research, for your Saturday review",
              "", "Your part: read the morning summary (2 min); apply at 22:00 and tap I applied;"
              " answer replies; Saturday /newcompanies (and /update once a month); Sunday "
              "spot check and the audit with Opus" + _token_part(config) + "."]
    return "\n".join(lines)
