"""Mail mode (Telegram /mailmode): "draft" keeps every mail as a Gmail draft (the default);
"send" sends the drafts that pass every check, then shows what was sent.

In "send" mode the drafts are written first, exactly as in "draft" mode. Each one is then
checked twice (mail/preflight.py): the message the bot built, and the draft read back from
Gmail. Only a draft with no problem is sent, with Gmail's drafts.send, at most
`mail.daily_send_cap` (Config, default 10) a day. A draft with any problem stays in Gmail
Drafts and the reason is shown. With DRY_RUN on, the checks run and nothing is sent.
Safe sending (mail/send_guard.py, 28 Oct): an unverified address stays a draft, a domain
without a mail server too, and sending pauses by itself after bounces.
Outside prod every mail goes to your redirect address (safety.route_recipients).

After you applied (5 Nov, the autopilot timetable): you apply the same night, so a job's
mails wait in the queue until its Status is Applied ("I applied" under the resume, the
employer's thank-you mail, or the auto-submit), then go out in the recipient's morning.
The peer mail says "I've applied through the portal" (Cold Mail Templates, 5 Nov). A held
mail leaves the queue (kept as a draft, you are told) when the job closes or moves on
(Rejected, Declined, Expired, Withdrawn, Ghosted, Replied, Screening, Interview, Offer) or
when you did not apply within HOLD_DAYS. Notion Config `mail.after_applied` = `off` sends
without waiting for your application.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from jobengine.bot_state import BotState
from jobengine.drive_client import DriveError
from jobengine.gmail_client import GmailError
from jobengine.logsetup import mask_emails
from jobengine.mail import preflight, send_guard, timing, warmup
from jobengine.mail.drafter import (
    DraftsResult,
    MailDeps,
    _max_kb,
    approved_resume,
    env_where,
    resume_name,
    resume_pdf,
)
from jobengine.mail.templates import KIND
from jobengine.safety import PROD, gmail_write_allowed, route_recipients

log = logging.getLogger("jobengine.mail")

MODE_KEY = "mail.mode"  # bot_state: {"mode": "draft" | "send"}
SENT_KEY = "mail.sent_day"  # bot_state: {"date": <iso date>, "count": <mails sent>}
DRAFT, SEND = "draft", "send"
DEFAULT_DAILY_SENDS = 10
CHECKED = "To, no Cc or Bcc, subject, body, signature, resume attachment, Gmail's copy"
WINDOW_HINT = "/mailqueue shows the queue"
AFTER_KEY = "mail.after_applied"  # Notion Config: "off" sends before you applied too
HOLD = "applied"  # timing.QueueItem.hold: waits for your application
SEND_AFTER = ("Applied", "Followed up")  # the job Status that releases a held mail
MOVED_ON = ("Rejected", "Declined", "Expired", "Withdrawn", "Ghosted", "Replied",
            "Screening", "Interview", "Offer")  # no cold mail is needed any more
HOLD_DAYS = 7  # a held mail for a job you did not apply to leaves the queue after this
# 5 Nov (the autopilot timetable): one mail per check reached about 18 a day, below the
# warm-up cap of 30, and nothing ever left the queue, so mails went out weeks late.
PER_CHECK_KEY = "mail.per_check"  # Notion Config: mails sent per queue check (default 3)
DEFAULT_PER_CHECK = 3
STALE_KEY = "mail.stale_days"  # Notion Config: window days a mail may wait (default 3)
DEFAULT_STALE_DAYS = 3


@dataclass
class SentLine:
    name: str
    to: str
    subject: str
    attachment: str
    kind: str = "mail"  # referral ask (engineers) or cold mail (HR, recruiters, hiring)


@dataclass
class SendResult:
    sent: list[SentLine] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    queued: list[str] = field(default_factory=list)  # wait for the recipient's morning
    held: list[str] = field(default_factory=list)  # wait until you applied to the job
    dry_run: bool = False
    used: int = 0
    cap: int = DEFAULT_DAILY_SENDS
    message: str = ""


FOLLOWUP_KEY = "mail.followup_send"  # Notion Config: "off" leaves follow-ups as drafts


def followup_send(state: BotState | None, config: Any) -> bool:
    """Mail mode send: the bot sends the follow-up drafts too, Tuesday to Thursday in the
    recipient's morning (default on; Notion Config mail.followup_send = off)."""
    return mode(state) == SEND and (config.get(FOLLOWUP_KEY) or "").strip().lower() not in (
        "off", "false", "no")


def queue_followup(s: Any, config: Any, state: BotState | None, now: datetime, *,
                   draft_id: str, job_id: str, page_id: str, name: str, to: str,
                   subject: str, thread_id: str, country: str, signature: str) -> str:
    """Put a follow-up draft in the mail queue; the text says when it goes."""
    window = timing.for_template(timing.window(s.mail, config), "followup")
    at = timing.next_start(window, country, now) if window.enabled else timing.aware(now)
    timing.add(state, timing.QueueItem(
        draft_id=draft_id, job_id=job_id, page_id=page_id, name=name, to=to,
        subject=subject, template="followup", thread_id=thread_id, country=country,
        signature=signature, due=timing.aware(at).astimezone(UTC).isoformat(),
        rank=timing.rank_of("followup", None)))
    return timing.when_text(at)


def after_applied(config: Any) -> bool:
    """Mails wait until you applied (default on; Notion Config mail.after_applied = off)."""
    return (config.get(AFTER_KEY) or "").strip().lower() not in ("off", "false", "no")


def mode(state: BotState | None) -> str:
    value = (state.get(MODE_KEY) or {}) if state is not None else {}
    return SEND if value.get("mode") == SEND else DRAFT


def mode_command(state: BotState | None, args: str, deps: MailDeps | None = None) -> str:
    """/mailmode, /mailmode draft, /mailmode send."""
    word = args.strip().lower()
    resumed = False
    if word in (DRAFT, SEND):
        if state is None:
            return "The mail mode cannot be saved here (no Bot State)."
        state.set(MODE_KEY, {"mode": word})
        if word == SEND:  # after a bounce pause (mail/send_guard.py): you checked them
            resumed = send_guard.resume(state, deps.today() if deps else date.today())
    current = mode(state)
    if word and word not in (DRAFT, SEND):
        return f"Unknown mail mode {word!r}. Send /mailmode draft or /mailmode send."
    if current == SEND:
        text = ("Mail mode: send. Drafts are written, checked (" + CHECKED + ") and sent "
                "when every check passes, within today's cap. Any problem keeps the mail as "
                "a draft. /mailmode draft to only write drafts.")
        if deps is not None:
            config = deps.config()
            text += "\n" + warmup.line(deps.s.mail, state, config, deps.today(),
                                       ceiling(deps, config))
        if resumed:
            text = "Sending starts again after the bounce pause.\n" + text
        why = send_guard.paused(state)
        if why:
            text += f"\nSending is paused: {why}. /mailmode send starts it again."
        return text
    return ("Mail mode: draft. Mails are written as Gmail drafts and never sent; you send "
            "them from Gmail. /mailmode send to let the bot send the drafts that pass every "
            "check.")


def ceiling(deps: MailDeps, config: Any) -> int:
    """Config mail.daily_send_cap. Not set: 10, or the warm-up's last step when it is on."""
    if warmup.enabled(config) and config.get("mail.daily_send_cap") is None:
        default = warmup.steps(deps.s.mail)[-1]
    else:
        default = int(deps.s.mail.get("daily_send_cap", DEFAULT_DAILY_SENDS))
    return max(0, config.get_int("mail.daily_send_cap", default) or 0)


def daily_cap(deps: MailDeps, config: Any, state: BotState | None = None) -> int:
    """Today's cap: the warm-up step of this week (mail/warmup.py), never above the
    ceiling Config mail.daily_send_cap."""
    top = ceiling(deps, config)
    ramp = warmup.cap(deps.s.mail, state, config, deps.today())
    return top if ramp is None else min(top, ramp)


def sent_today(state: BotState | None, today: date) -> int:
    value = (state.get(SENT_KEY) or {}) if state is not None else {}
    return int(value.get("count") or 0) if value.get("date") == today.isoformat() else 0


def _record(state: BotState | None, today: date, count: int) -> None:
    """After each mail sent: today's send count (and the daily report's)."""
    from jobengine.track import day_ledger

    day_ledger.count("mails_sent")
    if state is not None:
        state.set(SENT_KEY, {"date": today.isoformat(), "count": count})
        warmup.mark_first_send(state, today)
        send_guard.record_sent(state, today)


def _append(notes: str | None, line: str) -> str:
    notes = (notes or "").strip()
    return f"{notes}\n{line}" if notes else line


def send_checked(deps: MailDeps, state: BotState | None, drafts: DraftsResult) -> SendResult:
    """Check and send the drafts that `create_drafts` just wrote for one job."""
    config = deps.config()
    today = deps.today()
    s = deps.s
    dry = drafts.dry_run or not gmail_write_allowed(s)
    result = SendResult(dry_run=dry, cap=daily_cap(deps, config, state))
    used = sent_today(state, today)
    try:
        attachment = None
        if (config.get("mail.attach_resume") or "yes").casefold() != "no":
            row = approved_resume(deps, drafts.job_id)
            if row is None:
                raise DriveError("no approved resume for this job")
            attachment = (resume_name(row), resume_pdf(deps, row))
        gmail = None if dry else deps.gmail()
    except (DriveError, GmailError) as exc:
        result.kept = [f"all ({exc})"]
        result.message = send_summary(deps, drafts, result)
        return result
    max_kb = _max_kb(deps, config)
    stop = send_guard.paused(state)
    # The contacts, read once: their Notes, Status and Source (mail/send_guard.py).
    rows = dict(deps.contacts.all_rows()) if deps.contacts is not None else {}
    notes = {pid: v.get("Notes") or "" for pid, v in rows.items()}
    label = s.env_label if s.app_env != PROD else ""
    window = timing.window(s.mail, config)
    now = deps.now()
    values = (deps.jobs.get_values(drafts.job_id) if deps.jobs is not None else None) or {}
    country = str(values.get("Country") or "")
    hold = after_applied(config) and str(values.get("Status") or "") not in SEND_AFTER
    for line, mail in zip(drafts.drafted, drafts.mails, strict=True):
        who = line.name or line.email
        expected = preflight.Expected(
            to=route_recipients([line.email], [], "", s)[0][0], subject=mail.subject,
            signature_text=mail.signature.text, attachment=attachment, max_kb=max_kb,
            env_label=label)
        problems = preflight.check(mail.message, expected)
        try:
            if not problems and gmail is not None:
                problems = preflight.check_raw(gmail.draft_raw(line.draft_id), expected)
            if problems:
                result.kept.append(f"{who}: {'; '.join(problems)}")
                continue
            if stop:
                result.kept.append(f"{who}: sending is paused ({stop}); /mailmode send "
                                   "starts it again")
                continue
            unsafe = send_guard.address_problem(rows.get(line.page_id), line.email, config,
                                                deps.mx)
            if unsafe:
                result.kept.append(f"{who}: {unsafe}")
                continue
            outside = window.enabled and not timing.inside(window, country, now)
            if hold or outside:
                at = timing.next_start(window, country, now) if window.enabled else now
                kind = KIND.get(line.template, "mail")
                if hold:
                    result.held.append(f"{who} ({kind})")
                else:
                    result.queued.append(f"{who} ({kind}): {timing.when_text(at)}")
                if gmail is not None:
                    timing.add(state, timing.QueueItem(
                        draft_id=line.draft_id, job_id=drafts.job_id, page_id=line.page_id,
                        name=who, to=expected.to, subject=mail.subject,
                        template=line.template, thread_id=line.thread_id, country=country,
                        signature=mail.signature.text.strip().splitlines()[0]
                        if mail.signature.text.strip() else "",
                        due=timing.aware(at).astimezone(UTC).isoformat(),
                        hold=HOLD if hold else "",
                        rank=timing.rank_of(line.template, values.get("Screen verdict"))))
                continue
            if used >= result.cap:
                result.kept.append(f"{who}: today's {result.cap} sends are used")
                continue
            size = f" ({len(attachment[1]) / 1024:.0f} KB)" if attachment else ""
            sent_line = SentLine(who, mail.to, mail.subject,
                                 f"{attachment[0]}{size}" if attachment else "none",
                                 KIND.get(line.template, "mail"))
            if gmail is None:
                log.warning("DRY RUN: would send the draft to %s", mask_emails(mail.to))
                result.sent.append(sent_line)
                continue
            sent = gmail.send_draft(line.draft_id)
        except Exception as exc:  # Gmail refused this one: it stays a draft
            log.warning("sending to %s failed: %s", mask_emails(line.email),
                        mask_emails(exc))
            result.kept.append(f"{who}: Gmail refused it ({exc})")
            continue
        used += 1
        _record(state, today, used)
        result.sent.append(sent_line)
        _mark_contacted(deps, line.page_id, notes.get(line.page_id), sent.thread_id or
                        line.thread_id, today)
    if result.sent and not dry and deps.jobs is not None:
        deps.jobs.update(drafts.job_id, {"Last activity date": today})
    result.used = used
    result.message = send_summary(deps, drafts, result)
    return result


def _mark_contacted(deps: MailDeps, page_id: str, notes: str | None, thread_id: str,
                    today: date) -> None:
    """What the daily check does for a sent draft (Module 07), at once."""
    if deps.contacts is None:
        return
    deps.contacts.update(page_id, {
        "Status": "Contacted", "Last contacted": today, "Gmail draft ID": "",
        "Gmail thread ID": thread_id,
        "Notes": _append(notes, f"sent by the bot {today.isoformat()} after the checks")})


def send_summary(deps: MailDeps, drafts: DraftsResult, result: SendResult) -> str:
    total = len(drafts.drafted)
    head = f"Mails for {drafts.company}, {drafts.role}"
    lines = [head]
    if result.dry_run:
        lines.append(f"DRY RUN: {len(result.sent)} of {total} would be sent (every check "
                     "passed); nothing sent and no draft created.")
    else:
        lines.append(f"Sent {len(result.sent)} of {total} from {env_where(deps.s)} after the "
                     f"checks ({CHECKED}):")
    for item in result.sent:
        lines.append(f"- {item.name} ({item.kind}): To {item.to} | Subject: {item.subject} | "
                     f"Attachment: {item.attachment}")
    if result.held:
        verb = "Would wait" if result.dry_run else "Waiting"
        lines.append(f"{verb} until you apply (tap I applied under the resume; the "
                     "employer's thank-you mail counts too), then sent in the recipient's "
                     "morning after the same checks:")
        lines += [f"- {h}" for h in result.held]
    if result.queued:
        verb = "Would wait" if result.dry_run else "Waiting"
        lines.append(f"{verb} for the recipient's morning ({WINDOW_HINT}), then sent by "
                     "itself after the same checks:")
        lines += [f"- {q}" for q in result.queued]
    if result.kept:
        lines.append("Kept as drafts, not sent:")
        lines += [f"- {k}" for k in result.kept]
    if drafts.skipped:
        lines.append(f"Skipped: {'; '.join(drafts.skipped)}")
    if not result.dry_run:
        lines.append(f"{result.used} of {result.cap} sends used today.")
    return "\n".join(lines)


# ---------------------------------------------------------------- the morning queue


def release_held(deps: MailDeps, state: BotState | None, now: datetime,
                 window: timing.Window) -> list[str]:
    """Held mails whose recipient's morning has come: sendable once you applied to the job,
    out of the queue (kept as drafts) when the job moved on or you did not apply in time.
    The job is read only while its window is open, once per job."""
    items = timing.load(state)
    held = [i for i in items if i.hold and (not window.enabled
                                             or timing.inside(window, i.country, now))]
    if not held or deps.jobs is None:
        return []
    status: dict[str, str] = {}
    dropped: dict[str, list[str]] = {}
    stamp = timing.aware(now)
    for item in held:
        if item.job_id not in status:
            values = deps.jobs.get_values(item.job_id) or {}
            status[item.job_id] = str(values.get("Status") or "")
        now_status = status[item.job_id]
        waited = (stamp - datetime.fromisoformat(item.due)).days
        if now_status in SEND_AFTER:
            item.hold = ""
            item.due = stamp.astimezone(UTC).isoformat()
        elif now_status in MOVED_ON or not now_status:
            dropped.setdefault(f"the job is {now_status or 'gone'}", []).append(item.name)
            items.remove(item)
        elif waited >= HOLD_DAYS:
            dropped.setdefault(f"not applied within {HOLD_DAYS} days", []).append(item.name)
            items.remove(item)
    timing.save(state, items)
    return [f"Left the mail queue, kept as drafts ({why}): {', '.join(names)}."
            for why, names in dropped.items()]


def send_due(deps: MailDeps, state: BotState | None) -> str | None:
    """Send one waiting mail whose recipient's morning has come, after the same checks.
    Called every few minutes; None when nothing was due (or today's sends are used)."""
    config = deps.config()
    s = deps.s
    window = timing.window(s.mail, config)
    now = deps.now()
    notes = release_held(deps, state, now, window) + drop_stale(state, config, now, window)
    sent: list[str] = []
    for _ in range(per_check(config)):
        text = _send_one(deps, state, config, window, now)
        if not text:
            break
        sent.append(text)
    lines = [*notes, *sent]
    return "\n".join(lines) if lines else None


def per_check(config: Any) -> int:
    return max(1, config.get_int(PER_CHECK_KEY, DEFAULT_PER_CHECK) or DEFAULT_PER_CHECK)


def stale_days(config: Any) -> int:
    return max(1, config.get_int(STALE_KEY, DEFAULT_STALE_DAYS) or DEFAULT_STALE_DAYS)


def drop_stale(state: BotState | None, config: Any, now: datetime,
               window: timing.Window) -> list[str]:
    """Mails that waited `stale_days` window days (the daily cap was used up) leave the
    queue: they stay drafts in Gmail, for you to send or delete."""
    limit = stale_days(config)
    items = timing.load(state)
    old = [i for i in items if timing.window_days_missed(window, i, now) >= limit]
    if not old:
        return []
    timing.save(state, [i for i in items if i not in old])
    names = ", ".join(f"{i.name} ({KIND.get(i.template, 'mail')})" for i in old)
    return [f"Left the mail queue after {limit} working days without a free send, kept as "
            f"drafts in Gmail (send them yourself or delete them): {names}."]


def _send_one(deps: MailDeps, state: BotState | None, config: Any, window: timing.Window,
              now: datetime) -> str | None:
    s = deps.s
    due = timing.due_items(state, now, window)
    if not due or not gmail_write_allowed(s) or send_guard.paused(state):
        return None  # a bounce pause: the queue waits for /mailmode send
    today = deps.today()
    cap = daily_cap(deps, config, state)
    used = sent_today(state, today)
    if used >= cap:
        return None  # the rest wait for the next morning
    return send_item(deps, state, config, now, due[0])


NO_RESUME = ("followup", "reply")  # follow-ups and answers to a reply carry no attachment


def send_item(deps: MailDeps, state: BotState | None, config: Any, now: datetime,
              item: timing.QueueItem, when: str = "the recipient's morning") -> str:
    """Check one draft again (Gmail's copy) and send it; it leaves the queue either way."""
    s = deps.s
    today = deps.today()
    cap = daily_cap(deps, config, state)
    used = sent_today(state, today)
    kind = KIND.get(item.template, "mail")
    rows = dict(deps.contacts.all_rows()) if deps.contacts is not None else {}
    contact = rows.get(item.page_id) or {}
    # An answer to someone who wrote to you goes to the address their mail came from.
    unsafe = None if item.template == "reply" else send_guard.address_problem(
        contact, str(contact.get("Email") or item.to), config, deps.mx)
    if unsafe:
        timing.remove(state, item.draft_id)
        return f"Not sent, kept as a draft: {item.name}: {unsafe}."
    gmail = deps.gmail()
    try:
        raw = gmail.draft_raw(item.draft_id)
    except Exception:  # sent or deleted in Gmail by you
        timing.remove(state, item.draft_id)
        return (f"{item.name}: the draft is no longer in Gmail (sent or deleted), so it left "
                "the mail queue.")
    followup = item.template in NO_RESUME
    try:
        attachment = None
        if not followup and (config.get("mail.attach_resume") or "yes").casefold() != "no":
            row = approved_resume(deps, item.job_id)
            if row is None:
                raise DriveError("no approved resume for this job")
            attachment = (resume_name(row), resume_pdf(deps, row))
    except (DriveError, GmailError) as exc:
        timing.remove(state, item.draft_id)
        return f"Not sent, kept as a draft: {item.name} ({exc})."
    expected = preflight.Expected(
        to=item.to, subject=item.subject, signature_text=item.signature,
        attachment=attachment, max_kb=_max_kb(deps, config),
        env_label=s.env_label if s.app_env != PROD else "")
    problems = preflight.check_raw(raw, expected)
    if problems:
        timing.remove(state, item.draft_id)
        return f"Not sent, kept as a draft: {item.name}: {'; '.join(problems)}."
    try:
        sent = gmail.send_draft(item.draft_id)
    except Exception as exc:  # Gmail refused it: it stays a draft
        log.warning("sending to %s failed: %s", mask_emails(item.to), mask_emails(exc))
        timing.remove(state, item.draft_id)
        return f"Not sent, kept as a draft: {item.name}: Gmail refused it ({exc})."
    timing.remove(state, item.draft_id)
    used += 1
    _record(state, today, used)
    if not followup:  # a sent follow-up or answer is recorded by the daily check
        _mark_contacted(deps, item.page_id, contact.get("Notes") or "",
                        sent.thread_id or item.thread_id, today)
    if deps.jobs is not None and item.job_id and item.template != "reply":
        deps.jobs.update(item.job_id, {"Last activity date": today})  # an answer: daily check
    local = timing.aware(now).astimezone(timing.zone(item.country))
    left = len(timing.load(state))
    return (f"Sent at {local:%H:%M} {local.tzname()} ({when}), after the "
            f"checks: {item.name} ({kind}) | To {item.to} | Subject: {item.subject}\n"
            f"{used} of {cap} sends used today. {left} "
            f"mail{'' if left == 1 else 's'} wait in the queue.")


def queue_text(deps: MailDeps, state: BotState | None) -> str:
    """/mailqueue: the mails waiting for their recipient's morning."""
    window = timing.window(deps.s.mail, deps.config())
    items = timing.load(state)
    if not window.enabled:
        head = "Send window: off (mails that pass the checks are sent at once)."
    else:
        head = f"Send window: {window.text()}."
    closed = timing.holidays_ahead(window, deps.today()) if window.enabled else []
    if closed:
        head += "\nNo mails on these public holidays (they go out the next working day): " \
            + "; ".join(closed) + "."
    if not items:
        return f"{head}\nNo mail waits in the queue."
    lines = [head, f"{len(items)} mail{'' if len(items) == 1 else 's'} waiting:"]
    for item in sorted(items, key=lambda i: (bool(i.hold), i.rank or timing.OTHER_RANK,
                                             i.due)):
        at = datetime.fromisoformat(item.due).astimezone(timing.zone(item.country))
        when = "after you apply" if item.hold else timing.when_text(at)
        lines.append(f"- {item.name} ({KIND.get(item.template, 'mail')}), "
                     f"{when}: {item.subject}")
    lines.append(f"Each is checked again and sent by itself, up to {per_check(deps.config())} "
                 "every few minutes, follow-ups and the best jobs first. One that waits "
                 f"{stale_days(deps.config())} working days stays a draft.")
    return "\n".join(lines)
