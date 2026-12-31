"""Your review of a dry run (Autopilot H8 step 3, 25 Oct).

Under each /dryrun report: "✅ Answers OK" and "❌ Something is wrong".

- Answers OK: the run counts as approved. Each AI answer becomes one of your saved answers
  (so the next form gets the same answer without AI) and a row of the Notion "Answer bank"
  (Source "AI approved"). Its screenshot is deleted APPROVED_KEEP_DAYS (3) days later.
- Something is wrong: the bot lists the answers with numbers; you reply "3 = the right
  answer" (or a sentence about what went wrong). A numbered answer goes to your saved
  answers and the Answer bank (Source "Dry run correction"), and every reply becomes a row
  of the Notion "Auto-apply issues" table (Status "To fix") for the weekend fix session.

The runs are kept in Bot State `dryrun.runs` (the last MAX_RUNS). Screenshots stay on the
machine (out/dryrun), never in Notion.
"""

from __future__ import annotations

import logging
import re
import secrets
import threading
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from jobengine.apply.form_bot import Answer, filled

log = logging.getLogger("jobengine.apply")

KEY = "dryrun.runs"  # bot_state: {"items": [run, ...]}
MAX_RUNS = 30
APPROVED_KEEP_DAYS = 3
REF = "Ref DRY-"
_lock = threading.Lock()  # 3 forms at a time record their runs together
FORMS = (("greenhouse", "Greenhouse"), ("lever.co", "Lever"), ("ashbyhq", "Ashby"),
         ("workable", "Workable"), ("recruitee", "Recruitee"), ("personio", "Personio"),
         ("teamtailor", "Teamtailor"), ("myworkdayjobs", "Workday"),
         # AUTO-MON-03 E (16 Dec): site types of the /dryrun tests, counted apart too
         ("myworkdaysite", "Workday"), ("jobvite", "Jobvite"),
         ("smartrecruiters", "SmartRecruiters"), ("join.com", "JOIN"),
         ("justjoin.it", "JustJoin IT"))  # AUTO-MON-07 retest: a name, not the host
NUMBERED = re.compile(r"^\s*(\d{1,2})\s*[=:.)-]\s*(.+)$", re.S)


# AUTO-MON-06 (16 Dec, /runnow apply): Apple, Amazon and EY ended as "no form fields" and
# "send the form's own link", with nobody to send one. Their form shows only after you sign in
# with your own account (EY's Apply goes to its SuccessFactors candidate login); the bot never
# signs in. Host and, for Oracle, the path of its candidate site.
ACCOUNT_SITES = (("jobs.apple.com", "", "Apple"), ("amazon.jobs", "", "Amazon"),
                 ("careers.ey.com", "", "EY (SuccessFactors)"),
                 ("successfactors.com", "", "SuccessFactors"),
                 ("successfactors.eu", "", "SuccessFactors"), ("taleo.net", "", "Taleo"),
                 ("icims.com", "", "iCIMS"),
                 ("oraclecloud.com", "/candidateexperience", "Oracle Cloud HCM"))


# APPLY-28 B (30 Dec): form systems on the company's own address, by their signs in the link.
# careers.capgemini.com is SuccessFactors (its job feed adds utm_source=J2WRSS, its posting ids
# start with sf-), careers.justeattakeaway.com/global/en/job/R_... is Phenom.
SF_LINK = re.compile(r"[?&]utm_(?:source=J2WRSS|campaign=J2W_RSS)\b", re.I)
SF_POSTING = re.compile(r"\bats:sf-", re.I)
PHENOM_PATH = re.compile(r"^/(?:global|[a-z]{2})/[a-z]{2}/job/[A-Z]{1,6}[_-]?\d[\w-]*/[^/]+")


def account_site(url: str, posting_ids: str = "") -> str:
    """The name of a job site whose form needs your own account, or ""."""
    parts = urlsplit(url)
    if SF_LINK.search(url) or SF_POSTING.search(posting_ids or ""):
        return "SuccessFactors"
    if PHENOM_PATH.match(parts.path):
        return "Phenom"
    host, path = (parts.hostname or "").lower(), parts.path.lower()
    return next((name for part, where, name in ACCOUNT_SITES
                 if (host == part or host.endswith("." + part)) and where in path), "")


# AUTO-MON-07 (21 Dec, /autoapply status): MongoDB's form is Greenhouse embedded on
# mongodb.com/careers (gh_jid in its address), but it was counted as "mongodb.com".
GH_JID = re.compile(r"[?&]gh_jid=\d+")


# APPLY-31: the address of an application form on the company's own domain names its system: only
# Recruitee has /o/<job>/c/new, only Teamtailor /jobs/<number>-<job>/applications/new.
OWN_FORMS = ((re.compile(r"^/(?:[a-z]{2}/)?o/[^/]+/c/new/?$"), "Recruitee"),
             (re.compile(r"^/(?:[a-z]{2}/)?jobs/\d{5,}-[^/]+/applications/new/?$"), "Teamtailor"))


def form_type(url: str) -> str:
    path = urlsplit(url).path
    for pattern, name in OWN_FORMS:
        if pattern.match(path):
            return name
    host = (urlsplit(url).hostname or "").lower()
    return next((name for part, name in FORMS if part in host), "Other")


def site_key(url: str) -> str:
    """The site type a form counts for (auto-submit per site type, 3 Nov): the job platform
    (Workday, Greenhouse ...), or the company's own host for any other form, since each
    custom form is different."""
    # AUTO-MON-07 (21 Dec): one name per site ("jobs.apple.com" and "Apple" were two).
    named = account_site(url)
    if named:
        return named
    if GH_JID.search(url):
        return "Greenhouse"
    kind = form_type(url)
    if kind != "Other":
        return kind
    host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
    return host or "Other"


# AUTO-MON-07 retest (21 Dec 21:04 IST): a count saved under a company's host before the fix,
# for a form that is an ATS embedded on that company's site (MongoDB's is Greenhouse).
EMBEDDED_FORMS = {"mongodb.com": "Greenhouse"}


def _one_name(key: str) -> str:
    """A key counted before AUTO-MON-07 under its host ("jobs.apple.com"): its site's name."""
    if "." in key and " " not in key:
        return EMBEDDED_FORMS.get(key.lower().removeprefix("www.")) or site_key(f"https://{key}/")
    return key


BY_SITE_KEY = "dryrun.approved_by_site"  # bot_state: {"counts": {"Workday": 4, ...}}


def counted_url(url: str, opened: str) -> str:
    """The address a dry run counts under: the form it opened when only that one names the form
    system (careers.isispace.nl/o/<job> opened /c/new: Recruitee), else the job's link."""
    known = {name for _part, name in FORMS}
    return opened if opened and site_key(url) not in known and site_key(opened) in known else url


def approved_for(state: Any, key: str) -> int:
    """Approved dry runs of one site type: the lasting count, or the kept runs when higher
    (runs approved before 3 Nov are only in the kept runs)."""
    counts = ((state.get(BY_SITE_KEY) if state is not None else None) or {}).get("counts") or {}
    kept = sum(1 for r in _runs(state)
               if r.get("status") == "approved" and site_key(r.get("url") or "") == key)
    return max(int(counts.get(key) or 0), kept)


def approved_by_site(state: Any) -> dict[str, int]:
    counts = ((state.get(BY_SITE_KEY) if state is not None else None) or {}).get("counts") or {}
    keys = set(counts) | {site_key(r.get("url") or "") for r in _runs(state)
                          if r.get("status") == "approved"}
    return {k: approved_for(state, k) for k in sorted(keys)}


def _count_site(state: Any, url: str) -> None:
    key = site_key(url)
    counts = dict(((state.get(BY_SITE_KEY) or {}).get("counts")) or {})
    counts[key] = approved_for(state, key) + 1
    state.set(BY_SITE_KEY, {"counts": counts})


# AUTO-MON-03 E (16 Dec): how the dry runs of each site type went, to see which types are
# ready for auto-submit (apply.approvals_per_site). Kept apart from the 50 kept runs, so the
# counts last. Bot State {"counts": {"Greenhouse": {"complete": 3, "partly": 1, ...}}}.
TALLY_KEY = "dryrun.site_tally"
OUTCOMES = ("complete", "partly", "blocked")


def outcome(stopped: str, answers: Sequence[Answer]) -> str:
    """"blocked" (nothing filled: a captcha, a login, a refusal, no form), "partly" (a
    required question left empty) or "complete" (every required question answered)."""
    if stopped:
        return "blocked"
    open_ = [a for a in answers if a.field.required and (a.value is None or a.note)]
    return "partly" if open_ else "complete"


def _count_way(site: str, kind: str) -> None:
    """APPLY-25: how the forms the bot can fill went, per day, for the weekly report."""
    from jobengine.apply.form_finder import FILLABLE
    from jobengine.track import day_ledger

    if site in FILLABLE.values():
        day_ledger.count(f"autopilot.{kind}")


def tally(state: Any, url: str, stopped: str, answers: Sequence[Answer],
          site: str = "") -> str:
    """Count one dry run for its site type (or the `site` name given, AUTO-MON-06: "Apple");
    returns its outcome."""
    kind = outcome(stopped, answers)
    if state is None:
        return kind
    key = site or site_key(url)
    _count_way(key, kind)
    with _lock:
        counts = dict(((state.get(TALLY_KEY) or {}).get("counts")) or {})
        one = dict(counts.get(key) or {})
        one[kind] = int(one.get(kind) or 0) + 1
        counts[key] = one
        state.set(TALLY_KEY, {"counts": counts})
    return kind


def tally_line(state: Any) -> str:
    """"Dry runs per site type (complete/partly/blocked): Greenhouse 3/1/0, Workday 0/0/2."""
    raw = ((state.get(TALLY_KEY) if state is not None else None) or {}).get("counts") or {}
    counts: dict[str, dict[str, int]] = {}
    for key, one in raw.items():  # AUTO-MON-07: old host keys fold into their site's name
        merged = counts.setdefault(_one_name(key), {})
        for kind, n in (one or {}).items():
            merged[kind] = int(merged.get(kind) or 0) + int(n or 0)
    if not counts:
        return "Dry runs per site type: none counted yet."
    parts = [f"{site} " + "/".join(str(int((c or {}).get(k) or 0)) for k in OUTCOMES)
             for site, c in sorted(counts.items(),
                                   key=lambda kv: -sum(int(v or 0) for v in kv[1].values()))]
    return "Dry runs per site type (complete/partly/blocked): " + ", ".join(parts) + "."


def _runs(state: Any) -> list[dict[str, Any]]:
    return list(((state.get(KEY) or {}).get("items")) or []) if state is not None else []


def _save(state: Any, runs: list[dict[str, Any]]) -> None:
    if state is not None:
        state.set(KEY, {"items": runs[-MAX_RUNS:]})


def record(state: Any, *, job: str, job_id: str, url: str, shot: Path | None,
           answers: Sequence[Answer], now: datetime) -> str:
    """Keep a finished dry run for the buttons; returns its id."""
    run_id = secrets.token_hex(4)
    items = [{"q": a.field.label, "a": a.value, "source": a.source} for a in filled(answers)]
    # FEAT-05: the required questions it had no answer for (the form waits for you).
    open_ = [a.field.label for a in answers
             if a.field.required and (a.value is None or a.note)][:MAX_OPEN]
    with _lock:
        _save(state, [*_runs(state), {
            "id": run_id, "at": now.isoformat(timespec="seconds"), "job": job,
            "job_id": job_id, "url": url, "form": form_type(url),
            "shot": str(shot) if shot else "", "answers": items, "open": open_,
            "status": "new"}])
    return run_id


MAX_OPEN = 5


def waiting_for_you(state: Any, since: datetime) -> list[dict[str, Any]]:
    """Dry runs not reviewed yet that stopped on a required question without an answer
    (FEAT-05), newest first."""
    out = []
    for run in reversed(_runs(state)):
        if run.get("status") != "new" or not run.get("open"):
            continue
        try:
            at = datetime.fromisoformat(str(run.get("at")))
        except ValueError:
            continue
        if at.replace(tzinfo=None) >= since.replace(tzinfo=None):
            out.append(run)
    return out


def get(state: Any, run_id: str) -> dict[str, Any] | None:
    return next((r for r in _runs(state) if r.get("id") == run_id), None)


def _update(state: Any, run_id: str, **changes: Any) -> None:
    _save(state, [{**r, **changes} if r.get("id") == run_id else r for r in _runs(state)])


def buttons(run_id: str) -> list[tuple[str, str]]:
    return [("✅ Answers OK", f"fo:{run_id}"), ("❌ Something is wrong", f"fw:{run_id}")]


def approve(state: Any, run_id: str, now: datetime, bank: Any = None) -> str:
    """Answers OK: AI answers become saved answers and Answer bank rows."""
    from jobengine.apply import answers as answers_mod

    run = get(state, run_id)
    if run is None:
        return "That dry run is no longer kept. Send /dryrun again."
    if run.get("status") == "approved":
        return "Already approved."
    learned = 0
    for item in run.get("answers") or []:
        if item.get("source") != "ai":
            continue
        answers_mod.save(state, item["q"], item["a"])
        learned += 1
        _bank(bank, item["q"], item["a"], "AI approved", now.date())
    _count_site(state, run.get("url") or "")  # before the run counts as approved itself
    _update(state, run_id, status="approved", decided=now.isoformat(timespec="seconds"))
    done = approved_count(state)
    more = f" {learned} AI answer(s) saved as yours for the next forms." if learned else ""
    return (f"✅ Approved: {run.get('job') or run.get('url')}.{more} Approved dry runs so far: "
            f"{done}. The screenshot is deleted in {APPROVED_KEEP_DAYS} days.")


def wrong_question(state: Any, run_id: str) -> str:
    run = get(state, run_id)
    if run is None:
        return "That dry run is no longer kept. Send /dryrun again."
    lines = [f"What is wrong in {run.get('job') or run.get('url')}? Reply to this message:",
             "<number> = <the right answer>, for example 2 = 3 years in production, or one "
             "sentence about what went wrong (a field it missed, a form it could not read).",
             ""]
    lines += [f"{n}. {i['q']}: {i['a']}" for n, i in enumerate(run.get("answers") or [], 1)]
    lines.append(f"{REF}{run_id}")
    return "\n".join(lines)


def correct(state: Any, replied_to: str, text: str, today: date, bank: Any = None,
            issues: Any = None, env: str = "dev") -> str | None:
    """A reply to the "what is wrong" question: an issue row, and the right answer saved."""
    from jobengine.apply import answers as answers_mod
    from jobengine.apply import form_issues

    match = re.search(rf"{re.escape(REF)}([0-9a-f]{{8}})", replied_to)
    if not match or not text.strip():
        return None
    run_id = match.group(1)
    run = get(state, run_id)
    if run is None:
        return "That dry run is no longer kept. Send /dryrun again."
    items = run.get("answers") or []
    numbered = NUMBERED.match(text)
    question = bot_answer = ""
    right = " ".join(text.split())
    kind = "Other"
    if numbered and 1 <= int(numbered.group(1)) <= len(items):
        item = items[int(numbered.group(1)) - 1]
        question, bot_answer = item["q"], item["a"]
        right = " ".join(numbered.group(2).split())
        kind = "Wrong answer"
        answers_mod.save(state, question, right)
        _bank(bank, question, right, "Dry run correction", today)
    elif re.search(r"\b(miss|missed|empty|skipped|not filled)\b", text, re.I):
        kind = "Missed field"
    elif re.search(r"\b(could not read|not read|broken|blank page|no form)\b", text, re.I):
        kind = "Form not read"
    if issues is not None:
        try:
            form_issues.reported(issues, state, env, today, run, kind, question, bot_answer,
                                 right)
        except Exception as exc:  # the answer is still saved in Bot State
            log.warning("could not write the auto-apply issue: %s", exc)
    _update(state, run_id, status="wrong")
    saved = f" Saved as your answer to \"{question}\": the next form uses it." if question else ""
    where = " It is in Auto-apply issues for the weekend fix." if issues is not None else ""
    return f"Noted ({kind}).{saved}{where}"


def _bank(bank: Any, question: str, answer: str, source: str, today: date) -> None:
    if bank is None:
        return
    try:
        bank.create({"Question": question[:200], "Answer": answer, "Source": source,
                     "Approved": True, "Country": "Any", "Last used": today, "Times used": 1})
    except Exception as exc:  # the answer is still saved in Bot State
        log.warning("could not write the answer bank: %s", exc)


def approved_count(state: Any) -> int:
    return sum(1 for r in _runs(state) if r.get("status") == "approved")


def bank_answers(bank: Any) -> list[dict[str, str]]:
    """Approved Answer bank rows as saved answers ({"q", "a"}); [] when not readable."""
    if bank is None:
        return []
    try:
        rows = bank.rows()
    except Exception as exc:  # the saved answers in Bot State still work
        log.info("answer bank not read: %s", exc)
        return []
    return [{"q": str(r.get("Question")), "a": str(r.get("Answer")),
             **({"country": str(r["Country"])} if r.get("Country") not in (None, "", "Any")
                else {})}
            for r in rows if r.get("Approved") and r.get("Question") and r.get("Answer")]


def prune_approved(state: Any, now: datetime) -> int:
    """Delete the screenshots of runs approved more than APPROVED_KEEP_DAYS ago."""
    gone = 0
    for run in _runs(state):
        if run.get("status") != "approved" or not run.get("shot") or not run.get("decided"):
            continue
        try:
            decided = datetime.fromisoformat(run["decided"])
            if now - decided < timedelta(days=APPROVED_KEEP_DAYS):
                continue
            path = Path(run["shot"])
            if path.exists():
                path.unlink()
                gone += 1
        except (ValueError, TypeError, OSError) as exc:
            log.info("screenshot not deleted: %s", exc)
    return gone
