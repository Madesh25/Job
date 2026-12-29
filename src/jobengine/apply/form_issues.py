"""Every problem on an application form goes to "Auto-apply issues" by itself (APPLY-22, 29 Dec,
your request). Until now a row was written only when you tapped "Something is wrong".

After each dry run and each queued job the result is read: a captcha or a login, a form that was
not found or not read, a required question left empty, an option that did not match, a resume that
was not attached, a last page or a Submit that was not reached, an answer the final check found
wrong. One row for each problem (track/problem_rows.py): the same issue type, on the same form
type (for "Other": the same website), at the same question or step. The jobs are listed on the
row's page and counted in `Jobs affected`. A later run that fills the form without the problem
marks the job as solved there; when all are, Status is Fixed.

What is not a problem of the form is left out: a closed job, a LinkedIn link, a job without an
approved resume, a box the bot leaves to you on purpose (an optional consent, the Rocket ID box, a
question aimed at an AI, an optional cover letter upload).

No personal data. An answer is written only for a question that is not about you, and only when it
does not look like a phone number, an address, an amount or a link; else "filled" or "empty".
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Any
from urllib.parse import urlsplit

from jobengine.apply import form_bot, form_submit
from jobengine.apply.form_bot import Answer, norm
from jobengine.track import problem_rows

log = logging.getLogger("jobengine.apply")

KEY = "autoapply_issues"  # bot_state, see problem_rows.Rows
STATUS, TO_FIX, FIXED = "Status", "To fix", "Fixed"
CAPTCHA, UPLOAD, NOT_SENT = "Captcha or login", "Upload", "Not submitted"
MISSED, NOT_READ, WRONG = "Missed field", "Form not read", "Wrong answer"
YOURS = "you|"  # the key of a problem you reported: only you know when it is solved
MAX_LINES = 5  # rows named in the Telegram report
_lock = threading.Lock()  # 3 forms at a time write their problems together

# Questions about you: their answers are never written.
SENSITIVE = re.compile(
    r"salar|compensation|remuneration|\bpay\b|\brate\b|wage|wynagrodz|zarobk|finansow|"
    r"phone|mobile|telefon|telefoon|\btel\b|address|adres|street|ulica|straat|postal|post ?code|"
    r"\bzip\b|\bcity\b|\btown\b|location|\blive\b|residen|birth|urodz|geboort|\bage\b|\bname\b|"
    r"imi[eę]|nazwisk|\bnaam\b|e ?mail|linkedin|github|passport|paszport|paspoort|document|"
    r"dokument|identity|\bid\b|pesel|\bbsn\b|\bpps|gender|pronoun|\bsex\b|\brace\b|ethnic|"
    r"disab|handicap|veteran|national|citizen|obywatel|religio|marital|reference|visa|permit|"
    r"sponsor|\bbank\b|iban|\btax\b", re.I)
AMOUNT = re.compile(r"\d ?k\b|€|\$|£|zł|\b(eur|euro|pln|usd|gbp)\b", re.I)
QUOTED = re.compile(r'"([^"]*)"')
FOUND_WRONG = re.compile(r'"([^"]+)": ([^;]+)')  # form_check's reasons

ON_PURPOSE = (form_bot.OPTIONAL_CONSENT, form_bot.ROCKET_ID_NOTE, form_bot.AI_AIMED_NOTE)
NOT_THE_FORM = ("the job looks closed", "refusing to fetch", form_bot.NO_PLAYWRIGHT)


@dataclass(frozen=True)
class Issue:
    kind: str  # the Issue type
    where: str  # the question, or the step
    saw: str  # "What the bot saw", without personal data
    question: bool = False  # `where` is a question of the form
    answer: str = ""  # "Bot answer"


def shown(label: str, value: str | None) -> str:
    """A bot answer as it may be written: the answer, or only "filled" or "empty"."""
    if not value:
        return "empty"
    text = " ".join(value.split())
    digits = re.sub(r"(?<=\d)[ .,()/-]+(?=\d)", "", text)
    private = (SENSITIVE.search(norm(label)) or SENSITIVE.search(label) or AMOUNT.search(text)
               or re.search(r"\d{4,}|@|https?:|www\.", digits) or len(text) > 100)
    return "filled" if private else text


def _clean(label: str, text: str) -> str:
    """An error text without your answers in it."""
    def quoted(m: re.Match[str]) -> str:
        return m.group(0) if shown(label, m.group(1)) == m.group(1) else "your answer"

    out = QUOTED.sub(quoted, " ".join(text.split()))
    if SENSITIVE.search(norm(label)) or SENSITIVE.search(label):
        out = re.sub(r"\+?\d[\d .,()/-]*", "(number) ", out)
    out = re.sub(r"\S+@\S+", "(address)", out)
    return re.sub(r"\+?\d[\d .,()/-]{5,}\d", "(number)", out).strip()[:400]


def _name(label: str) -> str:
    return form_bot.question(label)[:150]


# ------------------------------------------------------------------ what went wrong


def _stopped(why: str) -> Issue | None:
    """The problem behind a dry run that stopped, None when the form is not the problem."""
    text = " ".join(why.split())
    if text.startswith(NOT_THE_FORM):
        return None
    asks = re.search(r"asks for a ((?:captcha|login)(?: and a (?:captcha|login))*)", text)
    if asks:
        page = re.match(r"page \d+", text)
        step = f"{page.group(0)}: {asks.group(1)}" if page else asks.group(1)
        return Issue(CAPTCHA, step, f"Step: opening the form. {text}")
    if "needs your own account" in text or "your own Workday account" in text:
        return Issue(CAPTCHA, "login", f"Step: opening the form. {text}")
    if text in (form_bot.NOT_LOADED, form_bot.NO_RESIDENCE):
        return Issue(NOT_SENT, "first step: country of residence", f"Step: first step. {text}")
    if text == form_bot.NOT_MOVED:
        return Issue(NOT_SENT, "the next page did not open", f"Step: the Next button. {text}")
    step = ("the site refused the bot"
            if re.search(r"refused? the bot|refuses the bot|refuses Cloud|did not show its", text)
            else "no form on the page"
            if "no form fields found" in text or "no application form" in text
            else "the link does not open" if "host not found" in text
            else "the page could not be read")
    return Issue(NOT_READ, step, f"Step: opening the form. {_clean('', text)}")


def field_problem(a: Answer) -> Issue | None:
    """The problem of one question, None when it is answered or left to you on purpose."""
    f, note = a.field, a.note
    if note.startswith(ON_PURPOSE) or note.startswith("your resume:"):
        return None  # no approved resume, or its file is gone: not the form
    label = _name(f.label)
    if f.kind == "file":
        if a.source == "resume" and note:
            return Issue(UPLOAD, "resume", f"Step: attaching the resume. Field: {label}. {note}")
        if f.required and a.value is None:
            what = "cover letter" if note == form_bot.COVER_NOTE else label
            return Issue(UPLOAD, what, f"Step: uploads. Field: {label} (required). {note}")
        return None
    # The bot had an answer and the form did not take it, or a required question is empty.
    refused = note.startswith(("no option", form_bot.FILL_FAILED, form_bot.CLEARED_NOTE,
                               form_bot.NOT_FOUND_AGAIN, "the form did not keep"))
    if not (refused or (f.required and (a.value is None or note))):
        return None
    if not label or note == form_bot.UNREAD_NOTE:
        return Issue(NOT_READ, "a question without a readable name",
                     f"Step: reading the questions. A {f.kind} field has no readable name.")
    options = f" Options: {', '.join(f.options[:12])}." if f.options and refused else ""
    return Issue(MISSED, label, f"Step: filling. Field type: {f.kind}"
                 f"{', required' if f.required else ''}. {_clean(label, note or 'left empty')}."
                 f"{options[:500]}", True, "filled" if refused and a.value else "empty")


def _submit(submitted: str, answers: Sequence[Answer]) -> list[Issue]:
    """The problems of a submit attempt (never in a dry run)."""
    if submitted == form_submit.UNCLEAR:
        return [Issue(NOT_SENT, "no confirmation after Submit", "Step: Submit. The bot pressed "
                      "Submit and no confirmation showed.")]
    why = submitted.removeprefix("not submitted: ")
    if why == submitted:
        return []
    if "no single clear Submit button" in why:
        return [Issue(NOT_SENT, "no single clear Submit button", f"Step: Submit. {why}.")]
    if "could not run" in why:
        return [Issue(NOT_SENT, "the final check could not run", "Step: the check before "
                      "Submit. It could not run, so the form was not sent.")]
    given = {" ".join(a.field.label.split())[:60]: a for a in answers}
    out = []
    for label, reason in FOUND_WRONG.findall(why):
        a = given.get(label)
        full = _name(a.field.label) if a is not None else label
        value = " ".join((a.value or "").split()) if a is not None else ""
        answer = shown(full, value)
        # The reason can repeat the answer: it is written only when the answer may be.
        why = _clean(full, reason) if value and answer == value else "the answer is not right"
        out.append(Issue(WRONG, full, f"Step: the check before Submit. {why}", True, answer))
    return out


def problems(result: Any, had_resume: bool = False) -> list[Issue]:
    """What went wrong in one dry run or queued job, each problem once."""
    found: list[Issue | None] = []
    if result.stopped:
        found.append(_stopped(result.stopped))
    for gap in result.gaps:  # APPLY-26: also when the AI look filled it
        issue = field_problem(gap.before)
        if issue is not None:
            found.append(replace(issue, saw=f"{issue.saw} {gap.line()}",
                                 answer="filled" if gap.solved else issue.answer))
    found += [field_problem(a) for a in result.answers]
    if (had_resume and result.answers and not result.stopped
            and not any(a.source == "resume" for a in result.answers)):
        found.append(Issue(UPLOAD, "resume", "Step: attaching the resume. The bot saw no upload "
                           "box for it on the form."))
    if result.not_reached:
        found.append(Issue(NOT_SENT, "the next page did not open",
                           f"Step: the Next button. {result.not_reached}"))
    found += _submit(result.submitted, result.answers)
    once: dict[tuple[str, str], Issue] = {}
    for issue in found:
        if issue is not None:
            once.setdefault((issue.kind, norm(issue.where)), issue)
    return list(once.values())


# ---------------------------------------------------------------------- the rows


def _form(url: str) -> tuple[str, str]:
    """(the Form type, the site): "Greenhouse", "Greenhouse", or "Other", "acme.com"."""
    from jobengine.apply import form_review

    site = form_review.site_key(url)
    known = {name for _part, name in form_review.FORMS}
    return (site if site in known else "Other"), site


def problem_of(issue: Issue, url: str, job: problem_rows.JobRef, today: date,
               key: str = "") -> problem_rows.Problem:
    kind, site = _form(url)
    where = issue.where[:200]
    title = f"{site}: {issue.kind.lower()}, {where}"[:180]

    def same(values: Mapping[str, Any]) -> bool:
        if values.get("Issue type") != issue.kind or (values.get("Form type") or "Other") != kind:
            return False
        if kind == "Other" and _form(str(values.get("Form URL") or ""))[1] != site:
            return False
        if issue.question:
            return norm(str(values.get("Question") or "")) == norm(where)
        return norm(str(values.get("Issue") or "")) == norm(title)

    new: dict[str, Any] = {
        "Issue": title, "Job": job.label, "Form URL": url or None, "Form type": kind,
        "Question": where if issue.question else "", "Bot answer": issue.answer,
        "Issue type": issue.kind, "Date": today, "What the bot saw": issue.saw}
    if not job.page_id.startswith("http"):
        new["Job row"] = problem_rows.page_link(job.page_id)
    return problem_rows.Problem(key or f"{issue.kind}|{site}|{norm(where)}", same, new)


def job_ref(page_id: str, job: str, url: str) -> problem_rows.JobRef:
    """The job's row, or the form's link when it has none (/dryrun <link>)."""
    label = " ".join(job.split())
    if page_id:
        return problem_rows.JobRef(page_id, label or "a job")
    return problem_rows.JobRef(url, label if label and "://" not in label
                               else f"a form on {urlsplit(url).hostname or 'a site'}")


def _rows(table: Any, state: Any, env: str, today: date) -> problem_rows.Rows:
    return problem_rows.Rows(table, state, KEY, env, today, STATUS, TO_FIX, FIXED,
                             title="Issue")


def note(table: Any, state: Any, env: str, today: date, *, page_id: str, job: str, url: str,
         result: Any, had_resume: bool = False) -> str:
    """Write the problems of one run; the lines for the Telegram report ("": none)."""
    if table is None or not hasattr(table, "page_rows"):
        return ""
    try:
        with _lock:
            return _note(table, state, env, today, job_ref(page_id, job, url),
                         result.opened or url, result, had_resume)
    except Exception as exc:  # the table never stops a dry run or the queue
        log.warning("the form's problems were not written to Auto-apply issues: %s", exc)
        return ("🗂 The form's problems could not be written to Auto-apply issues this time "
                "(the Error Log says why).")


def _note(table: Any, state: Any, env: str, today: date, ref: problem_rows.JobRef, url: str,
          result: Any, had_resume: bool) -> str:
    if result.stopped.startswith(NOT_THE_FORM):
        return ""
    found = [problem_of(i, url, ref, today) for i in problems(result, had_resume)]
    known = ((state.get(KEY) if state is not None else None) or {}).get("jobs") or {}
    if not found and not known.get(problem_rows.bare(ref.page_id)):
        return ""  # nothing to write and nothing to mark as solved
    rows = _rows(table, state, env, today)
    sent = result.submitted == form_submit.CONFIRMED_STATE
    now = {p.key for p in found}
    for key in rows.saved_keys(ref.page_id) - now:
        kind = key.split("|", 1)[0]
        # A run that stopped says nothing about what comes after the stop, and a dry run
        # nothing about the final check and the Submit.
        if not key.startswith(YOURS) and (sent or (
                not result.stopped and kind != WRONG and "submit" not in key.split("|", 1)[1]
                and "final check" not in key)):
            rows.solve(ref.page_id, key, "")
    for problem in found:
        rows.add(problem, ref)
    out = rows.save()
    lines = [f"🗂 In Auto-apply issues: {name}" for name in out.names[:MAX_LINES]]
    if len(out.names) > MAX_LINES:
        lines.append(f"🗂 and {len(out.names) - MAX_LINES} more rows there.")
    if out.failed:
        lines.append(f"🗂 {out.failed} row(s) not written (the Error Log says why).")
    return "\n".join(lines)


def reported(table: Any, state: Any, env: str, today: date, run: Mapping[str, Any], kind: str,
             question: str, bot_answer: str, right: str) -> None:
    """Your "Something is wrong" reply: the same table and the same rule, one row for each
    problem. The row stays open until you set it to Fixed."""
    url = str(run.get("url") or "")
    ref = job_ref(str(run.get("job_id") or ""), str(run.get("job") or ""), url)
    issue = Issue(kind, question or right[:150], "You reported it after a dry run.",
                  bool(question), shown(question, bot_answer) if question else "")
    key = f"{YOURS}{kind}|{_form(url)[1]}|{norm(issue.where)}"
    problem = problem_of(issue, url, ref, today, key)
    problem.new["Correct answer"] = (right if not question or shown(question, right) == right
                                     else "saved as your answer")
    with _lock:
        rows = _rows(table, state, env, today)
        rows.add(problem, ref)
        if rows.save().failed:
            raise RuntimeError("Notion did not take the row")
