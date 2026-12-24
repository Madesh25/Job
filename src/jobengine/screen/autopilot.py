"""/autopilot: from new postings to Gmail drafts in one command.

1. Fetch new jobs (the /fetch sweep).
2. Screen them in a half-price batch (/screen batch). While Anthropic works on it, long
   polling checks it every `screening.autopilot_check_minutes` and carries on by itself; with
   the webhook, /autopilot again carries on.
3. Save the answers (/screen collect), then approve the best Apply high and Apply normal jobs,
   at most `screening.autopilot_approvals` a day. Apply low and Needs review stay in /pending.
4. For each approved job: build the resume and save it (as "Approve resume" does), find
   contacts within this week's outreach budget (paid lookups only in prod with DRY_RUN false),
   add your LinkedIn connections there (Autopilot B: those with an email get the referral
   ask in the drafts, the others a LinkedIn message to send yourself), and write Gmail
   drafts. Drafts are never sent.
5. One summary message, then each resume PDF with an "I applied" button.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from jobengine import http
from jobengine.contacts import finder as contact_finder
from jobengine.llm import LLMError
from jobengine.mail import drafter as mail_drafter
from jobengine.mail import sender as mail_sender
from jobengine.resume import builder as resume_builder
from jobengine.screen import batch
from jobengine.screen import schedule as autopilot_schedule
from jobengine.screen.models import JobRow
from jobengine.screen.runner import ScreenError

if TYPE_CHECKING:
    from jobengine.screen.desk import Desk, Reply

log = logging.getLogger("jobengine.screen.autopilot")

AUTO_VERDICTS = ("Apply high", "Apply normal")
RUN_KEY = "autopilot.run"  # bot_state: {"since": <iso time>} while its batch works
DAY_KEY = "autopilot.day"  # bot_state: {"date": <iso date>, "count": <jobs approved>}
DEFAULT_APPROVALS = 10
DEFAULT_CHECK_MINUTES = 5

MORNING_FULL = ("Screening: this morning's share ({share}% of today's limit) is used; the "
                "rest waits for the evening run, with the freshest jobs.")

Progress = Callable[[str], None]
Fetch = Callable[[Progress], str]


@dataclass
class JobReport:
    job_id: str
    company: str
    role: str
    verdict: str
    url: str | None
    resume: str = ""
    contacts: str = ""
    drafts: str = ""
    pdf: tuple[str, bytes] | None = None
    approved: bool = False
    pack: list[str] = field(default_factory=list)  # the Apply pack (PR 11)
    mail: str | None = None  # mail mode send: what was sent and what was kept, and why
    ask: str | None = None  # a question to answer by reply (the company's email domain)
    referrals: str = ""  # your LinkedIn connections there (Autopilot B)
    linkedin: str | None = None  # the LinkedIn messages to send yourself

    def line(self, number: int) -> str:
        steps = ", ".join(p for p in (self.resume, self.contacts, self.referrals, self.drafts)
                          if p)
        text = f"{number}. {self.company}, {self.role} ({self.verdict}): {steps}"
        return f"{text}\n   {self.url}" if self.url else text


APPROVALS_KEY = "screening.autopilot_approvals"  # Notion Config wins over the yaml
SHARE_KEY = "screening.morning_share"  # Notion Config: % of the day a morning run may use
DEFAULT_SHARE = 60


def day_approvals(desk: Desk) -> int:
    """Approvals a day, both runs together (5 Nov: 10, what you apply to in one evening)."""
    default = int(desk.s.screening.get("autopilot_approvals", DEFAULT_APPROVALS))
    return max(0, desk.deps.config().get_int(APPROVALS_KEY, default) or 0)


def later_run_today(desk: Desk) -> bool:
    """The schedule is on and a later start time is still to come today (the 07:00 run
    while 19:30 is ahead): this run leaves a share of the day for it."""
    p = autopilot_schedule.plan(desk)
    if not p.on:
        return False
    now = autopilot_schedule.local_now(desk, p)
    today = [at for at in p.starts if now.weekday() in p.days_for(at)]
    return any(now.time() < at for at in today[1:]) and now.time() >= today[0] \
        if today else False


def share(desk: Desk) -> int:
    value = desk.deps.config().get_int(SHARE_KEY, DEFAULT_SHARE)
    return min(100, max(0, DEFAULT_SHARE if value is None else value))


def run_cap(desk: Desk, total: int) -> int:
    """What this run may use of a day's total: all of it, or the morning share."""
    return round(total * share(desk) / 100) if later_run_today(desk) else total


def approvals_limit(desk: Desk) -> int:
    return run_cap(desk, day_approvals(desk))


def screening_room(desk: Desk) -> int | None:
    """Jobs this run may screen (None: the whole day's room, as /screen)."""
    if not later_run_today(desk):
        return None
    from jobengine.screen import daily

    cap = run_cap(desk, daily.daily_limit(desk.s))
    return max(0, cap - daily.used_today(desk.state, desk.today()))


def check_seconds(desk: Desk) -> float:
    minutes = float(desk.s.screening.get("autopilot_check_minutes", DEFAULT_CHECK_MINUTES))
    return max(1.0, minutes) * 60


def approved_today(desk: Desk) -> int:
    day = desk.state.get(DAY_KEY) or {}
    return int(day.get("count") or 0) if day.get("date") == desk.today().isoformat() else 0


def run(desk: Desk, fetch: Fetch | None, progress: Progress) -> list[Reply]:
    """/autopilot. A batch that still waits is collected first, without a new fetch."""
    from jobengine.screen.desk import NO_TARGET, Reply

    if desk.repo is None:
        return [Reply(NO_TARGET)]
    lines: list[str] = []
    try:
        if batch.waiting_rows(desk.deps) or desk.state.get(RUN_KEY):
            lines.append("Autopilot: carrying on with the batch that was sent before "
                         "(no new fetch).")
        else:
            if fetch is not None:
                progress("Fetching new jobs")
                lines.append(fetch(progress))
            room = screening_room(desk)
            if room == 0:
                lines.append(MORNING_FULL.format(share=share(desk)))
            else:
                progress("Sending the new jobs to the half-price batch")
                summary = batch.submit(desk.s, desk.deps, desk.today(), limit=room)
                lines.append(summary.text().replace(batch.COLLECT_HINT, ""))
        return _collect_then_finish(desk, lines, progress)
    except (ScreenError, LLMError, http.HttpError) as exc:
        lines.append(f"Autopilot stopped: {exc}")
        return [Reply("\n\n".join(lines))]


def tick(desk: Desk) -> list[Reply] | None:
    """Long polling calls this every few minutes: carries on once the batch has ended."""
    if desk.repo is None or not desk.state.get(RUN_KEY):
        return None
    try:
        if batch.ended(desk.deps) is False:
            return None
        return _collect_then_finish(desk, ["Autopilot: the half-price batch has answered."],
                                    lambda text: None)
    except (ScreenError, LLMError, http.HttpError) as exc:
        from jobengine.screen.desk import Reply

        log.warning("autopilot check failed: %s", exc)
        desk.state.delete(RUN_KEY)
        return [Reply(f"Autopilot stopped: {exc}. Send /autopilot to try again.")]


def scheduled(desk: Desk, fetch: Fetch | None, progress: Progress,
              force: bool = False) -> list[Reply] | None:
    """The morning schedule (screen/schedule.py): carry on with a waiting run, else start
    today's run when it is due. None when there is nothing to do or to say. `force`
    (/runnow autopilot, AUTO-MON-02): start it now, not marked, so today's runs still come."""
    if desk.repo is None:
        return None
    if desk.state.get(RUN_KEY):
        return tick(desk)
    if force:
        return run(desk, fetch, progress)
    at = autopilot_schedule.due(desk)
    if at is None:
        return None
    autopilot_schedule.mark_started(desk, at)
    replies = run(desk, fetch, progress)
    if replies:
        p = autopilot_schedule.plan(desk)
        replies[0].text = (f"Scheduled autopilot ({at:%H:%M} {p.zone.key}):\n\n"
                           + replies[0].text)
    return replies


def _collect_then_finish(desk: Desk, lines: list[str], progress: Progress) -> list[Reply]:
    from jobengine.screen.desk import Reply

    if batch.waiting_rows(desk.deps):
        progress("Checking the half-price batch")
        summary = batch.collect(desk.s, desk.deps, desk.today())
        lines.append(summary.text())
        if batch.waiting_rows(desk.deps):  # still working
            desk.state.set(RUN_KEY, {"since": desk.now().isoformat()})
            lines.append(_wait_text(desk))
            return [Reply("\n\n".join(lines))]
    desk.state.delete(RUN_KEY)
    return _finish(desk, lines, progress)


def _wait_text(desk: Desk) -> str:
    if desk.s.bot_mode == "webhook" and autopilot_schedule.plan(desk).on:
        return ("The scheduled check (every 30 minutes after each start) carries on by itself "
                "when the answers are in: it approves the best jobs, builds resumes, finds "
                "contacts and writes Gmail drafts. You can also send /autopilot again later.")
    if desk.s.bot_mode == "webhook":
        return ("Send /autopilot again in about an hour: it saves the answers, then approves "
                "the best jobs, builds resumes, finds contacts and writes Gmail drafts.")
    minutes = round(check_seconds(desk) / 60)
    return (f"I check the batch every {minutes} minutes and carry on by myself: save the "
            "answers, approve the best jobs, build resumes, find contacts and write Gmail "
            "drafts. You can also send /autopilot again later.")


def _candidates(desk: Desk) -> tuple[list[JobRow], int]:
    """Apply high and Apply normal jobs, best first, and today's room for approvals.
    AUTO-MON-08 (23 Dec, DEV): every country and day, in the /pending order. The country and
    the day last chosen in /pending (desk.ranked) only change what /pending shows; they left
    an Apply normal job in Poland out while Netherlands or Today was chosen."""
    room = max(0, approvals_limit(desk) - approved_today(desk))
    return [r for r in desk.all_ranked() if r.screen_verdict in AUTO_VERDICTS], room


# FETCH-18 step 2 (your decision, 23 Dec): a job whose company job list was read in full
# without it ("not on <company>'s own job list (likely a ghost job ...)") keeps that note and
# shows it in /pending, but the autopilot never approves it by itself: it waits for you.
GHOST_LEFT = "left in /pending for you: not on the company's own job list (likely a ghost job)"


def ghost_note(body: list[str]) -> str:
    """The "not on its own job list" note of a page (job_links), or "". Only the latest
    site check counts (FETCH-19 part B: a later note takes a wrong ghost mark back)."""
    latest = next((b for b in reversed(body) if b.startswith("Company site check (")), "")
    if "own job list" in latest and "ghost job" in latest and "could not be checked" not in latest:
        return latest
    return ""


def _ghost(desk: Desk, row: JobRow) -> bool:
    try:
        return bool(desk.repo and ghost_note(desk.repo.read_body(row.page_id)))
    except Exception:  # Notion did not answer: the job goes on as before
        return False


def _count_approval(desk: Desk) -> None:
    desk.state.set(DAY_KEY, {"date": desk.today().isoformat(),
                             "count": approved_today(desk) + 1})


def _first_line(text: str) -> str:
    return (text or "").strip().splitlines()[0] if (text or "").strip() else "no details"


def _prepare(desk: Desk, row: JobRow) -> JobReport:
    """Resume, contacts and drafts for one approved job. A failed step stops only this job."""
    assert desk.repo is not None
    report = JobReport(row.page_id, row.company, row.role, row.screen_verdict or "", row.url)
    if desk.resume is None:
        report.resume = "resume building is not available here, left in /pending"
        return report
    desk.repo.update(row.page_id, {"Status": "Approved"})
    built = resume_builder.build_resume(desk.resume, row.page_id)
    if not built.ok or not built.log_id:
        # Back to the review list: it does not use one of today's approvals.
        desk.repo.update(row.page_id, {"Status": "Screened"})
        report.resume = f"resume not built ({_first_line(built.message)}), left in /pending"
        return report
    report.approved = True
    if built.pdf is not None:
        report.pdf = (built.filename or "resume.pdf", built.pdf)
    saved = resume_builder.finalise(desk.resume, built.log_id)
    if saved.status != "approved":
        report.resume = f"resume built, not saved ({_first_line(saved.message)})"
        return report
    report.resume = "resume saved"
    report.pack = [r.text for r in desk.apply_pack(row.page_id)]
    if desk.contacts is None:
        return report
    from jobengine.outreach import planner

    c = desk.contacts
    values = (desk.repo.get_values(row.page_id) if desk.repo else None) or {}
    decision = planner.plan(c.state, c.config(), c.reference(), values, row.page_id, c.today(),
                            desk.usable_providers())
    found = contact_finder.find_contacts(c, row.page_id, paid=decision.outreach)
    ids: list[str] = []
    if found.status == "waiting_domain":
        report.contacts = "contacts wait for the company's email domain (answer below)"
        report.ask = found.message
        _referrals(desk, row.page_id, report)  # drafted with the others once you answer
        return report
    if found.status != "done":
        report.contacts = f"no contacts ({_first_line(found.message)})"
    else:
        contact_finder.on_contacts_ready(row.page_id, found.contacts)
        ids = [x.page_id for x in found.contacts if getattr(x, "page_id", None)]
        report.contacts = f"{len(ids)} contact{'' if len(ids) == 1 else 's'}" + (
            "" if decision.outreach else " (apply only: free sources)")
    ids += _referrals(desk, row.page_id, report)
    if not ids or desk.mail is None:
        return report
    drafts = mail_drafter.create_drafts(desk.mail, row.page_id)
    if not drafts.ok:
        report.drafts = f"no drafts ({_first_line(drafts.message)})"
    elif desk.sending() and drafts.drafted:
        sent = mail_sender.send_checked(desk.mail, desk.state, drafts)
        verb = "would be sent (DRY RUN)" if sent.dry_run else "sent"
        report.drafts = f"{len(sent.sent)} of {len(drafts.drafted)} mails {verb}" + (
            f", {len(sent.queued)} wait for the recipient's morning" if sent.queued else ""
        ) + (f", {len(sent.held)} wait until you apply" if sent.held else ""
        ) + (f", {len(sent.kept)} kept as drafts" if sent.kept else "")
        report.mail = sent.message
    elif drafts.dry_run:
        report.drafts = f"DRY RUN: {len(drafts.drafted)} drafts not created"
    else:
        count = len(drafts.drafted)
        report.drafts = f"{count} Gmail draft{'' if count == 1 else 's'}"
    return report


def _referrals(desk: Desk, job_id: str, report: JobReport) -> list[str]:
    """Autopilot B: your LinkedIn connections at the company. Those with an email become
    contacts of the job, so the drafts include the referral ask (draft mode only: in mail
    mode send they are listed, never mailed by themselves); the others get a LinkedIn
    message to send yourself. Returns the contact ids added."""
    from jobengine.contacts import connections

    if desk.repo is None:
        return []
    try:
        values = desk.repo.get_values(job_id) or {}
        matches = desk._connections_at(values)
        if not matches:
            return []
        today = desk.today()
        mailable = connections.mailable(matches, today)
        if desk.sending() or desk.mail is None or desk.contacts is None \
                or desk.contacts.contacts is None:
            mailable = []
        chosen = desk.add_referral_contacts(job_id, values, mailable) if mailable else []
        mailed = {m.row.person.name for m in mailable}
        rest = [m for m in matches if m.row.person.name not in mailed]
        parts = []
        if chosen:
            parts.append(f"{len(chosen)} connection{'' if len(chosen) == 1 else 's'} in the "
                         "drafts (referral ask)")
        if rest:
            parts.append(f"{len(rest)} LinkedIn message{'' if len(rest) == 1 else 's'} to "
                         "send yourself (below)")
            report.linkedin = desk.referral_messages(values, rest)
        report.referrals = ", ".join(parts)
        return [x.page_id for x in chosen if getattr(x, "page_id", None)]
    except Exception as exc:  # the job's resume and contacts stay as they are
        log.warning("autopilot referrals failed for %s: %s", job_id, exc)
        report.referrals = f"connections not checked ({exc})"
        return []


def _prepare_safely(desk: Desk, row: JobRow) -> JobReport:
    try:
        return _prepare(desk, row)
    except Exception as exc:  # one job's failure never stops the others
        log.exception("autopilot failed for %s", row.page_id)
        values = (desk.repo.get_values(row.page_id) if desk.repo else None) or {}
        return JobReport(row.page_id, row.company, row.role, row.screen_verdict or "", row.url,
                         resume=f"stopped: {exc}",
                         approved=values.get("Status") in resume_builder.BUILDABLE_STATUSES)


def _finish(desk: Desk, lines: list[str], progress: Progress) -> list[Reply]:
    from jobengine.screen.desk import MAX_TEXT, Reply, short_id
    from jobengine.track import holiday

    rows, room = _candidates(desk)
    back = holiday.active(desk.state, desk.today())
    if back is not None:  # Autopilot I8: found and screened, nothing approved or mailed
        lines.append(f"🏖 Holiday mode until {back:%a %d %b}: {holiday.STOPS}. {len(rows)} "
                     "Apply high or Apply normal jobs wait in /pending. /resume ends it.")
        return [Reply("\n\n".join(t for t in lines if t))]
    welcome = holiday.ended(desk.state, desk.today())  # the first run on the day you are back
    if welcome:
        lines.insert(0, welcome)
    reports: list[JobReport] = []
    done = 0
    for row in rows:
        if done >= room:
            break
        if _ghost(desk, row):  # FETCH-18 step 2: never approved by the autopilot itself
            reports.append(JobReport(row.page_id, row.company, row.role,
                                     row.screen_verdict or "", row.url, resume=GHOST_LEFT))
            continue
        progress(f"Job {done + 1} of {min(room, len(rows))}: resume, contacts and drafts for "
                 f"{row.company}")
        report = _prepare_safely(desk, row)
        reports.append(report)
        if report.approved:
            done += 1
            _count_approval(desk)
    over = len(rows) - len(reports)
    from jobengine.track import run_log

    # S10 (23 Nov, your ask): the summary names only the jobs that need you; the list of
    # every job is in the Run Log page (the resumes and the asks follow here as before).
    full = "\n\n".join(t for t in [*lines, _summary(desk, reports, over)] if t)
    short = "\n\n".join(t for t in [*lines, _summary(desk, reports, over, short=True)] if t)
    replies = [Reply(run_log.brief(full, short))]
    for report in reports:
        if report.ask:
            replies.append(Reply(report.ask))
        if report.mail:
            replies.append(Reply(report.mail))
        if report.linkedin:
            replies.append(Reply(report.linkedin[:MAX_TEXT]))
        if report.pdf is not None:
            buttons: list[tuple[str, str]] = []
            if report.resume == "resume saved":
                buttons = [("I applied", f"ia:{short_id(report.job_id)}")]
            replies.append(Reply(f"{report.company}, {report.role}: {report.resume}", buttons,
                                 document=report.pdf))
        replies.extend(Reply(text) for text in report.pack)
    return replies


def _summary(desk: Desk, reports: list[JobReport], over: int, short: bool = False) -> str:
    """The run's summary; `short` (S10) lists only the jobs that need you (no resume)."""
    approved = [r for r in reports if r.approved]
    listed = [(i, r) for i, r in enumerate(reports, 1)
              if not short or not r.approved or r.resume != "resume saved"]
    if short and listed:
        listed_lines = ["\u26a0\ufe0f Needs you:", *(r.line(i) for i, r in listed)]
    else:
        listed_lines = [r.line(i) for i, r in listed]
    if not approved:
        text = "Autopilot done: no new Apply high or Apply normal job approved."
        if over:
            text += f" Today's limit ({approvals_limit(desk)}) is reached: {over} wait."
        lines = [text, *listed_lines]
        return "\n".join([*lines, "Send /pending to review the other screened jobs."])
    counts: dict[str, int] = {}
    for r in approved:
        counts[r.verdict] = counts.get(r.verdict, 0) + 1
    split = ", ".join(f"{counts[v]} {v}" for v in AUTO_VERDICTS if counts.get(v))
    out = [f"Autopilot done: {len(approved)} job{'' if len(approved) == 1 else 's'} approved "
           f"({split}).", *listed_lines]
    if over and later_run_today(desk):
        out.append(f"{over} more wait in /pending: this morning run approves at most "
                   f"{approvals_limit(desk)} of the day's {day_approvals(desk)}, the evening "
                   "run the rest (with the freshest jobs).")
    elif over:
        out.append(f"{over} more wait for tomorrow (at most {day_approvals(desk)} a day).")
    if desk.sending() and mail_sender.after_applied(desk.deps.config()):
        out.append("Mail mode send: the mails that passed every check wait until you apply "
                   "(details below). Apply on the job page tonight, then tap I applied under "
                   "the resume: the mails go out in the recipient's next morning. /pending "
                   "has the rest.")
    elif desk.sending():
        out.append("Mail mode send: mails that passed every check were sent (details below); "
                   "the rest stay in Gmail Drafts. Apply on the job page, then tap I applied "
                   "under the resume. /pending has the rest.")
    elif any(r.drafts.endswith(("Gmail draft", "Gmail drafts")) for r in approved):
        out.append(DRAFTS_IN_GMAIL)
    elif any(r.drafts.startswith("DRY RUN") for r in approved):
        out.append(DRAFTS_DRY_RUN)  # AUTO-MON-09: no draft exists in a dry run
    else:
        out.append(NO_DRAFTS)
    return "\n".join(out)


DRAFTS_IN_GMAIL = ("Drafts are in Gmail and never sent by themselves: read them, send them, "
                   "apply on the job page, then tap I applied under the resume. /pending has "
                   "the rest.")
# AUTO-MON-09 (23 Dec, /runnow autopilot on DEV): the Run Log said "DRY RUN: 3 drafts not
# created" while the summary said the drafts were in Gmail.
DRAFTS_DRY_RUN = ("DRY RUN: no Gmail drafts were created, so there is nothing to read or "
                  "send. Apply on the job page, then tap I applied under the resume. /pending "
                  "has the rest.")
NO_DRAFTS = ("No Gmail drafts were made (details above). Apply on the job page, then tap I "
             "applied under the resume. /pending has the rest.")
