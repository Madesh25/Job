"""Auto-submit (Autopilot H8 step 5, 27 Oct, your OK): the autopilot applies by itself on the
forms it can fill completely; the rest come to you as "Apply by hand".

It runs as the last step of a normal dry run (apply/form_bot.py `finish`), only when the gate
in apply/queue.py `submit_block` is open: prod with DRY_RUN false, Notion Config
`apply.submit` = true, at least `apply.approvals_needed` (10) dry runs approved and none
marked wrong in the last 10, and today's submits under `apply.daily_limit`.

Then the filled form is submitted only when every check passes (`blockers`):
- every required question has an answer from your saved answers or your profile;
- no AI answer in it you have not approved yet (a new AI answer: the dry run comes to you);
- the resume field, when there is one, has the job's approved resume;
- a required consent box: only a privacy or data-protection one, and only with Config
  `apply.tick_privacy` = true (marketing, newsletter and talent-pool boxes are never ticked);
- exactly one visible Submit button (Submit, Apply, Send, Wyślij, Aplikuj, Solliciteer ...);
- Claude's check of the filled answers (apply/form_check.py, 3 Nov): anything wrong, or the
  check could not run, and the form is not submitted.

A captcha or a login already stopped the dry run (the bot never goes past one). After the
press the page is watched for up to CONFIRM_WAIT_MS for a confirmation ("thank you for
applying", "application received" ...): "confirmed" marks the job Applied; "unclear" leaves it
(the "thank you for applying" mail marks it later, Autopilot A).

This is the only module that presses a button (tests/test_repo_rules.py), and it presses one:
the form's Submit.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Sequence
from typing import Any

from jobengine.apply.form_bot import (
    AI_AIMED_NOTE,
    CONSENT,
    RESUME,
    UNMARKED_CONSENT,
    Answer,
    Result,
    Sending,
    _tick,
    norm,
    words_of,
)

log = logging.getLogger("jobengine.apply")

TICK_PRIVACY_KEY = "apply.tick_privacy"  # Notion Config: true lets it tick privacy boxes
PRIVACY = re.compile(r"\b(privacy|gdpr|data protection|personal data|data processing|"
                     r"rodo|przetwarzanie|privacyverklaring|persoonsgegevens)\b")
NEVER_TICK = re.compile(r"\b(marketing|newsletter|talent (pool|community)|future (roles|"
                        r"opportunities|vacancies)|sms|text messages?|offers)\b")
SUBMIT_NAME = re.compile(r"^\s*(submit( (my |your )?application)?|apply( now| for this job)?|"
                         r"send( (my )?application)?|wy[sś]lij( aplikacj[eę]| zg[lł]oszenie)?|"
                         r"aplikuj( teraz)?|solliciteer( nu)?|verstuur|versturen|verzenden)"
                         r"\s*$", re.I)
CONFIRMED = re.compile(
    r"thank(s| you) for (applying|your (application|interest))|application (has been |was )?"
    r"(received|submitted|sent)|we('ve| have) received your application|successfully "
    r"(submitted|applied)|your application is (in|complete)|dzi[eę]kujemy za (aplikacj|"
    r"zg[lł]oszen)|bedankt voor je sollicitatie|sollicitatie is (ontvangen|verstuurd)", re.I)
DONE_URL = re.compile(r"thank|confirm|success|submitted|applied", re.I)
CONFIRM_WAIT_MS = 15_000
STEP_MS = 500
CONFIRMED_STATE, UNCLEAR = "confirmed", "unclear"


def tick_privacy(config: Any) -> bool:
    return (config.get(TICK_PRIVACY_KEY) or "false").strip().lower() == "true"


# APPLY-15 (your decision, 21 Dec 19:55 IST): sending JustJoin IT's form ticks "I'm creating
# a Rocket ID profile and I accept the Terms of Service and Privacy Policy" (sending creates
# a Rocket ID account); never its marketing box. Only ever at the Submit of the auto-submit gate.
ROCKET_ID = re.compile(r"\brocket ?id\b")


def privacy_box(a: Answer, allowed: bool) -> bool:
    """A required privacy consent box the bot may tick (with Config apply.tick_privacy), or
    JustJoin IT's Rocket ID box (APPLY-15)."""
    label = norm(a.field.label)
    if a.source == "consent" and a.field.kind != "checkbox":
        return allowed  # APPLY-23 C: a mandatory consent in a dropdown
    if a.field.kind != "checkbox":
        return False
    if ROCKET_ID.search(label):
        return True
    if a.source == "consent":  # APPLY-16: mandatory by its mark, whatever it says (named)
        return allowed
    if NEVER_TICK.search(label):
        return False
    return allowed and a.field.required and bool(PRIVACY.search(label))


def blockers(answers: Sequence[Answer], allowed_privacy: bool) -> list[str]:
    """Why this filled form may not be submitted ([] when it may)."""
    out = []
    for a in answers:
        f, label = a.field, " ".join(a.field.label.split())[:60] or "a field"
        if a.note == AI_AIMED_NOTE:  # APPLY-10: a trap for AI-filled forms, required or not
            out.append(f"a question aimed at an AI: \"{label}\" (yours to answer)")
            continue
        if a.note == UNMARKED_CONSENT:  # APPLY-23 B: open and unexplained
            out.append(f"a consent box that is not marked as required: \"{label}\"")
            continue
        if a.source == "ai" and a.value is not None:
            out.append(f"a new AI answer for \"{label}\" (approve the dry run first)")
            continue
        if f.kind == "file" and RESUME.search(words_of(f)) and a.source != "resume":
            out.append("the resume is not attached")
            continue
        if a.source == "consent" and not privacy_box(a, allowed_privacy):
            # APPLY-16: the dry run ticks a mandatory consent (your rule); sending with it
            # still needs your Config apply.tick_privacy = true, as before.
            out.append(f"a required consent box: \"{label}\"")
            continue
        answered = a.value is not None and not a.note
        if not f.required or answered:
            continue
        if f.kind == "checkbox" and CONSENT.search(norm(f.label)):
            if not privacy_box(a, allowed_privacy):
                out.append(f"a required consent box: \"{label}\"")
            continue
        out.append(f"required: \"{label}\" ({a.note or 'no answer'})")
    if answers and not any(a.source == "resume" and not a.note for a in answers) and not any(
            o == "the resume is not attached" for o in out):
        # 16 Nov, real forms: Teamtailor asks for the CV in a drop zone without a file field
        # until it is clicked, so the bot saw no resume field. Never apply without it.
        out.append("the resume is not attached")
    return out


def _form_of(frame: Any, answers: Sequence[Answer]) -> Any:
    """The <form> the filled answers are in, else the whole frame. 16 Nov, real Greenhouse
    forms: the page's own "Apply" button (above the form) and the form's "Submit application"
    were two Submit-like buttons, so no Greenhouse form could be submitted."""
    for a in answers:
        if a.value is None or a.note:
            continue
        field_at = frame.locator(f'[data-je-field="{a.field.ref}"]')
        # APPLY-15 (JustJoin IT): the form is a dialog, its "Apply" apart from the page's own
        for box in ("xpath=ancestor::form[1]",
                    "xpath=ancestor::*[@role='dialog' or self::dialog][1]"):
            form = field_at.locator(box)
            try:
                if form.count() == 1:
                    return form
            except Exception:
                continue
        break
    return frame


def _submit_button(frame: Any) -> Any | None:
    """The one visible Submit button of the form (or of the frame without a <form>), else
    None."""
    found = []
    for locator in (frame.get_by_role("button", name=SUBMIT_NAME),
                    frame.locator("input[type=submit]")):
        for i in range(locator.count()):
            item = locator.nth(i)
            try:
                if not item.is_visible():
                    continue
                name = item.get_attribute("value") or item.inner_text()
            except Exception:
                continue
            if SUBMIT_NAME.search(" ".join((name or "").split())):
                found.append(item)
    return found[0] if len(found) == 1 else None


def _confirmed(page: Any, before: str) -> bool:
    if page.url != before and DONE_URL.search(page.url):
        return True
    for frame in page.frames:
        try:
            if CONFIRMED.search(frame.inner_text("body", timeout=1_000)):
                return True
        except Exception:
            continue
    return False


def finisher(allowed_privacy: bool,
             verify: Callable[[list[Answer]], list[str]] | None = None,
             ) -> Callable[[Any, Result, Sending], None]:
    """The finish step of form_bot.dry_run that submits a form ready to go. `verify` is the
    check right before Submit (apply/form_check.Checker): its reasons stop the submit."""

    def finish(page: Any, result: Result, sending: Sending) -> None:
        why = blockers(result.answers, allowed_privacy)
        if why:
            result.submitted = "not submitted: " + "; ".join(why[:3])
            return
        if verify is not None:
            try:
                why = verify(result.answers)
            except Exception as exc:  # Claude not reachable: never sent unchecked
                log.warning("form check failed for %s: %s", result.url, exc)
                why = [f"the check before Submit could not run ({str(exc)[:120]})"]
            if why:
                result.submitted = "not submitted: " + "; ".join(why[:3])
                return
        frame = page.frames[result.answers[0].field.frame] if result.answers else page.main_frame
        for a in result.answers:
            if a.value is None and privacy_box(a, allowed_privacy):
                _tick(frame.locator(f'[data-je-field="{a.field.ref}"]'))  # APPLY-29
                a.value, a.source, a.note = "ticked (privacy consent)", "profile", ""
        button = _submit_button(_form_of(frame, result.answers))
        if button is None:
            result.submitted = "not submitted: no single clear Submit button on the form"
            return
        before = page.url
        sending.on = True
        button.click(timeout=5_000)  # the one press: the form's Submit
        for _ in range(CONFIRM_WAIT_MS // STEP_MS):
            page.wait_for_timeout(STEP_MS)
            if _confirmed(page, before):
                result.submitted = CONFIRMED_STATE
                return
        result.submitted = UNCLEAR

    return finish


def report(result: Result, job: str) -> str:
    """The Telegram line of a submit attempt ("" when none was made)."""
    if result.submitted == CONFIRMED_STATE:
        return (f"✅ Applied by the bot: {job}. The company confirmed it (screenshot). Marked "
                "Applied; contacts and mails follow as usual.")
    if result.submitted == UNCLEAR:
        return (f"⚠️ The bot pressed Submit for {job}, but no confirmation showed (screenshot). "
                "Not marked Applied: the \"thank you for applying\" mail marks it, or check the "
                "form yourself.")
    if result.submitted.startswith("not submitted"):
        why = result.submitted.removeprefix("not submitted: ")
        return f"📝 Apply by hand: {job}\n{result.url}\nWhy not by the bot: {why}."
    return ""
