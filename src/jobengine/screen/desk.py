"""What the Telegram bot does with screened jobs (spec section 9): /pending cards and their
buttons, /jd capture and /done, /screen, and screening after /fetch.

The bot only turns updates into calls here and sends the returned replies. Nothing in this
module talks to Telegram.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from jobengine import alerts, heartbeat, http, textblocks
from jobengine.apply import answers, autofill, cover, form_finder, form_rules, interview, quick
from jobengine.apply import facts as apply_facts
from jobengine.apply.form_review import ACCOUNT_SITES, account_site  # noqa: F401
from jobengine.bot_state import BotState, FakeBotState
from jobengine.contacts import connections
from jobengine.contacts import finder as contact_finder
from jobengine.contacts.finder import ContactDeps
from jobengine.contacts.linkedin_notes import short_company
from jobengine.llm import LLMError
from jobengine.mail import drafter as mail_drafter
from jobengine.mail import sender as mail_sender
from jobengine.mail import timing as mail_timing
from jobengine.mail.drafter import MailDeps
from jobengine.notion_repo import FakeJobsRepo, JobsRepo, select_filter
from jobengine.reference import GENERAL_WORDS, SIMILAR, Reference, tool_name, tool_names
from jobengine.resume import builder as resume_builder
from jobengine.resume.builder import BuildOutcome, ResumeDeps
from jobengine.safety import contact_lookups, paid_api_allowed
from jobengine.screen import (
    add_link,
    autopilot,
    backlog,
    batch,
    jd_capture,
    jd_link,
    job_system,
    keywords_report,
    learning,
    saved_page,
    waiting,
)
from jobengine.screen.jd_capture import Capture, Captures
from jobengine.screen.models import (
    JobRow,
    ScreenSummary,
    clean_gaps,
    plain_role,
    requirement_skills,
    short_requirement,
    split_gaps,
)
from jobengine.screen.runner import (
    FULL_MIN_CHARS,
    REVIEW_VERDICTS,
    SECTION_PREFIX,
    WAITING_SCOPE,
    ScreenDeps,
    ScreenError,
    description,
    find_row,
    job_row,
    only_introduction,
    pending_rows,
    says_more,
    scope_text,
    screen_one,
    screen_pending,
    unscreened_rows,
    waiting_for_jd,
    work_counts,
)
from jobengine.screen.tiering import FEW_REQUIREMENTS_NOTE, days_old, fresh, rank_key
from jobengine.screen.visa import agency_by_name
from jobengine.settings import ROOT_DIR, Settings
from jobengine.strategy import runner as strategy_runner
from jobengine.strategy import tips as tips_mod
from jobengine.strategy.runner import StrategyDeps
from jobengine.sweep.dedupe import format_posting_ids, parse_posting_ids
from jobengine.sweep.fulltext import blocked_hosts
from jobengine.sweep.job_links import EARLIER as EARLIER_LINK
from jobengine.sweep.normalize import (
    Rules,
    canon,
    dedupe_key,
    place,
    remote_only,
    without_region,
)
from jobengine.sweep.rank import Ranker
from jobengine.track import commands as track_commands
from jobengine.track import day_ledger
from jobengine.track import runner as track_runner
from jobengine.track.digest import run_weekly_digest
from jobengine.track.runner import DailyReport, TrackDeps

log = logging.getLogger("jobengine.screen.desk")

APPROVED_TEXT = "Approved: {job}."
REFERRAL_FIRST_KEY = "apply.referral_first"  # S7: "false" turns the referral hint off
ATS_MIN_KEY = "resume.ats_min"  # S8: the ATS check warns below this percent (default 60)
NO_RESUME = "Resume building is not available in this bot."
REBUILD_KEY = "resume.rebuild_ask"  # bot_state: {"log": <Resume Log id>, "at": <iso time>}
REBUILD_ASK_MINUTES = 30
FORCE_KEY = "resume.force_ask"  # bot_state: {"job": <page id>, "text": <refused instruction>}
MAX_GAP_BUTTONS = 2
PICK_KEY = "resume.gap_pick"  # bot_state: {"job": <page id>, "gaps": [...], "picked": [...]}
# #13 (28 Oct): the job's keywords you have that the built resume leaves out, for the
# "Add N keywords" button under the preview. bot_state: {"job": <page id>, "terms": [...]}
MISSING_KEY = "resume.missing_keywords"
MAX_MISSING_TERMS = 8
MAX_PICK = 8  # gap names offered in the picker
REBUILD_ASK = (
    "What should change? Send your instructions as your next message, for example:\n"
    "- put Terraform first in the skills\n"
    "- drop Oracle\n"
    "- use the word observability in the monitoring bullet\n"
    "Only skills you have (Skills Inventory, Term Map) can be added.\n"
    "Ref {ref}"
)
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
MATRIX_LINE = re.compile(r"^(Strong|Transferable|Gap) \| ")
MAX_UNTRUSTED = 10  # F27-03: old Apply verdicts without a table set aside before one card
MAX_WAITING_LIST = 25
MIN_PER_BOARD = 5
REFERENCE_TTL_SECONDS = 600
NO_TARGET = "DRY RUN: no Job Opportunities target in this environment, nothing to show."
ADD_USAGE = ("Send /add <job link>: the job's page on the company site (the page LinkedIn or "
             "another app sends you to). The bot reads it, saves and screens the job, adds the "
             "company to Target Companies and builds your resume.")
ADD_PASTE = "Paste the description instead: send /jd {url}, paste the text, then /done."
CONTACTS_USAGE = ("Send /contacts <job link or id>. A job not in Notion yet is saved first. "
                  "For a LinkedIn job (never opened by the bot) add the company and country: "
                  "/contacts <link> <company>, <country>, <role>")
CONTACTS_LINKEDIN = ("The bot never opens {host} pages, so it needs the company and the "
                     "country from you. Send:\n/contacts {url} <company>, <country>, <role>\n"
                     "for example: /contacts {url} Acme Cloud, Poland, DevOps Engineer\n"
                     "It saves the job, finds 2 contacts and shows your LinkedIn connections "
                     "there with the referral messages.")
# LOG-16: a saved Irish permits list older than this is said once a month (bot_state key).
PERMITS_OLD_DAYS = 30
PERMITS_TOLD_KEY = "ie_permits.old_told"
ADD_TIMEOUT = 30.0  # seconds for the /add page (a /fetch page gets http.PAGE_TIMEOUT_SECONDS)
ADD_COMPANIES_KEY = "apply.add_companies"  # Autopilot A2: "true" turns it on
ANSWERS_KEY = "reply.answers"  # bot_state: {"items": {key: draft answer}} (5 Nov)
AUTO_PREP_KEY = "autoprep.done"  # bot_state: {"jobs": {page id: iso date}} (D)
ADD_PLACE_CHARS = 3000  # the start of the job text where /add looks for the place
ADD_LONGER_CHARS = 200  # a /add description this much longer replaces a full one
ADD_BLOCKED = ("The bot never opens {host} pages. Open the job there, tap Apply, and send /add "
               "with the company site's link it takes you to.\nOr " + ADD_PASTE[0].lower() +
               ADD_PASTE[1:])
# The bot sends a long text as several messages (telegram_bot.split_text); this only stops
# a runaway answer.
MAX_TEXT = 20000
NO_GAP = ("none", "n/a", "-")  # a Gaps cell that says there is none
HIGH_ALERT = "\U0001F525 Apply high: apply today while the posting is fresh."
MAX_HIGH_ALERTS = 5
ADDED_ALL_KEY = "discover.added_all"  # bot_state: the companies /newcompanies Add all added
MAX_ADDED_NAMES = 40
# About what one screened job costs (Haiku measured 10 Oct; Gemini 3.5 Flash-Lite on 28 Oct:
# 82 calls, $0.044), for the /screen choice. Another model: Haiku's figure scaled by its price.
SCREEN_COST_PER_JOB = 0.003
SCREEN_COSTS = {"claude-haiku-4-5": SCREEN_COST_PER_JOB, "gemini-3.5-flash-lite": 0.0006}
MAX_KEYWORDS = 6  # missing keywords shown on a /pending card
MAX_REWORD = 4  # cards sent at once after a screening; the rest are in /pending


class JobClosed(Exception):
    """The job board says the job is gone (a Greenhouse 404, 11 Nov)."""


# 6-01 (11 Nov): a closed Greenhouse job saved a row "Greenhouse, LearnUpon" with the board.
JOB_CLOSED = ("This job is closed: the job board no longer has it ({url}). Nothing was "
              "saved. Pick an open job from the company's careers page.")


@dataclass
class Reply:
    text: str
    buttons: list[tuple[str, str]] = field(default_factory=list)  # (label, callback data)
    document: tuple[str, bytes] | None = None  # (filename, PDF bytes); text is the caption
    edit: bool = False  # after a button tap: replace that message instead of sending one
    column: bool = False  # one button per row (a list to pick from)
    copy: list[tuple[str, str]] = field(default_factory=list)  # APPLY-24: (label, text to copy)
    raw: bool = False  # APPLY-24: only the value, without the [DEV] label
    grid: int = 0  # so many buttons in a row


# /screen takes the jobs today's /fetch found unless you say week or all (6 Nov).
SCREEN_DEFAULT = "today"
SCREEN_SCOPES = {"today": "today", "week": "week", "all": "all", "whole": "all"}
SCREEN_USAGE = ("/screen screens the jobs today's /fetch found. Other forms:\n"
                "/screen week - the jobs found in the last 7 days\n"
                "/screen all - every job waiting to be screened\n"
                "/screen batch - send them to the half-price batch\n"
                "/screen collect - save the batch answers\n"
                "/screen <job link or page id> - screen one job again\n"
                "Jobs ready for your decision are in /pending.")


def _job_ref(ref: str) -> bool:
    """False for a plain word or a sentence: /screen pending (8 Oct) reached Notion as a
    page id and failed with HTTP 400. Links, posting IDs and page ids pass."""
    return " " not in ref and not ref.isalpha()


def _parsed_time(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value)).replace(tzinfo=None) if value else None
    except ValueError:
        return None


def _contacts_reply(result: Any) -> Reply:
    """A contact lookup's message; the domain question gets a button per domain found."""
    buttons = []
    if result.status == "waiting_domain":
        ref = contact_finder.job_ref(result.job_id)
        for domain in result.domain_options:
            data = f"dm:{ref}:{domain}"
            if len(data.encode()) <= 64:  # Telegram's limit for button data
                buttons.append((f"Use {domain}", data))
    return Reply(result.message, buttons)


def _one_line(text: str | None) -> str:
    """A company or title on one line (some alert titles carry a line break)."""
    return " ".join((text or "").split())


def _by_board(rows: list[JobRow]) -> str:
    """"12 LinkedIn, 9 Pracuj.pl" for the jobs waiting for a description."""
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.board or "Other"] = counts.get(row.board or "Other", 0) + 1
    return ", ".join(f"{n} {board}" for board, n in counts.items())


def _contact_ids(contacts: list[Any]) -> list[str]:
    return [c.page_id for c in contacts if getattr(c, "page_id", None)]


def short_id(page_id: str) -> str:
    """Page ID for callback data: a Notion UUID without hyphens (32 characters)."""
    return page_id.replace("-", "") if UUID_RE.match(page_id) else page_id


REQUEST_RE = re.compile(
    r"^\s*(?:please\s+)?(?:add|include|put|list|mention)\s+(.+?)"
    r"(?:\s+(?:to|in|into|on|under)\s+(?:the\s+|that\s+|my\s+)?"
    r"(?:skills?|resume|cv|table|list|section|it)\b.*)?\s*[.!]?\s*$", re.IGNORECASE)
FILLER = {"that", "the", "this", "a", "an", "my", "also"}


def requested_terms(text: str, known: str | None = None) -> list[str]:
    """Skill names from an instruction like "add that powershell in that resume", spelled as
    in `known` (the job's Gaps) when they match: ["PowerShell"]."""
    match = REQUEST_RE.match(text or "")
    if not match:
        return []
    spelled = {g.casefold(): g for g in split_gaps(known)}
    terms = []
    for part in re.split(r",|\band\b|&", match.group(1)):
        words = [w for w in part.split() if w.casefold() not in FILLER]
        term = " ".join(words).strip(" .")
        if term:
            terms.append(spelled.get(term.casefold(), term))
    return terms


def same_page(a: str, b: str) -> bool:
    return short_id(a) == short_id(b)


def matched_skills(body: list[str]) -> list[str]:
    """Your skills the newest screening matched to the job (its Strong rows first, then
    Transferable): the stack line of a LinkedIn note (P11)."""
    start = max((i for i, b in enumerate(body) if b.startswith(SECTION_PREFIX)), default=None)
    if start is None:
        return []
    found: dict[str, list[str]] = {"Strong": [], "Transferable": []}
    for line in body[start + 1:]:
        if MATRIX_LINE.match(line):
            parts = [p.strip() for p in line.split("|")]
            if parts[0] in found and len(parts) > 2 and parts[2] and parts[2] != "none":
                found[parts[0]].append(parts[2].split("(")[0].strip())
    return [*found["Strong"], *found["Transferable"]]


def match_rows(body: list[str]) -> list[tuple[str, str]]:
    """(Strong | Transferable | Gap, the requirement) of the newest "Screening (" section."""
    return [(kind, req) for kind, req, _skill in match_rows_with_skill(body)]


def match_rows_with_skill(body: list[str]) -> list[tuple[str, str, str]]:
    """(kind, the requirement, your skill it matched or "none") of the newest screening."""
    start = max((i for i, b in enumerate(body) if b.startswith(SECTION_PREFIX)), default=None)
    if start is None:
        return []
    rows = []
    for line in body[start + 1:]:
        if MATRIX_LINE.match(line):
            parts = [p.strip() for p in line.split("|")]
            rows.append((parts[0], parts[1] if len(parts) > 1 else "",
                         parts[2] if len(parts) > 2 else ""))
    return rows


_ALL_OF = re.compile(r"\band\b|&", re.I)
_ONE_OF = re.compile(r"\bor\b|\blike\b|such as|e\.g\.|\bone of\b|\bany of\b|/", re.I)


def strong_names(requirement: str, skill: str) -> str:
    """SMALL-01 (14 Dec, EY Cloud Security Engineer): "strong on ... PowerShell, Bash,
    Python" named the job's whole list, PowerShell too, which you do not have: the job asks
    for one of them and you match through Bash. From a requirement that names several
    skills, only those your matched skill covers are shown (else your skill itself)."""
    short = short_requirement(requirement)
    names = requirement_skills(requirement)
    mine = skill.split("(")[0].strip()
    if len(names) < 2 or not mine or mine.casefold() == "none":
        return short
    if _ALL_OF.search(requirement) and not _ONE_OF.search(requirement):
        return short  # "AWS, Terraform and Kubernetes": the job asks for all of them
    key = canon(mine)
    kept = [n for n in names if canon(n) and (canon(n) in key or key in canon(n))]
    return ", ".join(kept) if kept else mine


MAX_QUICK_WORDS = 3  # APPLY-24: a longer plain message is no question for a saved answer
CARD_KEY = "pending.card"  # Notion Config (S11): "full" brings back the long /pending card
TOP_GAPS = 3
WHY_CHARS = 160


def why_line(row: JobRow, body: list[str], permits: tuple[str, int] | None = None) -> str:
    """S11 (23 Nov): the verdict in one line, from the screening table (no AI): what you match
    strongly, how much is transferable, and a stated sponsorship."""
    rows = match_rows_with_skill(body)
    # P9 / F25-13: "strong on Strong knowledge of Azure Kubernetes Service (AKS) and ..."
    strong = [strong_names(req, skill) for kind, req, skill in rows if kind == "Strong" and req]
    near = sum(1 for kind, _req, _skill in rows if kind == "Transferable")
    parts = []
    if strong:
        parts.append("strong on " + ", ".join(strong[:2])
                     + (f" (+{len(strong) - 2} more)" if len(strong) > 2 else ""))
    if near:
        parts.append(f"{near} transferable")
    if row.sponsorship == "Stated yes":
        parts.append("sponsorship stated")
    if permits:
        parts.append(f"{permits[1]} Irish permits issued to it")
    text = "; ".join(parts) or ("no requirement matched strongly" if rows else
                                "not screened (the AI gave no table)")  # P26 / F25-32 F
    if len(text) > WHY_CHARS:
        text = text[:WHY_CHARS - 3].rstrip() + "..."
    return f"Why: {text}"


def shown_gap(gap: str, ref: Any = None) -> str:
    """A gap as /gaps shows it (F27-05, D-07: "alerting"): one written all in lowercase
    gets the tool's proper name ("gitops" -> GitOps), else a capital first letter; a name
    with capitals stays as the job wrote it ("ArgoCD")."""
    if not gap.islower():
        return gap
    name = tool_name(gap, ref)
    return name[:1].upper() + name[1:] if name[:1].islower() else name


def gap_key(gap: str) -> str:
    """One key for the ways a gap is written (F26-13): "AWS certifications" is "AWS
    certification", "Azure Kubernetes Service (AKS)" is "Azure Kubernetes Service"."""
    text = re.sub(r"\s*\([A-Za-z0-9&/-]{1,10}\)$", "", gap.strip()).casefold()
    words = text.split()
    if words and len(words[-1]) > 4 and words[-1].endswith("s") and \
            not words[-1].endswith(("ss", "us", "is")):
        words[-1] = words[-1][:-1]
    return " ".join(words)


CLOSED_STOP = "the job looks closed"  # form_bot's stop reason for a closed posting
MAX_LEFT_NAMES = 4  # fields left for you named in a Run Log job line


def job_line(job: str, result: Any) -> str:
    """AUTO-MON-03 C: a dry run in one line for the Run Log ("Acme, DevOps: filled 7 of 12;
    left: Salary, Notice period"; "...: stopped: the page asks for a captcha")."""
    from jobengine.apply import form_bot, form_submit

    if result.submitted == form_submit.CONFIRMED_STATE:
        return f"{job}: applied by the bot (confirmed)"
    if result.stopped:
        return f"{job}: stopped: {result.stopped}"
    done = form_bot.filled(result.answers)
    line = f"{job}: filled {len(done)} of {len(result.answers)}"
    left = [form_bot.question(a.field.label) for a in result.answers if a not in done]
    if left:
        more = f" and {len(left) - MAX_LEFT_NAMES} more" if len(left) > MAX_LEFT_NAMES else ""
        line += f"; left: {', '.join(left[:MAX_LEFT_NAMES])}{more}"
    if result.submitted == form_submit.UNCLEAR:
        line += "; Submit pressed, no confirmation"
    elif result.submitted.startswith("not submitted"):
        line += f"; Apply by hand: {result.submitted.removeprefix('not submitted: ')}"
    return line
# AUTO-MON-03 A: job sites that refuse a browser from Cloud Run (15 Dec /dryrun: Aptiv on
# Workday, Bosch on SmartRecruiters). You apply there yourself; no workaround.
REFUSING_SITES = (("myworkdayjobs.com", "Workday"), ("myworkdaysite.com", "Workday"),
                  ("smartrecruiters.com", "SmartRecruiters"))


def refusing_site(url: str) -> str:
    """The name of a job site that refuses Cloud Run, or "" (any other site)."""
    host = (urlsplit(url).hostname or "").lower()
    return next((name for part, name in REFUSING_SITES
                 if host == part or host.endswith("." + part)), "")


NO_FORM_STOPS = ("no form fields found", "this page has no application form")


def owned_gap(ref: Any, gap: str) -> bool:
    """True when Skills Inventory or Term Map backs the gap, also without its trailing
    general words ("Azure Cloud" is your Azure)."""
    if ref.lookup(gap) is not None:
        return True
    # F27-05 (Full test 2 D-07): "Azure Kubernetes Service (AKS)" was a gap while AKS is yours.
    named = re.fullmatch(r"(.+?)\s*\(([A-Za-z0-9&/-]{2,10})\)", gap.strip())
    if named and (ref.lookup(named.group(2)) is not None
                  or ref.lookup(named.group(1)) is not None):
        return True
    # F27-09: and without the brackets ("Azure Kubernetes Service" is AKS): a name of three or
    # more capitalised words is looked up by its initials too.
    words = re.findall(r"[A-Za-z][\w-]*", gap)
    if len(words) >= 3 and all(w[0].isupper() for w in words):
        if ref.lookup("".join(w[0] for w in words)) is not None:
            return True
    words = gap.split()
    while len(words) > 1 and words[-1].casefold() in GENERAL_WORDS:
        words.pop()
    return len(words) < len(gap.split()) and ref.lookup(" ".join(words)) is not None


def gaps_line(row: JobRow, body: list[str] | None = None) -> str:
    # P9: each skill a gap names, short; SCREEN-13: not one the Why line calls a strength
    strong = [req for kind, req, _skill in match_rows_with_skill(body or []) if kind == "Strong"]
    gaps = clean_gaps(split_gaps(row.gaps), strong)
    if not gaps:
        return "Gaps: none"
    more = f" and {len(gaps) - TOP_GAPS} more" if len(gaps) > TOP_GAPS else ""
    return f"Gaps: {'; '.join(gaps[:TOP_GAPS])}{more}"


def language_line(body: list[str]) -> list[str]:
    """SCREEN-21: ["🗣 The advert lists Polish ..."] when the newest screening noted it."""
    start = max((i for i, b in enumerate(body) if b.startswith(SECTION_PREFIX)), default=None)
    for line in body[start + 1:] if start is not None else []:
        if line.startswith("Note: the advert lists "):
            text = line.removeprefix("Note: ").removesuffix(": read it yourself")
            return [f"🗣 {text[0].upper()}{text[1:]}"]
    return []


def match_counts(body: list[str]) -> dict[str, int]:
    """Strong, Transferable and Gap counts from the newest "Screening (" section."""
    start = max((i for i, b in enumerate(body) if b.startswith(SECTION_PREFIX)), default=None)
    counts = {"Strong": 0, "Transferable": 0, "Gap": 0}
    if start is None:
        return counts
    for line in body[start + 1:]:
        match = MATRIX_LINE.match(line)
        if match:
            counts[match.group(1)] += 1
    return counts


ONE_AT_A_TIME = ("Check the resume: tap Approve resume, or Rebuild to change it. Then you "
                 "get the job link to apply, and the next job comes after I applied or Not "
                 "applying.")
# P1 (4 Dec): bot_state {"job", "started"} while a dry run runs; left set when the instance
# died in it (out of memory), and the next start-up says so.
DRYRUN_RUNNING_KEY = "dryrun.running"
# A Status past Approved: /add does not set such a row back to Approved (F26-01).
LATER_STATUSES = ("Resume built", "Applied", "Screening", "Interview", "Offer", "Rejected",
                  "Ghosted")
FETCH_RUNNING_KEY = "fetch.running"  # P22: bot_state {"at": local iso time} while a /fetch runs
FETCH_BUSY = timedelta(minutes=30)  # a note older than this is not "already running"
PENDING_COUNTRY = "pending.country"  # bot_state: {"country": <Country option> | None,
#                                                  "scope": "today" | "week" | "all"}
# Phase 23 3-01 (8 Nov): a bare /pending in Telegram shows the jobs today's /fetch found
# (274 waited, from every day); /pending week and /pending all, or the buttons, for more.
PENDING_DEFAULT = "today"
# F26-08: "/pending week" typed is 7 days (it said "the last 3 days"); the "Last 3 days"
# button (12 Nov, your rule) keeps its scope "week".
PENDING_SCOPES = {"today": "today", "week": "days7", "all": "all", "whole": "all"}
PENDING_WEEK_DAYS = 7
QUICK_KEEP_MINUTES = 5
VERSIONS_KEY = "resume.versions"  # bot_state: {"items": {Resume Log id: [the job's tools named]}}
MAX_VERSIONS = 80
WAY_WORDS = {"autopilot": form_finder.AUTOPILOT, "assisted": form_finder.ASSISTED,
             "byhand": form_finder.BY_HAND, "hand": form_finder.BY_HAND}
SCOPE_BUTTONS = {"today": "Today", "week": "Last 3 days", "all": "Everything"}
# /pending by the day a /fetch FIRST found the job (12 Nov, your rule; 10 Nov it was the posted
# day): Today = First seen today, the same list as the Notion "By day" view's Today group,
# Last 3 days = first seen in the last 3 days. The Swept date moves to today whenever a /fetch
# sees a job again (36 "today" in Poland against 6 in Notion), so it is only a fallback, then
# the Posted date. Country first, then Today, Last 3 days and Everything inside that country.
PENDING_RECENT_DAYS = 3
REMOTE_EU = "Other"  # Country option of remote jobs open across the EU or Europe
COUNTRY_ORDER = ("Poland", "Netherlands", "Ireland", REMOTE_EU)
COUNTRY_WORDS = {"pl": "Poland", "poland": "Poland", "polska": "Poland",
                 "nl": "Netherlands", "netherlands": "Netherlands", "holland": "Netherlands",
                 "ie": "Ireland", "ireland": "Ireland",
                 "remote": REMOTE_EU, "eu": REMOTE_EU, "europe": REMOTE_EU, "other": REMOTE_EU}
CHOOSE_COUNTRY = ("Which country do you want to review now? Only that country's jobs come, "
                  "one at a time.")  # F25-05: no VPN since 27 Oct
# F25-05 (3 Dec, DEV bot): /pending offered jobs posted a month ago first (no /fetch since
# 24 Nov, and the Sunday link check does not run while Scheduler is paused). A job posted
# more than PENDING_OLD_DAYS ago now comes after the newer ones and its card says its age;
# nothing is expired or hidden.
PENDING_OLD_DAYS = 14


# P5 / F25-12 (4 Dec): Adzuna's site refuses Cloud Run and shows its pages only in Europe,
# so a job that has only Adzuna's snippet says how to get its text.
ADZUNA_ONLY = ("🔎 Adzuna only: its link opens only from Europe (a VPN from India); or "
               "/jd <link> and paste the company's own job page.")


def adzuna_only(row: JobRow, kind: str | None) -> bool:
    """The job's link is Adzuna's and its description is not the full one."""
    from urllib.parse import urlsplit

    host = (urlsplit(row.url or "").hostname or "").lower()
    return "adzuna." in host and kind != "full"


def old_job_age(row: JobRow, today: date) -> int | None:
    """The job's age in days when it is older than PENDING_OLD_DAYS, else None."""
    age = days_old(row, today)
    return age if age is not None and age > PENDING_OLD_DAYS else None


def country_label(country: str | None) -> str:
    return "Remote EU" if country in (None, "", REMOTE_EU) else country


# PENDING-01 (14 Dec): one Next took 10 to 12 seconds, because it read the whole waiting list
# and your country choice from Notion again. Next and More use the list of the card before, for
# this long; the job shown is looked up, so one you handled meanwhile never comes back.
LIST_TTL_SECONDS = 600


@dataclass
class _Listed:
    """The waiting list as the last /pending card saw it."""

    stamp: float
    rows: list[JobRow]  # every country and day, ranked
    waiting: str | None  # the "jobs need the JD" line
    short: bool  # Config pending.card: short cards or full ones


# The /pending country buttons in short (12 Nov, your request: PL instead of Poland).
COUNTRY_SHORT = {"Poland": "PL", "Netherlands": "NL", "Ireland": "IE", REMOTE_EU: "EU"}


def country_short(country: str | None) -> str:
    return COUNTRY_SHORT.get(country or REMOTE_EU, country or "EU")


def _agency(values: dict[str, Any]) -> bool:
    """A recruitment agency's post (Visa flags): no cold mails (decision of 30 Sep)."""
    from jobengine.screen.visa import AGENCY_FLAGS

    return bool(set(AGENCY_FLAGS) & set(values.get("Visa flags") or []))


REPORT_BUTTONS = 4  # reason buttons under /fetchreport
MAX_SKILL_BUTTONS = 8  # skills offered under /gaps
MAX_SKILL_WORDS = 3  # longer gaps are sentences ("Experience designing CI/CD pipelines")
LINKEDIN_PASTE = ("Open the link, save the page (Ctrl+S; Chrome or Edge: \"Webpage, Single "
                  "File\"; Firefox: \"Web Page, complete\") and send the file here (for another "
                  "job: send /jd <link> first, then the file). Or copy the "
                  "description, paste it and tap Done. The bot saves it in Notion, screens the "
                  "job (one AI call), shows its card, then the next job.")
MIN_PASTE_CHARS = 80  # a /done paste shorter than this is not a job description (10 Nov)
SNIPPET_PASTE_CHARS = 600  # shorter: asked once whether it is really the whole job (F25-30)
JD_DAYS = 3  # /jd shows the jobs posted in the last 3 days (10 Nov, your request)
JD_BOARD_KEY = "jd_board"  # bot_state: {"board": the /jd board you tapped, None for all}
SAVED_PAGE_WHICH = ("{name}: which job is it? Open it with /jd first (or send /jd <the job's "
                    "link>), then send the saved page again. The page itself did not name a job "
                    "that is in Notion.")
SAVED_PAGE_EMPTY = ("{name}: no job description found in it ({chars} characters). Save the page "
                    "while the job is open and fully shown (Chrome or Edge: \"Webpage, Single "
                    "File\"; Firefox: \"Web Page, complete\"), or paste the text instead, then "
                    "/done.")
BUILD_FAILED_HINT = ("The job stays Approved without a resume. Tap Try again to build it again, "
                     "reply with a correction, or tap Not applying to drop it and see the next "
                     "job.")
# F26-13 (7 Dec, Full test 1 D-12): a failed Rebuild said "without a resume" though version 1
# was approved and stays.
REBUILD_FAILED_HINT = ("Your approved resume stays as it is. Tap Try again, reply with a "
                       "correction, or tap Not applying to drop the job.")
NO_FULL_JD = ("Only a short snippet of the job description was found, so the match is not "
              "checked. Open the link to read the job, or paste it with /jd <link>.")


def _has_key(provider: str, settings: Any) -> bool:
    """The account's keys are set (Leftover credits: every account)."""
    if provider == "tomba":
        return bool(settings.tomba_api_key and settings.tomba_api_secret)
    return bool(getattr(settings, f"{provider}_api_key", None))


def short_link(url: str | None) -> str | None:
    """A LinkedIn alert link without its tracking query (it made the /pending card huge,
    5 Oct test P7); any other link as it is."""
    if url and jd_capture.linkedin_posting_id(url):
        parts = urlsplit(url)
        return f"{parts.scheme}://{parts.netloc}{parts.path}"
    return url


def waits_for_you(reply: Reply) -> bool:
    """A reply whose buttons keep the job on screen (a failed build, Add anyway)."""
    return any(data.startswith(("rb:", "fc:")) for _, data in reply.buttons)


FETCH_HINT = ("After your last job: /fetchcontacts finds the contacts and writes the Gmail "
              "drafts, with the resume attached, for every job you applied to today.")
NOT_APPLYING_ASK = "Why are you not applying? (It goes to Notion.)"
# code -> (what you tapped, the Skip reason option)
NOT_APPLYING = {"c": ("the job is closed or expired", "Expired"),
                "f": ("not a fit after all", "Other"),
                "o": ("another reason", "Other")}


TOKEN_ERRORS = ("invalid_grant", "expired or revoked")
TOKEN_ALERT_KEY = "gmail_token_alert"
TOKEN_ALERT = ("\u26a0\ufe0f A Gmail token has expired (invalid_grant): replies and sent mails "
               "are not checked. /gmailtoken shows which one; /gmailtoken m02 or /gmailtoken "
               "mm renews it in 2 minutes (a sign-in link, then you paste the address you land "
               "on), then /restart. While the Google OAuth app is in Testing, tokens expire "
               "every 7 days: publishing the app stops that (Phase 9, P9-37).")


def screen_cost(s: Settings, config: Any) -> tuple[str, float]:
    """The screening model and about what one job costs on it."""
    from jobengine.llm import DEFAULT_MODEL, PRICES_PER_MTOK, model_for

    model = model_for("score", config, s)
    if model in SCREEN_COSTS:
        return model, SCREEN_COSTS[model]
    base, price = PRICES_PER_MTOK.get(DEFAULT_MODEL), PRICES_PER_MTOK.get(model)
    if not base or not price:
        return model, SCREEN_COST_PER_JOB
    # A screening reads about 10 times as many tokens as it writes.
    return model, SCREEN_COST_PER_JOB * (price[0] * 10 + price[1]) / (base[0] * 10 + base[1])


class Desk:
    def __init__(
        self,
        s: Settings,
        deps: ScreenDeps,
        state: BotState,
        today: Callable[[], date] = date.today,
        now: Callable[[], datetime] = datetime.now,
        resume: ResumeDeps | None = None,
        contacts: ContactDeps | None = None,
        mail: MailDeps | None = None,
        track: TrackDeps | None = None,
        track_now: Callable[[], datetime] | None = None,
        strategy: StrategyDeps | None = None,
    ):
        self.s = s
        self.deps = deps
        self.resume = resume
        self.contacts = contacts
        self.mail = mail
        self.track = track
        self._track_now = track_now
        self.strategy = strategy
        self.state = state
        # /gaps "Hands-on" / "Production" buttons: adds a Skills Inventory row (real_desk and
        # fake_desk set it; None means the buttons are not offered).
        self.add_skill: Callable[[str, str, str], None] | None = None
        # 🤝 LinkedIn Connections (contacts/connections.py): None when not set up here.
        self.connections: connections.ConnectionsStore | None = None
        # LOG-18: screening writes "Contacts to find" 1 when your connections work there.
        self.deps.connections_at = self.helpful_connections
        # /add (23 Oct): adds a Target Companies row (notion_repo.CompanyAdder); None: not here.
        self.companies: Any = None
        # The daily report and failure alerts by email (alerts.py): (subject, text) -> None
        # when sent, else why not.
        self.owner_mail: alerts.Mailer = lambda subject, text: alerts.owner_mail(
            self.s, subject, text)
        # Auto-apply (H8): the Notion "Answer bank" and "Auto-apply issues" tables
        # (notion_repo.NotionTable); None where not writable (DRY RUN).
        self.answer_bank: Any = None
        # FORM-RULES (21 Dec): reads the Form rules table rows; None when this bot has none.
        self.form_rules_rows: Callable[[], list[dict[str, Any]]] | None = None
        self.autoapply_issues: Any = None
        self.open_card: tuple[str, datetime] | None = None  # APPLY-24: the job in the review
        self.bills_table: Any = None  # REMIND-01
        # APPLY-25: (rows, company -> platform, progress) -> form_finder.Result; None: not here
        self.find_forms: Callable[..., form_finder.Result] | None = None
        self._quick_kept: tuple[datetime, list[dict[str, str]], Any] | None = None
        self._ways: tuple[datetime, dict[str, dict[str, str]]] | None = None
        self.research_table: Any = None  # FETCH-43: "JD research", None: not written here
        self.audit_table: Any = None  # Weekly Audit (27 Oct); None: the audit is Telegram only
        self.run_log_table: Any = None  # Run Log (18 Nov): one row per scheduled run
        self.error_log_table: Any = None  # Error Log (18 Nov): one row per problem per day
        self.screen_check_table: Any = None  # Screening Check (S3, 23 Nov): 10 a week
        self._audit_checked: date | None = None  # the day the weekly audit was last checked
        # The weekly job board check (sweep/board_watch.py): (today, folder) -> the checks;
        # None where Target Companies cannot be read.
        self.board_reader: Callable[[date, Path], list[Any]] | None = None
        # Visa sponsor companies (sweep/sponsors.py): (candidate, today, fits) -> Checked;
        # None where job boards cannot be read.
        self.sponsor_reader: Callable[[Any, date, Any], Any] | None = None
        self.sponsor_clock: Callable[[], float] = time.monotonic  # the run's time limit
        # P20: the Telegram file id of the PDF in the message whose button was tapped.
        self.tap_file: str | None = None
        # The outside heartbeat (heartbeat.py, H4): True pings the check, False its /fail.
        self.heartbeat: Callable[[bool], bool] = lambda ok: heartbeat.ping(self.s, ok)
        # Set by the bot for each update: sends a reply at once (before a long build).
        self.notify: Callable[[Reply], None] | None = None
        self.today = today
        self.now = now
        window = int(s.screening.get("jd_capture_minutes", jd_capture.WINDOW_MINUTES))
        self.captures = Captures(state, window)
        self._reference: tuple[float, Reference] | None = None
        self._ranker: Ranker | None = None
        self._listed: _Listed | None = None  # PENDING-01: the list Next goes through
        self._choice: dict[str, Any] | None = None  # the country and scope chosen
        # The Irish permits list (ie_permits.py): read once a day, None when it failed; the
        # note says where it came from (for /health).
        self._permits: tuple[date, Any] | None = None
        self.permits_note = ""
        # FETCH-42 B: one more round of the company look-up (sweep/runner.py look_up_waiting);
        # None: not available here.
        self.look_up: Callable[[Callable[[str], None]], Any] | None = None
        self.out_dir = ROOT_DIR / "out"
        # Cloud Run has no out/ folder (it lives on your PC): the copy kept in the repo,
        # config/ie_permits.xlsx, is read when out/ has none (Phase 24, 3 Dec).
        self.repo_permits_dir = ROOT_DIR / "config"
        self.get_file: Callable[[str], tuple[str, str, bytes]] = \
            lambda url: http.get_file(url, s=self.s)
        # Reads one public page (the employer's link behind an Adzuna job).
        self.get_page: Callable[[str], tuple[str, str]] = \
            lambda url: http.get_page(url, s=self.s, blocked=blocked_hosts(self.s))
        # /add (B-03, 26 Oct): you wait for that one page, so a slow company site gets longer.
        self.get_slow_page: Callable[[str], tuple[str, str]] = \
            lambda url: http.get_page(url, s=self.s, blocked=blocked_hosts(self.s),
                                      timeout=ADD_TIMEOUT)
        # A job board's public API (a Greenhouse job, 10 Nov): JSON instead of a page.
        self.get_json_page: Callable[[str], tuple[str, str]] = \
            lambda url: http.get_page(url, s=self.s, accept_json=True, timeout=ADD_TIMEOUT)
        # FETCH-38: a job system's public list and its feed, as /fetch reads them.
        self.get_api: Callable[[str, Any], Any] = \
            lambda url, params: http.get_json(url, params=params or None, s=self.s)
        self.get_feed: Callable[[str], tuple[str, str]] = \
            lambda url: http.get_page(url, s=self.s, blocked=blocked_hosts(self.s),
                                      accept_feed=True, timeout=ADD_TIMEOUT)

    @property
    def repo(self) -> JobsRepo | None:
        return self.deps.repo

    def reference(self) -> Reference:
        stamp = self.now().timestamp()
        if self._reference is None or stamp - self._reference[0] > REFERENCE_TTL_SECONDS:
            self._reference = (stamp, self.deps.reference())
        return self._reference[1]

    # ------------------------------------------------------------ /pending

    def permits(self) -> Any:
        """The Irish permits list (flow feature 6), read once a day; None when unavailable."""
        from jobengine import ie_permits

        today = self.today()
        if self._permits is None or self._permits[0] != today:
            url = (self.deps.config().get(ie_permits.URL_KEY)
                   or self.s.screening.get("ie_permits_url"))
            found, problem = None, "no gov.ie link in Config ie_permits.url"
            # LOG-16 (24 Nov): gov.ie refused the bot (HTTP 403) every day, an Error Log row
            # each day. The copy you saved is read quietly first; gov.ie is asked only when
            # there is none, and an old copy is told once a month.
            found = self._saved_permits(today)
            if found is not None:
                url = None
            if url:
                try:
                    found = ie_permits.load(str(url), self.get_file)
                    self.permits_note = f"read from gov.ie ({len(found.counts)} companies)"
                except (http.HttpError, ValueError, OSError) as exc:
                    log.warning("Irish permits list not read: %s", exc)
                    problem = f"gov.ie: {str(exc)[:120]}"
                except Exception as exc:  # a broken file never stops /pending
                    log.exception("Irish permits list not read")
                    problem = f"gov.ie: {type(exc).__name__}"
            if found is None:  # P9-20: gov.ie refuses the bot; the copy you saved instead
                saved = ie_permits.local_file(self.out_dir)
                try:
                    if saved is None:
                        raise FileNotFoundError("out/ie_permits.xlsx missing")
                    found = ie_permits.load_file(saved)
                    self.permits_note = (f"read from out/{saved.name} ({len(found.counts)} "
                                         f"companies; {problem})")
                except Exception as exc:  # a broken file never stops /pending
                    log.warning("Irish permits file not read: %s", exc)
                    self.permits_note = (f"NOT read ({problem}; {exc}). To fix: "
                                         f"{ie_permits.DOWNLOAD_HINT}")
            self._permits = (today, found)
        return self._permits[1]

    def _repo_permits(self) -> Any:
        """The copy kept in the repo (config/ie_permits.xlsx), or None. Cloud Run has no
        out/ folder and gov.ie refuses Google's address too (403), so without it the Irish
        permits line never shows there (Phase 24 stage 1, 3 Dec). The file is public
        (gov.ie "Permits issued to companies"); a new year's file is a small PR."""
        from jobengine import ie_permits

        saved = ie_permits.local_file(self.repo_permits_dir)
        if saved is None:
            return None
        try:
            found = ie_permits.load_file(saved)
        except Exception as exc:  # a broken copy: gov.ie is tried as before
            log.info("Irish permits file not read: %s", exc)
            return None
        self.permits_note = (f"read from config/{saved.name} ({len(found.counts)} companies, "
                             "the copy kept in the repo)")
        return found

    def _saved_permits(self, today: date) -> Any:
        """The Irish permits list from the copy you saved (out/ie_permits.xlsx), or None.
        A copy more than PERMITS_OLD_DAYS old is said once a month (a warning: the Error
        Log pings it), and in /health."""
        from jobengine import ie_permits

        saved = ie_permits.local_file(self.out_dir)
        if saved is None:
            return self._repo_permits()
        try:
            found = ie_permits.load_file(saved)
        except Exception as exc:  # a broken copy: gov.ie is tried as before
            log.info("Irish permits file not read: %s", exc)
            return None
        age = max(0, (today - date.fromtimestamp(saved.stat().st_mtime)).days)
        self.permits_note = (f"read from out/{saved.name} ({len(found.counts)} companies, "
                             f"saved {age} day(s) ago)")
        if age > PERMITS_OLD_DAYS:
            self.permits_note += f". It is old: {ie_permits.DOWNLOAD_HINT}"
            month = today.strftime("%Y-%m")
            told = self.state.get(PERMITS_TOLD_KEY) or {}
            if told.get("month") != month:
                log.warning("Irish permits list: out/%s is %d days old; %s", saved.name, age,
                            ie_permits.DOWNLOAD_HINT)
                self.state.set(PERMITS_TOLD_KEY, {"month": month})
        return found

    def irish_permits(self, row: JobRow) -> tuple[str, int] | None:
        if row.country != "Ireland":
            return None
        permits = self.permits()
        return permits.match(row.company) if permits is not None else None

    def all_ranked(self) -> list[JobRow]:
        assert self.repo is not None
        ref, today = self.reference(), self.today()
        rows = pending_rows(self.repo)
        marks = self._marks()

        def key(row: JobRow) -> tuple[int, int, int, int, int]:
            tier, top, score = rank_key(row, ref, today)
            newer = 0 if old_job_age(row, today) is not None else 1  # F25-05: old jobs last
            # F26-08 (7 Dec, Full test 1 C-06): "newer" came before the verdict, so a fresh
            # Apply low came before every older Apply high or normal. The verdict leads now;
            # inside it the fresh jobs come first, and an old job still never comes before a
            # fresh one of the same verdict.
            # A company that got Irish permits last year likely sponsors again (feature 6).
            # FETCH-44 (29 Dec): with the same verdict a job the autopilot can apply to comes
            # first; a job with a difficult form only comes later, it is never dropped.
            auto = self.way_of(row.page_id, row.url, row.company, marks).way \
                == form_finder.AUTOPILOT
            return (tier, newer, int(auto), top,
                    score + (2 if self.irish_permits(row) else 0))

        return sorted(rows, key=key, reverse=True)

    def chosen_country(self) -> str | None:
        """The country /pending shows (None: all), chosen with the country buttons."""
        return self._chosen().get("country")

    def chosen_scope(self) -> str:
        """Which jobs /pending shows (PENDING_SCOPES); "all" when none was chosen."""
        return str(self._chosen().get("scope") or "all")

    def _chosen(self) -> dict[str, Any]:
        """The choice, read once: only choose_country changes it (PENDING-01: one card asked
        Notion for it six times)."""
        if self._choice is None:
            self._choice = self.state.get(PENDING_COUNTRY) or {}
        return self._choice

    def chosen_way(self) -> str:
        """APPLY-25: "Autopilot", "Assisted" or "By hand" (/pending byhand); "" for all."""
        return str(self._chosen().get("way") or "")

    def in_way(self, rows: list[JobRow]) -> list[JobRow]:
        way = self.chosen_way()
        if not way:
            return rows
        saved = self._marks()
        return [r for r in rows if self.way_of(r.page_id, r.url, r.company, saved,
                                               r.posting_ids or "").way == way]

    def choose_country(self, country: str | None, scope: str | None = None,
                       way: str | None = None) -> None:
        choice = {"country": country, "scope": scope or self.chosen_scope(),
                  "way": self.chosen_way() if way is None else way}
        self.state.set(PENDING_COUNTRY, choice)
        self._choice = choice

    def scoped(self, rows: list[JobRow] | None = None, scope: str | None = None
               ) -> list[JobRow]:
        """The ranked jobs a /fetch found in the chosen scope (today, this week, all)."""
        rows = self.all_ranked() if rows is None else rows
        scope = scope or self.chosen_scope()
        today = self.today()
        return self.in_way([r for r in rows if pending_in_scope(r, scope, today)])

    def ranked(self) -> list[JobRow]:
        """The jobs to review, best first, only the chosen scope's and country's."""
        return self.in_country(self.scoped())

    def in_country(self, rows: list[JobRow]) -> list[JobRow]:
        """Only the chosen country's jobs (all of them when no country is chosen)."""
        country = self.chosen_country()
        if not country:
            return rows
        return [r for r in rows if (r.country or REMOTE_EU) == country]

    def scope_buttons(self, everything: list[JobRow]) -> list[tuple[str, str]]:
        """Buttons for the other scopes, with their counts (none for an empty one); inside a
        chosen country, that country's counts (12 Nov: country first, then the day)."""
        current = self.chosen_scope()
        mine = self.in_country(everything)
        out = []
        for scope, label in SCOPE_BUTTONS.items():
            count = len(self.scoped(mine, scope))
            if scope != current and count:
                out.append((f"{label} ({count})", f"ps:{scope}"))
        return out

    def country_menu(self, rows: list[JobRow] | None = None, text: str = CHOOSE_COUNTRY) -> Reply:
        """The country buttons. In Today or Last 3 days each shows that count and the
        country's whole count, so a country with only older jobs is still there (12 Nov)."""
        if self.chosen_country() is not None:
            # 16 Nov: after "Change country" from Poland the menu said "Last 3 days (4)" and
            # "Everything (183)", Poland's counts, next to "All (6)" for every country. The
            # menu is for choosing a country: the one chosen before is forgotten.
            self.choose_country(None)
        everything = self.all_ranked()
        rows = self.scoped(everything) if rows is None else rows
        scope = self.chosen_scope()
        counts: dict[str, int] = {}
        totals: dict[str, int] = {}
        for row in rows:
            key = row.country or REMOTE_EU
            counts[key] = counts.get(key, 0) + 1
        for row in everything if scope != "all" else rows:
            key = row.country or REMOTE_EU
            totals[key] = totals.get(key, 0) + 1
        order = [c for c in COUNTRY_ORDER if c in totals] + sorted(
            c for c in totals if c not in COUNTRY_ORDER)
        # 12 Nov, your request: "PL 5" (that day's count) is enough on the button.
        buttons = [(f"{country_short(c)} {counts.get(c, 0) if scope != 'all' else totals[c]}",
                    f"pc:{c}") for c in order]
        buttons.append((f"All ({len(rows)})", "pc:all"))
        buttons += self.scope_buttons(everything)
        waiting = len(self.jd_rows()) if self.repo is not None else 0
        if waiting:  # jobs wait for their description before they can be reviewed (/jd)
            # F27-05 (Full test 2 C-05): the count is of the last JD_DAYS days only
            buttons.append((f"No description, last {JD_DAYS} days ({waiting})", "jd:menu"))
        scope = self.chosen_scope()
        if scope != "all" and text == CHOOSE_COUNTRY:
            # F27-05 (C-05): "Jobs found today" showed 0 while /fetch had found 15: the new
            # ones wait for /screen or a description, only screened jobs are reviewed here.
            text = f"Jobs {pending_scope_text(scope)}, screened and ready to review. {text}"
        return Reply(text, buttons)

    def scope_start(self, scope: str) -> list[Reply]:
        """/pending in a scope: the country buttons, or the first card when the jobs are in
        one country, or the other scopes' buttons when none was found in this one."""
        self.choose_country(None, scope)
        everything = self.all_ranked()
        rows = self.scoped(everything)
        if not everything:
            return [Reply("Nothing to review right now.")]
        if not rows and self.chosen_way():  # APPLY-28 C: no country question for 0 jobs
            return [self.empty_group(everything)]
        if len({r.country or REMOTE_EU for r in everything}) > 1:
            return [self.country_menu(rows)]  # 12 Nov: the country first, then the day
        if not rows:
            more = self.scope_buttons(everything)
            text = f"No job {pending_scope_text(scope)} waits for review."
            if more:
                text += " Older jobs wait:"
            return [Reply(text, more)]
        return self.pending(0, rows)

    def empty_group(self, everything: list[JobRow]) -> Reply:
        """/pending autopilot with no such job: the other groups as buttons."""
        saved, counts = self._marks(), dict.fromkeys(form_finder.WAYS, 0)
        for r in everything:
            counts[self.way_of(r.page_id, r.url, r.company, saved, r.posting_ids or "").way] += 1
        return Reply(f"No {self.chosen_way()} job waits for you.",
                     [(f"{form_finder.MARK[w]} {w} ({n})", f"pw:{w.replace(' ', '').lower()}")
                      for w, n in counts.items() if n])

    def pending_command(self, args: str = "", scope: str = "all") -> list[Reply]:
        """/pending: the country buttons when the jobs are in more than one country, else the
        first card; only the jobs of `scope` (Telegram's bare /pending: today's).
        /pending <country> (pl, nl, ie, remote) or all goes straight to the cards of every
        day; /pending today or week picks the scope."""
        if self.repo is None:
            return [Reply(NO_TARGET)]
        word = args.strip().lower()
        self.choose_country(None, scope, way="")
        if word:
            if word.replace(" ", "") in WAY_WORDS:  # APPLY-25: one group, every day
                self.choose_country(None, "all", way=WAY_WORDS[word.replace(" ", "")])
                return self.scope_start("all")
            if word == "all":
                self.choose_country(None, "all")
            elif word in PENDING_SCOPES:
                return self.scope_start(PENDING_SCOPES[word])
            elif word in COUNTRY_WORDS:
                self.choose_country(COUNTRY_WORDS[word], "all")
            else:
                return [Reply("Send /pending, or /pending today, week, all, poland, "
                              "netherlands, ireland, remote, autopilot, assisted or byhand.")]
            return self.pending(0)
        return self.scope_start(scope)

    def ranker(self) -> Ranker:
        """The free skill matcher (sweep/rank.py), rebuilt when the reference data is."""
        ref = self.reference()
        if self._ranker is None or self._ranker.ref is not ref:
            self._ranker = Ranker(ref)
        return self._ranker

    def keyword_lines(self, body: list[str]) -> list[str]:
        """Skill match, missing keywords and the job's words for skills you have (no AI)."""
        jd, _kind = description(body)
        if not jd:
            return []
        found = self.ranker().keywords(jd)
        lines = []
        if found.share is not None:
            named = len(found.have) + len(found.missing)
            # LOG-06: what it counts (the tools you have), next to the resume's ATS check.
            lines.append(f"Skill match: you have {len(found.have)} of the {named} tools it "
                         f"names ({found.share}%)")
        if found.missing:
            more = len(found.missing) - MAX_KEYWORDS
            extra = f" and {more} more" if more > 0 else ""
            lines.append(f"Missing keywords: {', '.join(found.missing[:MAX_KEYWORDS])}{extra}")
        if found.reword:
            pairs = "; ".join(f"{theirs} (your {mine})"
                              for theirs, mine in found.reword[:MAX_REWORD])
            lines.append(f"Use their word: {pairs}")
        return lines

    def match_lines(self, row: JobRow, body: list[str], counts: dict[str, int]) -> list[str]:
        """The match lines of a card. With no full description nothing was matched, so the
        card says so instead of showing an empty match as "Gaps: none"."""
        _jd, kind = description(body)
        if only_introduction(body) and not row.gaps:  # SCREEN-20
            return [f"Match: {FEW_REQUIREMENTS_NOTE}"]
        if kind != "full" and not any(counts.values()) and not row.gaps:
            return [NO_FULL_JD]
        if not any(counts.values()) and not row.gaps:
            # P26 / F25-32 F: the Tenstorrent card said "0 strong, 0 transferable, 0 gaps"
            # when the AI gave no screening table.
            return [f"Match: not screened (the AI gave no table). /screen "
                    f"{row.url or short_id(row.page_id)} to try again"]
        return [f"Match: {counts['Strong']} strong, {counts['Transferable']} transferable, "
                f"{counts['Gap']} gaps", *self.keyword_lines(body),
                f"Gaps: {'; '.join(split_gaps(row.gaps)) or 'none'}"]

    def short_cards(self) -> bool:
        """S11: the short /pending card, unless Notion Config pending.card is "full"."""
        try:
            return str(self.deps.config().get(CARD_KEY) or "").strip().lower() != "full"
        except Exception:  # a Config read that fails keeps the short card
            return True

    def _untrusted_apply(self, row: JobRow, body: list[str]) -> bool:
        """F27-03 (7 Dec, Full test 2 C-05): Serco led /pending as Apply high while its Why
        said "not screened (the AI gave no table)": screened on 5 Nov, before a description
        with fewer than 2 requirements became Needs review (20 Nov). Such a row is set to
        Needs review here, with a note, and the next card is shown. True when it was."""
        if not str(row.screen_verdict or "").startswith("Apply"):
            return False
        if not any(b.startswith(SECTION_PREFIX) for b in body) or match_rows(body):
            return False
        assert self.repo is not None
        if self.deps.write:
            try:
                self.repo.update(row.page_id, {"Screen verdict": "Needs review"})
                self.repo.append_body(row.page_id, [
                    f"Screening check ({self.today().isoformat()}): the screening has no "
                    f"requirement table, so its {row.screen_verdict} is not trusted: Needs "
                    "review. /screen with the job's link screens it again."])
            except http.HttpError as exc:
                log.warning("could not mark %s Needs review: %s", row.page_id, exc)
        log.info("%s: %s without a requirement table, now Needs review", row.page_id,
                 row.screen_verdict)
        return True

    def card(self, row: JobRow, index: int, total: int, buttons: bool = True,
             full: bool | None = None, body: list[str] | None = None) -> Reply:
        """A job's /pending card. Short (S11, 23 Nov, your ask): verdict, company and role,
        place, the top 3 gaps and one Why line, the rest behind More; `full`: every line."""
        assert self.repo is not None
        if full is None:
            full = not self.short_cards()
        if body is None:
            body = self.repo.read_body(row.page_id)
        self.open_card = (row.page_id, self.now())
        if not full:
            return self._short_card(row, index, total, body, buttons)
        counts = match_counts(body)
        posted = row.posted_date.isoformat() if row.posted_date else "unknown"
        if fresh(row, self.today()):
            posted += " 🆕"
        age = old_job_age(row, self.today())
        if age is not None:
            posted += f" ({age} days ago)"
        place = ", ".join(p for p in (row.city, row.country) if p) or "unknown place"
        lines = [
            f"[{index + 1}/{total}] {row.screen_verdict}",
            f"{row.company}, {plain_role(row.role, row.company)}",
            f"{place} | {row.board or 'unknown board'} | posted {posted} | "
            f"ghost {row.ghost_risk or 'Unknown'}",
            f"Contract {row.contract_type or 'Unknown'} | Sponsorship "
            f"{row.sponsorship or 'Not mentioned'} | Visa: {', '.join(row.visa_flags) or 'none'}",
            *self.match_lines(row, body, counts),
        ]
        lines += language_line(body)
        lines += self._salary_line(row)
        lines.append(self.way_of(row.page_id, row.url, row.company,
                             postings=row.posting_ids or "").line())  # APPLY-25
        permits = self.irish_permits(row)
        if permits:
            lines.append(f"Irish permits: {permits[1]} issued to {permits[0]} (DETE list)")
        if row.url:
            lines.append(short_link(row.url) or row.url)
        keys = []
        if buttons:
            pid = short_id(row.page_id)
            keys = [("Approve", f"ap:{pid}"), ("Skip", f"sk:{pid}"), ("Next", f"nx:{index + 1}")]
            if self.chosen_country():
                keys.append(("Change country", "pc:menu"))
        return Reply("\n".join(lines), keys)

    def _salary_line(self, row: JobRow) -> list[str]:
        """SCREEN-22: the posted salary against the visa minimum, also for a job screened before."""
        from jobengine.screen.visa import salary_warning

        line = salary_warning(self.s, row.country, row.salary)
        return [f"\u26a0\ufe0f {line}"] if line else []

    def _short_card(self, row: JobRow, index: int, total: int, body: list[str],
                    buttons: bool) -> Reply:
        place = ", ".join(p for p in (row.city, row.country) if p) or "unknown place"
        if fresh(row, self.today()):
            place += " · 🆕"
        age = old_job_age(row, self.today())
        if age is not None:
            place += f" · posted {age} days ago"
        _jd, kind = description(body)
        counts = match_counts(body)
        adzuna = adzuna_only(row, kind)
        if only_introduction(body) and not row.gaps:  # SCREEN-20: not "Gaps: none"
            match = [f"Why: {FEW_REQUIREMENTS_NOTE}"]
        elif kind != "full" and not any(counts.values()) and not row.gaps:
            match = ["Why: only a snippet of the description was found; open the link, or "
                     "/jd <link> to screen it fully."]
        else:
            match = [gaps_line(row, body), why_line(row, body, self.irish_permits(row))]
        from jobengine.screen.autopilot import ghost_note

        ghost = ["\u26a0\ufe0f Not on the company's own job list when checked (likely a ghost "
                 "job): the autopilot leaves it to you."] if ghost_note(body) else []
        lines = [f"[{index + 1}/{total}] {row.screen_verdict}",
                 f"{row.company}, {plain_role(row.role, row.company)}", f"📍 {place}", *match,
                 *language_line(body), *self._salary_line(row),
                 self.way_of(row.page_id, row.url, row.company,
                             postings=row.posting_ids or "").line(),  # APPLY-25
                 *([ADZUNA_ONLY] if adzuna else []), *ghost]
        if row.url:
            lines.append(short_link(row.url) or row.url)
        keys = []
        if buttons:
            pid = short_id(row.page_id)
            keys = [("Approve", f"ap:{pid}"), ("Skip", f"sk:{pid}"),
                    ("More", f"mo:{index}:{pid}"), ("Next", f"nx:{index + 1}")]
            if self.chosen_country():
                keys.append(("Change country", "pc:menu"))
        return Reply("\n".join(lines), keys)

    def more_tap(self, arg: str) -> list[Reply]:
        """More under a short /pending card: the full card of that job (S11)."""
        assert self.repo is not None
        number, _, pid = arg.partition(":")
        listed = self._fresh_list()
        rows = self.in_country(self.scoped(listed.rows if listed else self.all_ranked()))
        for i, row in enumerate(rows):
            if short_id(row.page_id) == pid:
                return [self.card(row, i, len(rows), full=True)]
        values = self.repo.get_values(pid)
        if not values:
            return [Reply("That job is no longer waiting in /pending.")]
        index = int(number) if number.isdigit() else 0
        return [self.card(job_row(pid, values), index, max(len(rows), index + 1), full=True)]

    def waiting_line(self) -> str | None:
        assert self.repo is not None
        rows = waiting_for_jd(self.repo, self.state)
        if not rows:
            return None
        need = "jobs need" if len(rows) > 1 else "job needs"
        # LOG-03: all days, and how many of them /jd lists (posted in the last JD_DAYS days).
        recent = sum(1 for r in rows if jd_recent(r, self.today()))
        return (f"{len(rows)} {need} the JD, all days ({_by_board(rows)}); {recent} of the last "
                f"{JD_DAYS} days: /jd")

    def _fresh_list(self) -> _Listed | None:
        """The list of the card before, or None when there is none or it is too old."""
        if self._listed and self.now().timestamp() - self._listed.stamp <= LIST_TTL_SECONDS:
            return self._listed
        return None

    def next_card(self, index: int) -> list[Reply]:
        """Next (PENDING-01): the list of the card before, not read again. Only the job to
        show is looked up: one approved, skipped or expired meanwhile is passed over."""
        assert self.repo is not None
        listed = self._fresh_list()
        for _ in range(MAX_UNTRUSTED):
            rows = self.in_country(self.scoped(listed.rows)) if listed else []
            if listed is None or not rows:
                break
            at = listed.rows.index(rows[index % len(rows)])
            page_id = listed.rows[at].page_id
            values = self.repo.get_values(page_id)
            if values and values.get("Status") == "Screened" \
                    and values.get("Screen verdict") in REVIEW_VERDICTS:
                listed.rows[at] = job_row(page_id, values)
                return self.pending(index, listed=listed)
            del listed.rows[at]
        return self.pending(index)

    def pending(self, index: int = 0, rows: list[JobRow] | None = None,
                listed: _Listed | None = None) -> list[Reply]:
        """The card at `index`. `rows` reuses a ranking already read (a button tap), `listed`
        the whole list of the card before (Next)."""
        if self.repo is None:
            return [Reply(NO_TARGET)]
        if listed is None:
            everything, waiting = self.all_ranked(), self.waiting_line()
            mine = self.in_country(self.scoped(everything))
            if rows is not None:  # a job just handled can still be in Notion's answer
                kept = {r.page_id for r in rows}
                gone = {r.page_id for r in mine} - kept
                everything = [r for r in everything if r.page_id not in gone]
            else:
                rows = mine
            short = self.short_cards()
            self._listed = _Listed(self.now().timestamp(), list(everything), waiting, short)
        else:
            everything, waiting, short = listed.rows, listed.waiting, listed.short
            rows = self.in_country(self.scoped(everything))
        country = self.chosen_country()
        scope = self.chosen_scope()
        if not rows:
            more = self.scope_buttons(everything)
            if country and more:  # 12 Nov: the country's older jobs, one tap away
                text = (f"No more jobs for {country_label(country)} "
                        f"{pending_scope_text(scope)}. Older jobs there:")
                return [Reply("\n".join(t for t in (text, waiting) if t),
                              more + [("Change country", "pc:menu")])]
            others = [r for r in everything if (r.country or REMOTE_EU) != country]
            if country and others:
                return [self.country_menu(text=f"No more jobs for {country_label(country)}. "
                                               "Pick the next country:")]
            older = " Older jobs wait:" if more else ""
            text = (f"No more jobs {pending_scope_text(scope)}.{older}"
                    if scope != "all" else "Nothing to review right now.")
            return [Reply("\n".join(t for t in (text, waiting) if t), more)]
        index = index % len(rows)
        body: list[str] | None = None
        for _ in range(MAX_UNTRUSTED):  # F27-03: an old Apply verdict without the AI's table
            body = self.repo.read_body(rows[index].page_id)
            if not self._untrusted_apply(rows[index], body):
                break
            aside = rows[index].page_id
            rows = [r for r in rows if r.page_id != aside]
            if self._listed:  # Next must not show it: it is ranked again on the next read
                self._listed.rows = [r for r in self._listed.rows if r.page_id != aside]
            if not rows:
                return [Reply("Nothing to review right now.")]
            index %= len(rows)
            body = None
        reply = self.card(rows[index], index, len(rows), full=not short, body=body)
        if scope != "all" or country:  # 5-01 (11 Nov), 12 Nov: the other days, one tap away
            reply.buttons += self.scope_buttons(everything)
        if waiting:
            reply.text += f"\n\n{waiting}"
        return [reply]

    def tap(self, data: str) -> list[Reply]:
        """A button press: ap:<id>, sk:<id> or nx:<index>."""
        if data.startswith("bp:"):  # REMIND-01: Paid / renewed (needs no jobs table)
            return self.bill_paid(data)
        if data.startswith("pw:"):  # APPLY-28 C: a group of /pending
            return self.pending_command(data.removeprefix("pw:"))
        if data.startswith("qa:"):  # APPLY-24: a quick answer (needs no jobs table)
            return self.quick_tap(data.removeprefix("qa:"))
        if self.repo is None:
            return [Reply(NO_TARGET)]
        action, _, arg = data.partition(":")
        if action == "nx":
            return self.next_card(int(arg) if arg.isdigit() else 0)
        if action == "mo" and arg:  # More under a short /pending card (S11)
            return self.more_tap(arg)
        if action == "pc" and arg:  # a country button of /pending
            if arg == "menu":
                return [self.country_menu()]
            self.choose_country(None if arg == "all" else arg)
            return self.pending(0)
        if action == "ps" and arg in SCOPE_BUTTONS:  # Today, Last 3 days, Everything (/pending)
            if self.chosen_country():  # 12 Nov: inside a country the day changes, not the country
                self.choose_country(self.chosen_country(), arg)
                return self.pending(0)
            return self.scope_start(arg)
        if action in ("ra", "ro", "rb", "cl", "rq", "ia", "na", "nr", "fg", "fc", "gp", "gt", "gr",
                      "gx", "mk") and arg:
            return self.resume_tap(action, arg)
        if action in ("rc", "lk", "rd") and arg:
            return self.track_tap(action, data)
        if action in ("sa", "sr", "sc", "sx") and arg:
            return self.strategy_tap(action, arg)
        if action in ("ym", "yn") and arg:  # the draft answer under a reply ping
            return self.answer_tap(action, arg)
        if action == "oc" and arg:
            return self.outreach_tap(arg)
        if action == "ln" and arg:  # "LinkedIn notes" under the contacts
            return self.linkedin_notes(arg)
        if action in ("en", "nj", "sz", "dd") and arg:  # the apply nudge's buttons (H7)
            return self.nudge_tap(action, arg)
        if action == "jl" and arg:  # FETCH-21: which waiting job a /jd company link is
            return self.jd_link_tap(arg)
        if action == "aa" and arg:  # /add of a job screening skipped: "Build the resume anyway"
            return self.add_anyway(arg)
        if action == "lp" and arg in ("yes", "no"):  # "Is your laptop on?" (auto-apply queue)
            return self.laptop_tap(arg)
        if action in ("fo", "fw") and arg:  # under a dry run: Answers OK, Something is wrong
            return self.dryrun_tap(action, arg)
        if action in ("sf", "sw") and arg:  # the spot check's buttons (H5)
            return self.spot_tap(action, arg)
        if action in ("dc", "dn") and arg:  # /newcompanies: Add, Not interested
            return self.newcompany_tap(action, arg)
        if action == "da" and arg == "all":  # /newcompanies: Add all (5 Nov)
            return self.newcompanies_add_all()
        if action == "ua" and arg == "last":  # Undo all under Add all
            return self.newcompanies_undo_all()
        if action == "ai" and arg == "on":  # "Allow AI" under the month's cap message (I6)
            return self.ai_allow()
        if action == "tu" and arg:  # "Undo" under a company /add put in Target Companies
            return self.add_undo(arg)
        if action == "rf" and arg:  # "Referral asks": your LinkedIn connections there
            return self.referral_tap(arg)
        if action == "rk" and arg:  # "I sent them" under the referral asks (LOG-02)
            return self.referral_sent_tap(arg)
        if action == "rm" and arg:  # "Mail them": the referral ask to connections by mail
            return self.referral_mail_tap(arg)
        if action == "rl" and arg:  # "Location and email": Prospeo for those connections
            return self.connection_lookup_tap(arg)
        if action == "dm" and arg:  # a domain button under the domain question
            return self.domain_tap(arg)
        if action == "fr" and arg:  # a reason button under /fetchreport
            return self.fetchreport_command(arg)
        if action == "li" and arg:  # the queue of jobs without a description (/jd)
            return self.linkedin_tap(arg)
        if action == "jb":  # a board button under /jd
            return self.jd_board_tap(arg)
        if action == "jd":  # "No description (N)" under /pending: the /jd boards
            return self.jd_menu()
        if action == "gs" and arg:  # a skill button under /gaps
            return self.skill_tap(arg)
        if action == "fx" and arg:  # "Go" under /fetchcontacts
            return self.fetch_contacts_tap(arg)
        if action == "ct" and arg:  # "Find contacts" (older messages; /contacts does the same)
            from jobengine.resume.builder import notion_id

            return self.outreach_or_apply_only(notion_id(arg))
        if action == "dr" and arg:  # "Write Gmail drafts" under the contacts found
            if self.mail is None:
                return [Reply("Gmail drafts are not available in this bot.")]
            from jobengine.resume.builder import notion_id

            job_id = notion_id(arg)
            if self.sending():
                self.say(Reply("Writing, checking and sending the mails..."))
            else:
                self.say(Reply("Writing Gmail drafts (never sent)..."))
            return self.drafts(job_id)
        if action not in ("ap", "sk", "ab", "xe") or not arg:
            return [Reply("That button is no longer valid. Send /pending.")]
        before = self.ranked()
        position = next((i for i, r in enumerate(before) if same_page(r.page_id, arg)), 0)
        listed = next((r for r in before if same_page(r.page_id, arg)), None)
        rest = [r for r in before if r is not listed]
        if action == "sk" and listed is not None:
            # Still in the review list, so still Screened: skip without reading the page again.
            job = f"{listed.company}, {listed.role}"
            self.repo.update(listed.page_id, {"Status": "Declined"})
            return [Reply(f"Skipped: {job}"), *self.pending(position, rest)]
        values = self.repo.get_values(arg)
        status = (values or {}).get("Status")
        if action == "ap" and self.resume and status in resume_builder.BUILDABLE_STATUSES:
            # A second Approve tap: show the latest preview instead of building again.
            return self.after_build(self.on_job_approved(arg, values or {}), position)
        if not values or status != "Screened":
            return [Reply("Already handled"), *self.pending(position)]
        page_id = next((r.page_id for r in before if same_page(r.page_id, arg)), arg)
        job = f"{values.get('Company')}, {values.get('Role')}"
        if action == "xe":  # "Skip as expired" under the closed-posting warning
            # Phase 23 3-01 (8 Nov): Skip reason and Last activity date stayed empty.
            self.repo.update(page_id, {"Status": "Expired", "Skip reason": "Expired",
                                       "Last activity date": self.today()})
            from jobengine.sweep import reopen

            reopen.note_expired_by_you(self.state, page_id, self.today())  # stays (FETCH-40)
            return [Reply(f"Marked expired: {job}"), *self.pending(position, rest)]
        if action == "ap":
            from jobengine.apply import link

            closed = link.closed_reason(values.get("URL") or "", self.get_page, self.today())
            if closed:  # Phase 6: no resume for a posting that is gone, unless you say so
                pid = short_id(page_id)
                return [Reply(f"\u26A0\uFE0F {job}: the posting looks closed ({closed}).\n"
                              f"{values.get('URL')}\nBuild the resume anyway?",
                              [("Build anyway", f"ab:{pid}"),
                               ("Skip as expired", f"xe:{pid}")])]
        if action in ("ap", "ab"):
            self.repo.update(page_id, {"Status": "Approved"})
            self.say(Reply(APPROVED_TEXT.format(job=job)))
            self.look_for_form(page_id, values)
            hint = self.referral_hint(page_id, values)
            if hint:  # S7: ask a connection for a referral before you apply
                self.say(Reply(hint[0], [hint[1]]))
            return self.after_build(self.on_job_approved(page_id, values), position, rest)
        self.repo.update(page_id, {"Status": "Declined"})
        return [Reply(f"Skipped: {job}"), *self.pending(position, rest)]

    def after_build(self, replies: list[Reply], position: int = 0,
                    rest: list[JobRow] | None = None) -> list[Reply]:
        """One job at a time: while its resume waits for you (Approve resume or Rebuild) and
        then for I applied or Not applying, the next job is not shown. A build that failed
        waits too (Try again or Not applying); only a job with no resume to build at all
        lets the next job come at once."""
        if self.resume is None or not any(r.document or waits_for_you(r) for r in replies):
            return [*replies, *self.pending(position, rest)]
        if not any(r.document for r in replies):
            return replies  # a failed build: its buttons say what comes next
        return [*replies, Reply(ONE_AT_A_TIME)]

    # ------------------------------------------------------------ resumes (Module 04)

    def say(self, reply: Reply) -> None:
        if self.notify is not None:
            self.notify(reply)

    def on_job_approved(
        self, page_id: str, values: dict[str, Any], *, correction: str | None = None,
        force: bool = False, force_terms: list[str] | None = None, claude: bool = False,
    ) -> list[Reply]:
        """Build (or show) the resume for an approved job. `claude`: the "Rebuild with
        Claude" button (the resume model is Gemini)."""
        if self.resume is None:
            return [Reply(NO_RESUME)]
        who = " with Claude" if claude else ""
        self.say(Reply(f"Building resume for {values.get('Company')}{who}..."))
        deps = resume_builder.with_claude(self.resume) if claude else self.resume
        outcome = resume_builder.build_resume(
            deps, page_id, correction=correction, force=force, force_terms=force_terms,
            keywords=self.owned_job_keywords(page_id))
        if outcome.status == "correction_refused" and correction:
            # "Add anyway": list it in the skills section; you learn it before the interview.
            self.state.set(FORCE_KEY, {"job": page_id, "text": correction})
            return [Reply(outcome.message,
                          [("Add anyway (I'll learn it)", f"fc:{short_id(page_id)}")])]
        if outcome.status in ("failed", "correction_refused"):
            # The job is Approved but has no resume: keep it on screen until you decide.
            job = short_id(page_id)
            try:
                approved = resume_builder.has_approved_resume(self.resume, page_id)
            except Exception as exc:  # the hint is only words
                log.info("resume log not read: %s", exc)
                approved = False
            hint = REBUILD_FAILED_HINT if approved else BUILD_FAILED_HINT
            return [Reply(f"{outcome.message}\n{hint}",
                          [("Try again", f"rb:{job}"), ("Not applying", f"na:{job}")])]
        return [self.preview(outcome)]

    def preview(self, outcome: BuildOutcome) -> Reply:
        if not outcome.ok or outcome.pdf is None:
            return Reply(outcome.message)
        name = outcome.filename or "resume.pdf"
        buttons = [("Rebuild", f"rb:{short_id(outcome.job_id)}")]
        if outcome.log_id:
            log = outcome.log_id.replace("-", "")
            buttons = [("Approve resume", f"ra:{log}"), ("Rebuild", f"rq:{log}")]
        if outcome.model and not outcome.model.startswith("claude-"):
            # DeepSeek or Gemini wrote it: one tap gets the same job written by Claude.
            buttons.append(("Rebuild with Claude", f"cl:{short_id(outcome.job_id)}"))
        plan = outcome.plan
        forced = {f.casefold() for f in (plan.forced_skills if plan else [])}
        gaps = [g for g in (plan.gaps_reported if plan else []) if g.casefold() not in forced]
        if len(gaps) > 1:  # FR-1 (P9-20): pick several, one rebuild
            buttons.append(("Add skills", f"gp:{short_id(outcome.job_id)}"))
        for gap in gaps[:MAX_GAP_BUTTONS if len(gaps) == 1 else 0]:
            data = f"fg:{short_id(outcome.job_id)}:{gap}"
            if len(data.encode()) <= 64:  # Telegram's limit for button data
                buttons.append((f"Add {gap}", data))
        text = outcome.caption or ""
        line, left = self.resume_match(outcome)
        if left:  # #13: one tap adds the job's keywords you have that the resume leaves out
            terms = left[:MAX_MISSING_TERMS]
            self.state.set(MISSING_KEY, {"job": outcome.job_id, "terms": terms})
            buttons.append((f"Add {len(terms)} keyword{'s' if len(terms) > 1 else ''}",
                            f"mk:{short_id(outcome.job_id)}"))
        # S8: the ATS check first (it may warn), then the keywords you have it leaves out.
        weaker = self.weaker_version(outcome)
        if weaker is not None:  # RESUME-15: right after Approve resume
            buttons.insert(1, weaker[1])
        extra = [x for x in (weaker[0] if weaker else None, self.resume_ats(outcome), line) if x]
        if extra:
            text = resume_builder.with_lines(text, extra)
        return Reply(text, buttons, document=(name, outcome.pdf))

    def _pick_gaps(self, values: dict[str, Any]) -> list[str]:
        """The job's gaps that are skill names (not sentences) and not yours yet."""
        ref = self.reference()
        gaps = clean_gaps(split_gaps(values.get("Gaps")))
        return [g for g in gaps
                if len(g.split()) <= MAX_SKILL_WORDS and not owned_gap(ref, g)][:MAX_PICK]

    def _picker(self, pick: dict[str, Any], edit: bool) -> Reply:
        job = short_id(str(pick["job"]))
        picked = set(pick.get("picked") or [])
        buttons = [(f"{'☑' if i in picked else '☐'} {gap}", f"gt:{job}:{i}")
                   for i, gap in enumerate(pick["gaps"])]
        if picked:
            buttons.append((f"Rebuild with {len(picked)} skill{'s' if len(picked) > 1 else ''}",
                            f"gr:{job}"))
        buttons.append(("Cancel", f"gx:{job}"))
        names = [pick["gaps"][i] for i in sorted(picked)]
        text = ("Tap the skills you really have (each tap ticks or unticks one), then Rebuild: "
                "one new resume with all of them, and they are added to Skills Inventory as "
                "Hands-on (your choice of 23 Oct)."
                + (f"\nPicked: {', '.join(names)}" if names else ""))
        return Reply(text, buttons, edit=edit, column=True)

    def gap_pick_tap(self, action: str, arg: str) -> list[Reply]:
        """FR-1 (Phase 9 P9-20): "Add skills" under a preview lists the job's gaps; you tick
        several and one rebuild adds them all (and saves them as Hands-on skills)."""
        from jobengine.resume.builder import notion_id

        job_arg, _, index = arg.partition(":")
        job_id = notion_id(job_arg)
        if action == "gp":
            values = (self.repo.get_values(job_id) if self.repo else None) or {}
            gaps = self._pick_gaps(values)
            if not gaps:
                return [Reply("No missing skill to pick for this job (the gaps are sentences, "
                              "or already your skills).")]
            pick = {"job": job_id, "gaps": gaps, "picked": []}
            self.state.set(PICK_KEY, pick)
            return [self._picker(pick, edit=False)]
        pick = self.state.get(PICK_KEY) or {}
        if not pick.get("gaps") or not same_page(str(pick.get("job")), job_id):
            return [Reply("That list is no longer open. Tap Add skills under the preview again.")]
        if action == "gx":
            self.state.delete(PICK_KEY)
            return [Reply("Nothing added.", edit=True)]
        if action == "gt":
            picked = set(pick.get("picked") or [])
            if index.isdigit() and int(index) < len(pick["gaps"]):
                picked ^= {int(index)}
            pick["picked"] = sorted(picked)
            self.state.set(PICK_KEY, pick)
            return [self._picker(pick, edit=True)]
        terms = [pick["gaps"][i] for i in pick.get("picked") or [] if i < len(pick["gaps"])]
        if not terms:
            return [self._picker(pick, edit=True)]
        self.state.delete(PICK_KEY)
        saved, failed = [], []
        if self.add_skill is not None:
            ref = self.reference()
            for term in terms:
                known = ref.lookup(term)
                if known is not None and known.kind != SIMILAR:
                    continue
                try:
                    self.add_skill(term, "Hands-on",
                                   f"Added from a resume preview on {self.today().isoformat()}.")
                    saved.append(term)
                except http.HttpError as exc:
                    failed.append(f"{term} ({exc})")
            self._reference = None
        note = f"Rebuilding with {', '.join(terms)}."
        if saved:
            note += f" Added to Skills Inventory as Hands-on: {', '.join(saved)}."
        if failed:
            note += f" Not added to Skills Inventory: {'; '.join(failed)}."
        values = (self.repo.get_values(job_id) if self.repo else None) or {}
        rebuilt = self.on_job_approved(job_id, values,
                                       correction=f"add {', '.join(terms)} to the skills",
                                       force=True, force_terms=terms)
        return [Reply(note, edit=True), *rebuilt]

    def owned_job_keywords(self, job_id: str) -> list[str]:
        """ATS-01: the job's keywords you have (Skills Inventory names), for the first build,
        so the resume reaches the ATS target without "Add keywords". [] when unknown."""
        if self.repo is None:
            return []
        try:
            jd, _kind = description(self.repo.read_body(job_id))
            if not jd:
                return []
            keywords = self.ranker().keywords(jd)
            have = self.inventory_terms(keywords.have)
            # ATS-02: the job's words for Term Map rows you ticked "Use the job's word"
            words = [w for w in self.reference().job_word_terms(jd) if w not in have]
            # ATS-03: the job's words for a kind of skill yours are ("Container orchestration")
            kinds = [w for w in self.reference().kind_words([*keywords.have, *keywords.missing])
                     if w not in have and w not in words]
            return [*have, *words, *kinds]
        except Exception as exc:  # the build goes on without them
            log.info("job keywords not read for %s: %s", job_id, exc)
            return []

    def resume_cover_line(self, outcome: BuildOutcome) -> str | None:
        """Feature 11: how many of the job's keywords you have the final resume shows."""
        return self.resume_match(outcome)[0]

    def resume_ats(self, outcome: BuildOutcome) -> str | None:
        """S8 (23 Nov): the ATS check line of a built resume (all the job's key skills, not
        only yours), with the warning below Config resume.ats_min (default 60%)."""
        if self.repo is None or not outcome.pdf:
            return None
        jd, _kind = description(self.repo.read_body(outcome.job_id))
        if not jd:
            return None
        words = self.ranker().keywords(jd)
        try:
            minimum = int(str(self.deps.config().get(ATS_MIN_KEY) or cover.ATS_MIN).strip())
        except ValueError:
            minimum = cover.ATS_MIN
        yours = [*self.inventory_terms(words.have), *self.reference().job_word_terms(jd),
                 *self.reference().kind_words([*words.have, *words.missing])]
        return cover.ats_line([*words.have, *words.missing], cover.pdf_text(outcome.pdf),
                              minimum, yours=yours,
                              unticked=self.reference().unticked_words(words.missing
                                                                       + words.have))

    def weaker_version(self, outcome: BuildOutcome) -> tuple[str, tuple[str, str]] | None:
        """RESUME-15 (30 Dec, Kaizo: 87% to 67% after a plain Rebuild): this version names fewer
        of the job's tools than an earlier one: (the line that says so, the button that
        brings the earlier one back). None when it is as good. Never stops the card."""
        if self.repo is None or self.resume is None or not outcome.pdf or not outcome.log_id:
            return None
        try:
            jd, _kind = description(self.repo.read_body(outcome.job_id))
            words = self.ranker().keywords(jd) if jd else None
            if words is None:
                return None
            terms = [*words.have, *words.missing]
            mine = cover.named_terms(terms, cover.pdf_text(outcome.pdf))
            kept = dict((self.state.get(VERSIONS_KEY) or {}).get("items") or {})
            older = [(pid, n) for pid, n in resume_builder.versions(self.resume, outcome.job_id)
                     if n < (outcome.revision or 0)]
            best: tuple[str, int, list[str]] | None = None
            for pid, number in older:
                names = kept.get(resume_builder.hex_id(pid))
                if names is None and pid == older[-1][0]:  # from before this rule: read once
                    names = cover.named_terms(terms, cover.pdf_text(
                        resume_builder.version_pdf(self.resume, outcome.job_id, pid)))
                    kept[resume_builder.hex_id(pid)] = names
                if names and (best is None or len(names) >= len(best[2])):
                    best = (pid, number, names)
            kept[resume_builder.hex_id(outcome.log_id)] = mine
            self.state.set(VERSIONS_KEY, {"items": dict(list(kept.items())[-MAX_VERSIONS:])})
        except Exception:  # the card comes without this line
            log.exception("the earlier versions of a resume were not compared")
            return None
        if best is None or len(best[2]) <= len(mine):
            return None
        pid, number, names = best
        lost = [t for t in names if t not in mine]
        more = f" and {len(lost) - 6} more" if len(lost) > 6 else ""
        return (f"\u26a0\ufe0f Weaker than version {number}: that one names {len(names)} of the "
                f"job's tools, this one {len(mine)} (not on it: {', '.join(lost[:6])}{more}).",
                (f"Back to version {number}", f"ro:{resume_builder.hex_id(pid)}"))

    def resume_match(self, outcome: BuildOutcome) -> tuple[str | None, list[str]]:
        """(the match line, the job's keywords you have that the resume leaves out). Only
        skills in your Skills Inventory count (sweep/rank.py `have`), never one you lack."""
        if self.repo is None or not outcome.pdf:
            return None, []
        jd, _kind = description(self.repo.read_body(outcome.job_id))
        if not jd:
            return None, []
        terms = self.inventory_terms(self.ranker().keywords(jd).have)
        resume_text = cover.pdf_text(outcome.pdf)
        left: list[str] = []
        if terms and resume_text:
            shown, left = cover.cover(terms, resume_text)
            day_ledger.add_match(len(shown), len(terms))
        return cover.cover_line(terms, resume_text), left

    def inventory_terms(self, terms: Iterable[str]) -> list[str]:
        """The job keywords that are skills of yours, by their Skills Inventory name. Phase 23
        4-03 (8 Nov): a Term Map word ("Go" -> "scripting and automation", "Flux", "Rancher",
        "ELK", "Loki") names a tool you do not have; it went into the resume as a skill."""
        have = self.reference()
        out: list[str] = []
        for term in terms:
            backing = have.lookup(term)
            if backing is not None and backing.kind == "skill":
                name = backing.name or term
                if name not in out:
                    out.append(name)
        return out

    def missing_keywords_tap(self, arg: str) -> list[Reply]:
        """#13: "Add N keywords" under a preview rebuilds the resume with them."""
        from jobengine.resume.builder import notion_id

        job_id = notion_id(arg)
        ask = self.state.get(MISSING_KEY) or {}
        terms = [str(t) for t in ask.get("terms") or []]
        if not terms or not same_page(str(ask.get("job")), job_id):
            return [Reply("That list is no longer open: the newest preview has the button.")]
        # Still yours, by the name in your Skills Inventory ("CloudFormation", not the job
        # keyword "cloudformation", Phase 19 A-03); never a Term Map word (Phase 23 4-03).
        terms = self.inventory_terms(terms)
        self.state.delete(MISSING_KEY)
        if not terms:
            return [Reply("None of those keywords is in your Skills Inventory now.")]
        values = (self.repo.get_values(job_id) if self.repo else None) or {}
        rebuilt = self.on_job_approved(job_id, values,
                                       correction=f"show {', '.join(terms)} in the resume",
                                       force=True, force_terms=terms)
        return [Reply(f"Rebuilding with {', '.join(terms)} (all in your Skills Inventory)."),
                *rebuilt]

    def resume_tap(self, action: str, arg: str) -> list[Reply]:
        if self.resume is None:
            return [Reply(NO_RESUME)]
        if action in ("rb", "cl"):
            self.state.delete(REBUILD_KEY)
            values = (self.repo.get_values(arg) if self.repo else None) or {}
            return self.on_job_approved(arg, values, force=True, claude=action == "cl")
        if action == "mk":  # #13: the job's keywords you have, left out of the resume
            return self.missing_keywords_tap(arg)
        if action in ("gp", "gt", "gr", "gx"):  # FR-1: pick several gaps, rebuild once
            return self.gap_pick_tap(action, arg)
        if action == "fg":  # "Add <gap>" under a preview
            job_id, _, term = arg.partition(":")
            values = (self.repo.get_values(job_id) if self.repo else None) or {}
            return self.on_job_approved(job_id, values, correction=f"add {term} to the skills",
                                        force=True, force_terms=[term])
        if action == "fc":  # "Add anyway" under a refused instruction
            ask = self.state.get(FORCE_KEY) or {}
            if not ask.get("text") or not same_page(str(ask.get("job")), arg):
                return [Reply("That request is no longer open. Send the instruction again.")]
            self.state.delete(FORCE_KEY)
            values = (self.repo.get_values(arg) if self.repo else None) or {}
            terms = requested_terms(ask["text"], values.get("Gaps"))
            return self.on_job_approved(arg, values, correction=ask["text"], force=True,
                                        force_terms=terms)
        if action == "rq":
            # Ask what to change: a reply to this message (it carries the Ref) is a correction.
            job_id = resume_builder.job_for_log(self.resume, arg)
            if not job_id:
                return [Reply("That resume preview is no longer in Resume Log.")]
            # The next plain message (within 30 minutes) is the correction; a reply works too.
            self.state.set(REBUILD_KEY, {"log": arg, "at": self.now().isoformat()})
            return [Reply(REBUILD_ASK.format(ref=resume_builder.short_ref(arg)),
                          [("Rebuild as it is", f"rb:{short_id(job_id)}")])]
        if action == "ia":
            done = resume_builder.mark_applied(self.resume, arg)
            added = self.add_applied_companies([arg]) if done.startswith("Marked as applied") \
                else []
            if self.nudge_on():
                return [Reply(done), *added, *self.nudge_applied()]
            return [Reply(done), *added, *self.next_job()]
        if action == "na":  # "Not applying": why?
            return [Reply(NOT_APPLYING_ASK, [(label, f"nr:{arg}:{code}")
                                             for code, (label, _) in NOT_APPLYING.items()])]
        if action == "nr":
            job_id, _, code = arg.partition(":")
            reason = self.not_applying(job_id, code)
            if self.nudge_on():
                return [Reply(reason), *self.nudge_card()]
            return [Reply(reason), *self.next_job()]
        if action == "ro":  # RESUME-15: its own card and PDF, so Approve keeps the right file
            try:
                job_id, number = resume_builder.bring_back(self.resume, arg)
                latest = resume_builder.preview_existing(self.resume, job_id)
            except (resume_builder.PlanError, resume_builder.MasterError,
                    resume_builder.SectionError, resume_builder.RenderError) as exc:
                return [Reply(f"That version could not be brought back: {exc}")]
            if latest is None:
                return [Reply("That resume is no longer in Resume Log.")]
            return [Reply(f"Version {number} is back, as version {latest.revision}. Check it and "
                          "tap Approve resume."), self.preview(latest)]
        result = resume_builder.finalise(self.resume, arg)
        if result.status == "newer":
            latest = [self.preview(result.latest)] if result.latest else []
            return [Reply(result.message), *latest]
        if result.status == "approved" and result.job_id and result.already:
            # A second tap (Phase 13 B-03): the Apply pack and drafts are not made again.
            job = short_id(result.job_id)
            return [Reply("Already approved: the Apply pack and the link are above.",
                          [("I applied", f"ia:{job}"), ("Not applying", f"na:{job}")])]
        if result.status == "approved" and result.job_id:
            self._keep_telegram_copy(arg, result.file)
            # Nothing runs by itself: the next steps are buttons.
            job = short_id(result.job_id)
            buttons = [("I applied", f"ia:{job}"), ("Not applying", f"na:{job}")]
            log.info("approve resume: finding the apply link for %s", result.job_id)
            text = self.apply_link_text(result.job_id, result.job_url, result.message)
            log.info("approve resume: writing the apply pack for %s", result.job_id)
            text += ("\nWhen you are done, tap I applied (or Not applying): then the next job "
                     "comes.")
            if self.contacts is not None and self.mail is not None:
                text += f"\n{FETCH_HINT}"
            return [*self.apply_pack(result.job_id, result.pdf),
                    *self._yours_now(result), Reply(text, buttons)]
        return [Reply(result.message)]

    def _yours_now(self, result: Any) -> list[Reply]:
        """APPLY-25: after Approve resume, who fills the form. An Assisted or By hand job
        comes at once with its link and the PDF; the words for quick answers are named."""
        values = (self.repo.get_values(result.job_id) if self.repo is not None else None) or {}
        self.look_for_form(result.job_id, values)  # APPLY-28 A: when it has no mark yet
        values = (self.repo.get_values(result.job_id) if self.repo is not None else None) or {}
        way = self.way_of(result.job_id, values.get("URL"), values.get("Company") or "",
                          postings=str(values.get("Posting IDs") or ""))
        if way.bot_tries:
            return []  # the queue fills it; what it cannot fill comes as Apply by hand
        what = ("log in, let the autofill bookmark fill it, check it and submit"
                if way.way == form_finder.ASSISTED else "open the link and apply")
        text = (f"{way.line()}. This one is yours: {what}.\n{values.get('URL') or 'No link'}\n"
                "Quick answers: /copy, or send a word such as address or salary.")
        document = None
        if result.pdf:
            name = str(result.file or "").splitlines()[0].rsplit("/", 1)[-1] if result.file \
                else ""
            document = (name if name.endswith(".pdf") else "resume.pdf", result.pdf)
        return [Reply(text[:1000], document=document)]

    def _keep_telegram_copy(self, log_ref: str, file_value: str | None) -> None:
        """P20 (5 Dec): an approved PDF saved in out/ is gone after a Cloud Run deploy or
        restart. The preview message you tapped Approve under holds the same PDF, so its
        Telegram file id goes on a second line of the Resume Log File; the drafts read it
        back from there when out/ has no copy (mail/drafter.resume_pdf)."""
        from jobengine.mail.drafter import DRY_PREFIX, TELEGRAM_FILE
        from jobengine.resume.builder import LOCAL_PREFIX, notion_id

        file_id = self.tap_file
        if (not file_id or not file_value or TELEGRAM_FILE in file_value
                or not file_value.startswith((DRY_PREFIX, LOCAL_PREFIX))
                or self.resume is None or self.resume.resume_log is None
                or not self.deps.write):
            return  # Drive keeps its own copy
        try:
            self.resume.resume_log.update(notion_id(log_ref),
                                          {"File": f"{file_value}\n{TELEGRAM_FILE}{file_id}"})
        except http.HttpError as exc:
            log.warning("could not note the Telegram copy of the resume: %s", exc)

    def apply_link_text(self, job_id: str, url: str | None, text: str) -> str:
        """An Adzuna link is swapped for the employer's own page (also on the job's URL, the
        Adzuna link noted on the page). When that fails, a way around Adzuna's region block."""
        from jobengine.apply import link

        if not url or not link.is_adzuna(url) or self.repo is None:
            return text
        found = link.resolve(url, self.get_page)
        values = self.repo.get_values(job_id) or {}
        if found.employer:
            if self.deps.write:
                try:
                    self.repo.update(job_id, {"URL": found.url})
                    self.repo.append_body(job_id, [f"Adzuna link: {url}"])
                except http.HttpError as exc:
                    log.warning("could not save the employer link on %s: %s", job_id, exc)
            return (text.replace(url, found.url) + "\n(The employer's own page. The Adzuna "
                    "link is kept on the Notion page.)")
        return text + "\n" + link.blocked_note(values.get("Company") or "",
                                               values.get("Role") or "",
                                               values.get("Country") or "")

    def next_job(self) -> list[Reply]:
        """After I applied or Not applying: the next job to review, if any."""
        if self.repo is None:
            return []
        return self.pending(0)

    def not_applying(self, job_id: str, code: str) -> str:
        """Not applying after the resume: Status Declined, the reason in Skip reason and a
        note on the page, so the job leaves every list."""
        from jobengine.resume.builder import notion_id

        if self.repo is None:
            return NO_TARGET
        job_id = notion_id(job_id)
        values = self.repo.get_values(job_id)
        if not values:
            return "That job is no longer in Job Opportunities."
        if values.get("Status") not in resume_builder.BUILDABLE_STATUSES:
            return f"Already handled (Status is {values.get('Status') or 'empty'})."
        label, reason = NOT_APPLYING.get(code, NOT_APPLYING["o"])
        self.repo.update(job_id, {"Status": "Declined", "Skip reason": reason,
                                  "Last activity date": self.today()})
        if self.deps.write:
            try:
                self.repo.append_body(job_id, [
                    f"Not applied ({self.today().isoformat()}): {label}"])
            except http.HttpError as exc:
                log.warning("could not note the reason on %s: %s", job_id, exc)
        return f"Marked as not applied: {values.get('Company')}, {values.get('Role')} ({label})."

    # ------------------------------------------------------------ Apply pack (PR 11)

    def expected_salary(self, config: Any, values: dict[str, Any]) -> tuple[str | None,
                                                                            str | None]:
        """(the amount, how it was found) for this job. Your saved /answer for the country wins;
        then apply/salary.py: the middle of a posted range, your Config figure, or the visa
        minimum."""
        from jobengine.apply import salary as salary_rules

        saved = answers.saved_salary(self.state, values.get("Country"))
        if saved:
            return saved, "your saved /answer"
        found = salary_rules.expected(self.s, config, values)
        open_ = salary_rules.why_open(found, self.s, values.get("Country"))
        if open_:
            return "you decide", open_.removeprefix("no answer yet: ")
        return (found.money.text(), found.how) if found is not None else (None, None)

    def apply_pack(self, job_id: str, resume_pdf: bytes | None = None) -> list[Reply]:
        """Ready answers for this job's portal form; also saved on the job's Notion page.
        With the approved resume PDF, a cover letter written from it follows (feature 4)."""
        from jobengine.apply import pack
        from jobengine.resume.builder import specific_details

        if self.repo is None:
            return []
        values = self.repo.get_values(job_id)
        if not values:
            return []
        body = self.repo.read_body(job_id)
        country = values.get("Country")
        config = self.deps.config()
        salary, salary_how = self.expected_salary(config, values)
        text = pack.build(self.s, config, values, specific_details(body),
                          self.today(), answers.pack_lines(self.state, country),
                          salary=salary, salary_how=salary_how,
                          interviews=answers.saved_interviews(self.state, country))
        letter = self.cover_letter(job_id, values, body, resume_pdf)
        if self.deps.write:
            try:
                self.repo.append_body(job_id, pack.blocks(text))
                if letter is not None and letter.text:
                    self.repo.append_body(job_id, pack.blocks(cover.block(letter)))
            except http.HttpError as exc:  # the answers still reach you in Telegram
                log.warning("could not save the apply pack on %s: %s", job_id, exc)
        text += tips_mod.lines("Tips for this application",
                               self.tips(tips_mod.APPLICATION, values.get("Country")))
        replies = [Reply(text[:MAX_TEXT])]
        if letter is not None:
            replies.append(Reply(cover.block(letter)[:MAX_TEXT]))
        why = pack.why_line(self.s, self.deps.config(), specific_details(body),
                            split_gaps(values.get("Gaps")))
        replies.append(Reply(autofill.message(self.s, self.deps.config(), self.state, values,
                                              letter=letter.text if letter else None, why=why)))
        return replies

    def autofill_command(self) -> list[Reply]:
        """/autofill: how to add the form autofill bookmark, then the bookmark (feature 9)."""
        texts = autofill.setup_text()
        return [*(Reply(text) for text in texts[:-1]),
                Reply(texts[-1], document=(autofill.SETUP_FILE, autofill.setup_page()))]

    def dryrun_command(self, args: str,
                       stop: Callable[[], None] | None = None) -> list[Reply]:
        """/dryrun <job> [form link]: fill the job's form in a browser, never submit (H8).
        LOG-01 (24 Nov): it says at once that it started, and `stop` (/end) stops it."""
        parts = args.split()
        if not parts:
            return [Reply("Send /dryrun <job URL or page id>, or /dryrun <job> <form link> when "
                          "the form is on another page. It fills the form and never submits.")]
        return self.dry_run_job(parts[0], parts[1] if len(parts) > 1 else None, stop=stop,
                                started=True)

    def dry_run_job(self, ref: str, form_url: str | None = None,
                    submit: bool = False, stop: Callable[[], None] | None = None,
                    started: bool = False) -> list[Reply]:
        """One dry run: the form filled from your answers, the AI and the approved resume,
        a screenshot, the report with Answers OK / Something is wrong. Never submitted,
        except with `submit` (the auto-apply queue) when the auto-submit gate is open and the
        form passes every check (apply/form_submit.py, step 5)."""
        from jobengine.apply import form_bot, form_review, form_submit, pack, queue
        from jobengine.resume.builder import specific_details

        values: dict[str, Any] = {}
        why = None
        if not form_url and not _job_ref(ref):
            # P26 / F25-32 D: "/dryrun ABN" reached Notion as a page id (raw HTTP 400).
            return [Reply(f"Send the job link or the row's page id: \"{ref}\" looks like a "
                          "company name. /pending shows the jobs with their links.")]
        row = find_row(self.repo, ref) if self.repo is not None else None
        if row is not None:
            values = self.repo.get_values(row.page_id) or {}
            why = pack.why_line(self.s, self.deps.config(),
                                specific_details(self.repo.read_body(row.page_id)),
                                split_gaps(values.get("Gaps")))
        url = form_url or values.get("URL") or ref
        if "://" not in url:
            return [Reply(f"No Job Opportunities row found for {ref}")]
        job = f"{values.get('Company') or ''}, {values.get('Role') or ''}".strip(", ")
        if submit and row is not None:  # the auto-apply queue (AUTO-MON-03 A)
            early = self._queue_skip(row.page_id, job or url, url)
            if early is not None:
                return early
        site = account_site(url)
        if site and not submit:  # AUTO-MON-06 retest (21 Dec, /dryrun Apple): no browser
            try:
                form_review.tally(self.state, url, "needs your own account", [], site=site)
            except Exception as exc:  # a count never stops the reply
                log.info("dry run: site tally not counted: %s", exc)
            noted = self._form_problems(row.page_id if row else "", job, url,
                                        f"{site} needs your own account")
            return [Reply(f"🧪 Dry run{f' ({job})' if job else ''}: nothing was sent.\n{url}\n"
                          f"Stopped: {site} needs your own account (its form shows only after "
                          "you sign in, and the bot never signs in): apply on this one "
                          "yourself." + noted)]
        if started:  # /dryrun by hand: say at once that it runs (LOG-01)
            self.say(Reply(f"🧪 Dry run started{f': {job}' if job else ''}. The bot opens the "
                           "form in a browser and fills it; it never submits. About 1 to 3 "
                           "minutes; /end stops it."))
        config = self.deps.config()
        profile = autofill.fields(self.s, config, values, why=why,
                                  salary=answers.saved_salary(self.state, values.get("Country")))
        # Your saved answers win over an Answer bank row of the same question (newer).
        saved = answers.for_country(
            [*form_review.bank_answers(self.answer_bank), *answers.items(self.state)],
            values.get("Country"))  # a salary for another country is never used
        body = self.repo.read_body(row.page_id) if row is not None and self.repo else []
        now = self.tracking_now()
        form_review.prune_approved(self.state, now)
        finish = None
        if submit and row is not None:
            runs = (self.state.get(form_review.KEY) or {}).get("items") or []
            site = form_review.site_key(url)
            if row is not None:  # APPLY-31: "Recruitee form on the company's own site"
                site = form_finder.own_system(self._marks(), row.page_id) or site
            closed = queue.submit_block(
                self.s, config, form_review.approved_count(self.state),
                sum(1 for r in runs[-10:] if r.get("status") == "wrong"),
                queue.submitted_today(self.state, now.date().isoformat()),
                site, form_review.approved_for(self.state, site))
            if closed is None:
                from jobengine.apply import facts as facts_mod
                from jobengine.apply import form_check

                verify = form_check.Checker(
                    self.deps.llm(config), profile=profile,
                    facts=facts_mod.facts(self.s, config), saved=saved, job=job or url,
                    state=self.state, day=now.date().isoformat())
                finish = form_submit.finisher(form_submit.tick_privacy(config), verify)
        self.state.set(DRYRUN_RUNNING_KEY, {"job": job or url, "started": now.isoformat(
            timespec="minutes")})  # P1: if the instance dies, the next start says so
        resume, cv_missing = self._resume_for(row.page_id) if row else (None, "")
        try:
            result = form_bot.dry_run(self.s, url, profile, saved, name=job or "form",
                                      ai=self._form_ai(values, body, profile, saved),
                                      resume=resume, finish=finish, stop=stop,
                                      rules=form_rules.load(self.form_rules_rows),
                                      look=self._form_look(config))
        finally:
            self.state.set(DRYRUN_RUNNING_KEY, {})
        if cv_missing:
            for a in result.answers:
                if a.note == form_bot.NO_APPROVED_RESUME:
                    a.note = cv_missing
        from jobengine.track import run_log

        run_log.job(job_line(job or url, result)  # AUTO-MON-03 C
                    + ("; CV missing: no PDF" if cv_missing else ""))
        noted = self._form_problems(row.page_id if row else "", job, url, "", result,
                                    resume is not None)  # APPLY-22
        if result.submitted == form_submit.CONFIRMED_STATE and row is not None:
            return self._submitted(row.page_id, job, result, now)
        if submit and row is not None and result.stopped.startswith(CLOSED_STOP):
            return self._queue_expired(row.page_id, job or url, url,
                                       result.stopped.removeprefix(CLOSED_STOP).strip(" :."))
        if submit and row is not None and result.stopped.startswith(NO_FORM_STOPS):
            # AUTO-MON-06: in the queue nobody can send the form's own link
            if result.screenshot is not None and self.s.app_env != "local":
                result.screenshot.unlink(missing_ok=True)  # P1: Cloud Run's disk is memory
            try:
                form_review.tally(self.state, result.opened or url, result.stopped, [])
            except Exception as exc:
                log.info("auto-apply: site tally not counted: %s", exc)
            return self._queue_by_hand(
                row.page_id, job or url, url, "", "the bot found no application form on the job "
                "page (it may be behind an Apply button or a sign-in)", opened=True, noted=noted)
        replies = []
        if result.submitted:  # pressed but not confirmed, or not ready: yours to check
            replies.append(Reply(form_submit.report(result, job or url)))
        if result.screenshot is not None:
            sent = " (Submit pressed)" if result.submitted == form_submit.UNCLEAR else \
                " (not sent)"
            replies.append(Reply(f"Dry run screenshot{f': {job}' if job else ''}{sent}",
                                 document=(result.screenshot.name,
                                           result.screenshot.read_bytes())))
            if self.s.app_env != "local":  # P1: Cloud Run's disk is memory; the bytes are sent
                result.screenshot.unlink(missing_ok=True)
                result.screenshot = None
        try:  # AUTO-MON-03 E: how each site type does
            form_review.tally(self.state, result.opened or url, result.stopped, result.answers)
            if row is not None:  # APPLY-25: a company form that was never tried is known now
                form_finder.learn(self.state, row.page_id, url, self.today())
                self._ways = None
        except Exception as exc:  # a count never stops the dry run's report
            log.info("dry run: site tally not counted: %s", exc)
        buttons: list[tuple[str, str]] = []
        if not result.stopped and result.submitted != form_submit.UNCLEAR:
            run_id = form_review.record(self.state, job=job, job_id=row.page_id if row else "",
                                        url=form_review.counted_url(url, result.opened),
                                        shot=result.screenshot,
                                        answers=result.answers, now=now)
            buttons = form_review.buttons(run_id)
        from jobengine.track import run_log

        # S10: what is left for you here, every filled field in the Run Log page.
        text = run_log.brief(form_bot.report(result, job), form_bot.report(result, job, True))
        replies.append(Reply(text[:MAX_TEXT - len(noted)] + noted, buttons))
        return replies

    def _form_look(self, config: Any) -> Any:
        """APPLY-26: the AI look at what the code could not finish; None while it is off."""
        from jobengine.apply import form_look

        if self.deps.llm is None or not form_look.switched_on(config):
            return None
        return form_look.Look(
            self.deps.llm(config),
            lambda: form_look.spent(self.state, self.today().strftime("%Y-%m")),
            form_look.cap(config))

    def _form_problems(self, page_id: str, job: str, url: str, stopped: str,
                       result: Any = None, had_resume: bool = False) -> str:
        """APPLY-22: the problems of one form into "Auto-apply issues"; the lines that name
        the rows, for the end of the report ("" when there are none)."""
        from jobengine.apply import form_bot, form_issues

        lines = form_issues.note(
            self.autoapply_issues, self.state, self.s.app_env, self.today(), page_id=page_id,
            job=job, url=url, result=result or form_bot.Result(url=url, stopped=stopped),
            had_resume=had_resume)
        return f"\n\n{lines}" if lines else ""

    def _queue_skip(self, page_id: str, job: str, url: str) -> list[Reply] | None:
        """AUTO-MON-03 A (16 Dec, from the /dryrun tests of 15 Dec): before the queue opens a
        browser. A closed job goes to Expired; on Cloud Run, a Workday or SmartRecruiters form
        goes straight to Apply by hand (both refuse Cloud Run: "Access is temporarily
        restricted"), no browser opened. None: fill it as usual."""
        from jobengine.apply import link

        try:
            closed = link.closed_reason(url, self.get_page, self.today(),
                                        lambda api: http.get_json(api, s=self.s))
        except Exception as exc:  # not checked: the dry run still sees a closed page
            log.info("auto-apply: open check of %s failed: %s", url, exc)
            closed = None
        if closed:
            return self._queue_expired(page_id, job, url, closed)
        site = account_site(url)
        if site:  # on your PC too: the bot never signs in
            return self._queue_by_hand(page_id, job, url, site, f"{site} needs your own account")
        site = refusing_site(url)
        if site and self.s.app_env != "local":
            return self._queue_by_hand(page_id, job, url, site,
                                       f"{site} refuses the bot from Cloud Run")
        return None

    def _queue_by_hand(self, page_id: str, job: str, url: str, site: str, why: str,
                       opened: bool = False, noted: str = "") -> list[Reply]:
        """A queued job the bot cannot fill: yours to apply, counted as blocked for its site
        (AUTO-MON-06)."""
        from jobengine.apply import form_review
        from jobengine.track import run_log

        if not opened:
            noted = self._form_problems(page_id, job, url, why)
            run_log.job(f"{job}: Apply by hand, {why}")
            try:
                form_review.tally(self.state, url, why, [], site=site)
            except Exception as exc:  # a count never stops the queue
                log.info("auto-apply: site tally not counted: %s", exc)
        return [Reply(f"📝 Apply by hand: {job}\n{url}\nWhy not by the bot: {why}"
                      + ("." if opened else " (no browser opened).") + noted)]

    def _queue_expired(self, page_id: str, job: str, url: str, why: str) -> list[Reply]:
        """A queued job whose posting is closed: Expired, as "Skip as expired" sets it."""
        from jobengine.track import run_log

        run_log.job(f"{job}: marked expired, the posting looks closed ({why})")
        if self.repo is not None:
            self.repo.update(page_id, {"Status": "Expired", "Skip reason": "Expired",
                                       "Last activity date": self.today()})
        return [Reply(f"Marked expired: {job}\n{url}\nThe posting looks closed ({why}).")]

    def interrupted_dry_run(self) -> Reply | None:
        """At start-up: the dry run that was running when the bot stopped (P1, F25-10: on
        Cloud Run an instance that runs out of memory restarts and you got no reply)."""
        try:
            left = self.state.get(DRYRUN_RUNNING_KEY) or {}
        except Exception:  # Notion down at start-up: nothing to say
            return None
        if not left.get("job"):
            return None
        self.state.set(DRYRUN_RUNNING_KEY, {})
        return Reply(f"⚠️ The dry run of {left['job']} (started {left.get('started', '?')}) "
                     "stopped without a result: the bot restarted while it ran (on Cloud Run "
                     "most likely out of memory). Try it again; if it stops again, apply on "
                     "this one yourself and tell Claude Code.")

    # P22 (F25-32 A, 5 Dec): the 4 Dec 15:13 /fetch was lost without a word when the deploy of
    # #455 replaced the Cloud Run instance; the next /fetch started fresh. A running /fetch is
    # noted in Bot State, so the next start-up says so.

    def fetch_started(self) -> Reply | None:
        """Before a /fetch: "already running" when one started under FETCH_BUSY ago, else
        note this one (and None)."""
        now = self.tracking_now().replace(tzinfo=None)  # your local time, as stored
        try:
            running = self.state.get(FETCH_RUNNING_KEY) or {}
            started = _parsed_time(running.get("at"))
            if started is not None and timedelta(0) <= now - started < FETCH_BUSY:
                return Reply(f"/fetch is already running (started {started:%H:%M}). Its result "
                             "comes here when it ends.")
            self.state.set(FETCH_RUNNING_KEY, {"at": now.isoformat(timespec="minutes")})
        except Exception:  # Notion down: the /fetch still runs
            log.warning("could not note the running /fetch", exc_info=True)
        return None

    def fetch_ended(self) -> None:
        try:
            self.state.set(FETCH_RUNNING_KEY, {})
        except Exception:
            log.warning("could not clear the running /fetch note", exc_info=True)

    def interrupted_fetch(self) -> Reply | None:
        """At start-up: the /fetch that was running when the last instance stopped."""
        try:
            left = self.state.get(FETCH_RUNNING_KEY) or {}
        except Exception:  # Notion down at start-up: nothing to say
            return None
        started = _parsed_time(left.get("at"))
        if started is None:
            return None
        self.fetch_ended()
        return Reply(f"⚠️ The /fetch started at {started:%H:%M} was stopped by a restart (a "
                     "deploy or Cloud Run) before it finished. Send /fetch again.")

    def interrupted_notes(self) -> list[Reply]:
        """At start-up: what the last instance left unfinished (P1 dry run, P22 /fetch)."""
        return [note for note in (self.interrupted_dry_run(), self.interrupted_fetch())
                if note is not None]

    def _submitted(self, job_id: str, job: str, result: Any, now: datetime) -> list[Reply]:
        """A form the bot submitted and the company confirmed: the job is Applied today."""
        from jobengine.apply import form_submit, queue
        from jobengine.track import day_ledger

        queue.count_submitted(self.state, now.date().isoformat())
        day_ledger.count("applied")  # the day's and the run's applications (Run Log)
        if self.repo is not None:
            self.repo.update(job_id, {"Status": "Applied", "Applied date": now.date()})
        replies = [Reply(form_submit.report(result, job))]
        if result.screenshot is not None:
            replies.append(Reply(f"Submitted: {job}", document=(
                result.screenshot.name, result.screenshot.read_bytes())))
        try:
            replies += self.add_applied_companies([job_id])  # A2, when Config allows it
        except Exception as exc:  # the application is in; the company list can wait
            log.warning("applied company not added for %s: %s", job_id, exc)
        return replies

    def _approved_resume(self, job_id: str) -> tuple[str, bytes] | None:
        """The job's approved resume PDF (file name, bytes), or None."""
        return self._resume_for(job_id)[0]

    def _resume_for(self, job_id: str) -> tuple[tuple[str, bytes] | None, str]:
        """(the approved resume PDF or None, why it could not be opened or "")."""
        from jobengine.mail.drafter import pdf_missing, resume_name, resume_pdf

        log_repo = self.resume.resume_log if self.resume is not None else None
        if log_repo is None or self.mail is None:
            return None, ""
        rows = [row for _, row in log_repo.rows_for_job(job_id) if row.get("Approved")]
        if not rows:
            return None, ""
        row = max(rows, key=lambda r: r.get("Revision") or 0)
        try:
            return (resume_name(dict(row)), resume_pdf(self.mail, dict(row))), ""
        except Exception as exc:  # the dry run still fills the rest
            log.info("dry run: no resume PDF for %s: %s", job_id, exc)
            why = pdf_missing(self.mail, dict(row)) or f"it could not be read ({exc})"
            # APPLY-11: the truth, not "no approved resume for this job".
            return None, (f"your resume: the approved resume (r{row.get('Revision') or '?'}) "
                          f"has no file the bot can open: {why}. Tap Rebuild on its card and "
                          "approve it again")

    # ------------------------------------------------------------ auto-apply queue (H8)

    def _apply_ready(self) -> tuple[list[str], int]:
        """APPLY-03 (9 Dec, your choice a): the jobs auto-apply may queue, oldest first, and
        how many built resumes still wait for your Approve resume. The form bot attaches only
        an approved resume (_approved_resume), so a job with a built but unapproved resume
        was filled without its CV ("no approved resume for this job")."""
        ready = self._ready()
        log_repo = self.resume.resume_log if self.resume is not None else None
        self._no_pdf = self._yours = 0
        if not ready or log_repo is None:
            return [], len(ready)
        newest: dict[str, dict[str, Any]] = {}
        for _, row in log_repo.approved_rows():
            for job in row.get("Job") or []:
                key = str(job).replace("-", "").lower()
                if (row.get("Revision") or 0) >= (newest.get(key, {}).get("Revision") or 0):
                    newest[key] = dict(row)
        queued = [job for job in ready if job.replace("-", "").lower() in newest
                  and self._for_autopilot(job)]
        if self.mail is not None:
            # APPLY-11: a resume the bot cannot open would be a form without its CV.
            from jobengine.mail.drafter import pdf_missing

            openable = [job for job in queued
                        if not pdf_missing(self.mail, newest[job.replace("-", "").lower()])]
            self._no_pdf = len(queued) - len(openable)
            queued = openable
        return queued, len(ready) - len(queued) - self._no_pdf - self._yours

    def _for_autopilot(self, job_id: str) -> bool:
        """APPLY-25 (your decision, 29 Dec): the queue takes the jobs whose form the bot can
        fill; the others came to you with the link and the resume after Approve resume."""
        values = (self.repo.get_values(job_id) if self.repo is not None else None) or {}
        way = self.way_of(job_id, values.get("URL"), values.get("Company") or "",
                          postings=str(values.get("Posting IDs") or ""))
        if way.bot_tries:
            return True
        self._yours += 1
        return False

    def _approval_line(self, unapproved: int) -> str:
        line = ""
        if unapproved:
            line = (f"\n{unapproved} built resume(s) wait for your Approve resume: not queued "
                    "(a form is filled only with the resume you approved).")
        if getattr(self, "_yours", 0):  # APPLY-25
            line += (f"\n{self._yours} job(s) are yours to apply (their form needs your "
                     "account, or no form was found): /pending shows such jobs as Assisted or "
                     "By hand.")
        if getattr(self, "_no_pdf", 0):  # APPLY-11
            line += (f"\n{self._no_pdf} approved resume(s) have no file the bot can open "
                     "(built in a dry run, or only on your laptop): not queued. Tap Rebuild "
                     "on their cards and approve them again.")
        return line

    def autoapply_command(self, args: str) -> list[Reply]:
        """/autoapply: queue the jobs whose resume is built (50 a day since 27 Oct);
        /autoapply status: the queue and the auto-submit gate."""
        from jobengine.apply import queue

        now = self.tracking_now()
        config = self.deps.config()
        ready, unapproved = self._apply_ready()
        dropped = queue.prune(self.state, ready)  # APPLY-04: queued before APPLY-03
        if args.strip().lower() != "status":
            added, left = queue.add(self.state, config, ready, now,
                                    gate_open=self._submit_open(config, now))
            head = (f"Queued {added} job(s) to fill (submitted only when auto-submit is on, "
                    f"else a dry run); {left} more allowed today.")
        else:
            head = "Auto-apply queue:"
        head += self._approval_line(unapproved)
        if dropped:
            head += (f"\nRemoved {len(dropped)} queued job(s) whose resume you have not "
                     "approved (queued before 9 Dec).")
        waiting = len(queue.waiting(self.state, now))
        # AUTO-MON-04 (16 Dec): Cloud Run has one browser (P1), so one form per 15-minute run.
        cloud = (f"Cloud Run, 1 form every {queue.TICK_MINUTES} minutes "
                 f"({queue.cloud_time(waiting)} for these)")
        where = ("the bot on this machine fills them, 3 at a time" if self.s.bot_mode != "webhook"
                 else f"your laptop if it is on (3 at a time), else {cloud}")
        if self.s.bot_mode == "webhook" and queue.cloud_only(config):  # AUTO-MON-03 B
            where = f"{cloud} (Config apply.worker = cloud)"
        return [Reply(f"{head}\n{waiting} waiting: {where}. Each result comes with Answers OK "
                      f"and Something is wrong.\n{self._submit_status()}")]

    def _submit_open(self, config: Any, now: datetime) -> bool:
        """Auto-submit is open here (any site type): a job only dry run before gets one
        more run, which may submit it."""
        from jobengine.apply import form_review, queue

        runs = (self.state.get(form_review.KEY) or {}).get("items") or []
        wrong = sum(1 for r in runs[-10:] if r.get("status") == "wrong")
        return queue.submit_block(
            self.s, config, form_review.approved_count(self.state), wrong,
            queue.submitted_today(self.state, now.date().isoformat())) is None

    def _submit_status(self) -> str:
        from jobengine.apply import form_review, queue

        runs = (self.state.get(form_review.KEY) or {}).get("items") or []
        wrong = sum(1 for r in runs[-10:] if r.get("status") == "wrong")
        config = self.deps.config()
        return (queue.submit_status(
            config, form_review.approved_count(self.state), wrong, self.s,
            queue.submitted_today(self.state, self.tracking_now().date().isoformat()))
            + "\n" + queue.site_line(config, form_review.approved_by_site(self.state))
            + "\n" + form_review.tally_line(self.state))

    def autoapply_tick(self, progress: Callable[[str], None] | None = None) -> list[Reply]:
        """Every few minutes: fill up to 3 queued forms here, or ask where (Cloud Run).
        `progress` (/runnow apply, AUTO-MON-05): each stage, and each form's result is sent
        as soon as it is done."""
        say = progress or (lambda text: None)
        from jobengine.apply import queue

        now = self.tracking_now()
        config = self.deps.config()
        ready: list[str] | None = None
        if (config.get("apply.auto") or "false").strip().lower() == "true":
            ready = self._apply_ready()[0]
            queue.add(self.state, config, ready, now,
                      gate_open=self._submit_open(config, now))
        elif not queue.waiting(self.state, now):
            return []  # auto-apply off and nothing queued by /autoapply: no Bot State writes
        if self.on_holiday():  # /pause: the queue waits (I8)
            return []
        # APPLY-04: a job queued before APPLY-03, or whose resume is no longer approved and
        # built, is dropped, never filled without its CV.
        queue.prune(self.state, self._apply_ready()[0] if ready is None else ready)
        if not queue.waiting(self.state, now):
            say("Queue: nothing waiting")
            return []
        if self.s.bot_mode != "webhook":  # the bot on your laptop is the laptop worker
            queue.laptop_seen(self.state, now)
            return self._fill_queued("laptop", now, progress)
        decision = queue.cloud_decision(self.state, now, config)
        if decision == "ask":
            queue.asked(self.state, now)
            count = len(queue.waiting(self.state, now))
            say(f"Queue: {count} waiting; asked \"Is your laptop on?\" (Cloud Run fills them "
                "after 15 minutes without an answer)")
            return [Reply(f"💻 Is your laptop on? {count} job(s) wait for a dry run. Yes: your "
                          "laptop fills them (free). No, or no answer in 15 minutes: Cloud "
                          "Run fills them.", [("Yes", "lp:yes"), ("No", "lp:no")])]
        if decision == "cloud":
            return self._fill_queued("cloud", now, progress)
        say(f"Queue: {len(queue.waiting(self.state, now))} waiting for your laptop's answer")
        return []

    def _fill_queued(self, by: str, now: datetime,
                     progress: Callable[[str], None] | None = None) -> list[Reply]:
        from jobengine.apply import queue

        parallel = queue.parallel_for(self.s)  # P1: one browser at a time on Cloud Run
        waiting = len(queue.waiting(self.state, now))
        jobs = queue.take(self.state, by, now, parallel)
        if not jobs:
            return []
        if progress is not None:
            return self._fill_one_by_one(jobs, by, now, waiting, progress)
        gate = self._submit_open(self.deps.config(), now)
        from jobengine.track import run_log

        replies: list[Reply] = []
        run = run_log.current()  # the 3 browsers' reports go to this run's Run Log page

        def fill(job: str) -> list[Reply]:
            with run_log.joined(run):
                return self.dry_run_job(job, submit=True)

        for job, got in zip(jobs, queue.run_parallel(jobs, fill, parallel), strict=True):
            queue.finish(self.state, job, gate_open=gate)
            if isinstance(got, Exception):
                run_log.job(f"{job}: the dry run failed ({got})")  # AUTO-MON-03 C
                replies.append(Reply(f"Dry run of {job} failed: {got}"))
            else:
                replies.extend(got)
        return replies

    def _fill_one_by_one(self, jobs: list[str], by: str, now: datetime, waiting: int,
                         progress: Callable[[str], None]) -> list[Reply]:
        """AUTO-MON-05 (/runnow apply): the queued forms one after another, each stage in the
        progress message and each result sent as soon as it is done (it is in the Run Log
        too). Returns what could not be sent at once."""
        from jobengine.apply import form_review, queue
        from jobengine.track import run_log

        gate = self._submit_open(self.deps.config(), now)
        where = "your laptop" if by == "laptop" else "Cloud Run"
        left: list[Reply] = []
        for n, job in enumerate(jobs, 1):
            values = (self.repo.get_values(job) if self.repo is not None else None) or {}
            label = f"{values.get('Company') or ''}, {values.get('Role') or ''}".strip(", ")
            site = form_review.form_type(str(values.get("URL") or ""))
            progress(f"Filling {n} of {waiting} on {where}: {label or job}"
                     f"{f' ({site})' if site != 'Other' else ''}...")
            try:
                got = self.dry_run_job(job, submit=True)
            except Exception as exc:  # one form never stops the others
                run_log.job(f"{label or job}: the dry run failed ({exc})")
                got = [Reply(f"Dry run of {job} failed: {exc}")]
            queue.finish(self.state, job, gate_open=gate)
            progress(f"{n} of {waiting} done: {label or job} (result sent)")
            if self.notify is None:
                left.extend(got)
                continue
            run_log.note(got)
            for reply in got:
                self.say(reply)
        rest = max(waiting - len(jobs), 0)
        more = (f" {rest} more wait: Cloud Run fills 1 every 15 minutes."
                if rest and by == "cloud" else f" {rest} more wait." if rest else "")
        return [*left, Reply(f"Filled {len(jobs)} queued form(s) (results above).{more}")]

    def laptop_tap(self, arg: str) -> list[Reply]:
        from jobengine.apply import queue

        queue.answer(self.state, arg == "yes")
        if arg == "yes":
            return [Reply("OK: your laptop fills them. Keep the bot running there; if it has not "
                          "started in 15 minutes, Cloud Run does it.")]
        count = len(queue.waiting(self.state, self.tracking_now()))
        return [Reply(f"OK: Cloud Run fills them now, 1 form every {queue.TICK_MINUTES} minutes "
                      f"(one browser there): {queue.cloud_time(count)} for {count} job(s).")]

    def dryrun_tap(self, action: str, run_id: str) -> list[Reply]:
        """Answers OK / Something is wrong under a dry run (H8 step 3)."""
        from jobengine.apply import form_review

        if action == "fo":
            return [Reply(form_review.approve(self.state, run_id, self.tracking_now(),
                                              self.answer_bank))]
        return [Reply(form_review.wrong_question(self.state, run_id)[:MAX_TEXT])]

    def dryrun_note(self, replied_to: str, text: str) -> list[Reply] | None:
        """A reply to "What is wrong in ...? Ref DRY-...": an issue row, the answer saved."""
        from jobengine.apply import form_review

        if form_review.REF not in replied_to:
            return None
        saved = form_review.correct(self.state, replied_to, text, self.tracking_now().date(),
                                    self.answer_bank, self.autoapply_issues,
                                    self.s.app_env)
        return [Reply(saved)] if saved else None

    def _form_ai(self, values: dict[str, Any], body: list[str], profile: dict[str, str],
                 saved: list[dict[str, str]]) -> Callable[[list[Any]], int]:
        """The AI step of the dry run (apply/form_ai.py): your facts, voice and skills."""
        from jobengine.apply import facts as facts_mod
        from jobengine.apply import form_ai

        config = self.deps.config()
        similar: list[str] = []
        try:
            similar = self.reference().similar_names()  # RESUME-14
            skills = form_ai.skills_lines(self.reference().skills)
        except Exception as exc:  # the AI then has the resume only
            log.info("dry run: no Skills Inventory: %s", exc)
            skills = []
        jd, _kind = description(body)
        ctx = form_ai.Context(facts=facts_mod.facts(self.s, config), profile=profile,
                              saved=saved, skills=skills, resume=self._master_text(),
                              company=values.get("Company") or "",
                              role=values.get("Role") or "", jd=jd or "",
                              similar=similar)
        gaps = split_gaps(values.get("Gaps"))
        return lambda found: form_ai.fill(self.deps.llm(config), found, ctx, gaps)

    # ------------------------------------------------------- quick answers (APPLY-24)

    def _quick_source(self, values: dict[str, Any]) -> quick.Source:
        from jobengine.apply import facts as facts_mod
        from jobengine.apply import form_review, form_rules

        config, country = self.deps.config(), values.get("Country")
        permits = self.s.apply_pack.get("countries") or {}
        # APPLY-27 A: two Notion tables, read once and kept for a few minutes, so a word is
        # answered at once. /answer reads them again.
        now = self.now()
        if self._quick_kept is None or now - self._quick_kept[0] > timedelta(
                minutes=QUICK_KEEP_MINUTES):
            self._quick_kept = (now, form_review.bank_answers(self.answer_bank),
                                form_rules.load(self.form_rules_rows))
        _at, bank, rules = self._quick_kept
        return quick.Source(
            profile=autofill.fields(self.s, config, values,
                                    salary=answers.saved_salary(self.state, country)),
            saved=answers.for_country([*bank, *answers.items(self.state)], country),
            facts=facts_mod.facts(self.s, config), rules=rules,
            permit=" ".join(str((permits.get(str(country)) or {}).get("permit") or "").split()))

    @staticmethod
    def _value_reply(value: quick.Value) -> Reply:
        if value.note:
            return Reply(value.text)
        return Reply(value.text, copy=[(f"\U0001F4CB {a}", b) for a, b in value.copies], raw=True)

    def quick_waits(self) -> bool:
        """Another question of the bot waits for your plain text (the starter questions, a
        Rebuild): a plain word is its answer; the word with a slash still works."""
        from jobengine.apply import starter

        if starter.waiting(self.state, self.now()) is not None:
            return True
        ask = self.state.get(REBUILD_KEY) or {}
        try:
            asked = datetime.fromisoformat(str(ask.get("at")))
            return bool(ask.get("log")) and self.now() - asked <= timedelta(
                minutes=REBUILD_ASK_MINUTES)
        except (TypeError, ValueError):
            return False

    def quick_answer(self, key: str, country: str | None = None) -> list[Reply]:
        """One word, one answer to copy. Salary and visa ask for the country first; the job
        open in the review comes before that question, with its own figure."""
        word = quick.WORDS[key]
        if not word.by_country or country:
            found = quick.answer(key, self._quick_source({"Country": country}))
            return [self._value_reply(v) for v in found] or [Reply(quick.missing(
                f"{word.label} ({country})" if country else word.label))]
        out: list[Reply] = []
        if self.open_card is not None and self.repo is not None \
                and self.now() - self.open_card[1] < timedelta(seconds=LIST_TTL_SECONDS):
            values = self.repo.get_values(self.open_card[0]) or {}
            if values.get("Country"):
                found = quick.answer(key, self._quick_source(values))
                if found:
                    out = [Reply(f"{word.label} for {values.get('Company')} "
                                 f"({values.get('Country')}), the job open in the review:"),
                           *(self._value_reply(v) for v in found)]
        return [*out, Reply(f"{word.label}: which {'other ' if out else ''}country?",
                            [(c, f"qa:{key}:{c}") for c in ("Poland", "Netherlands",
                                                            "Ireland")])]

    def copy_command(self) -> list[Reply]:
        """/copy: every quick answer as a button."""
        return [Reply("Tap one and copy the answer. You can also just send the word, for "
                      "example \"address\" or \"salary poland\".",
                      [(w.label, f"qa:{key}") for key, w in quick.WORDS.items()], grid=2)]

    def quick_tap(self, arg: str) -> list[Reply]:
        key, _, rest = arg.partition(":")
        if key == "s":  # one of several saved answers
            row = next((r for r in answers.items(self.state) if quick.ident(r) == rest), None)
            return [self._value_reply(quick.value(row["a"]))] if row else [
                Reply("That answer is no longer saved. /answers lists them.")]
        if key not in quick.WORDS:
            return [Reply("That button is no longer valid. Send /copy.")]
        return self.quick_answer(key, rest or None)

    def quick_words(self, text: str) -> list[Reply] | None:
        """Other free words ("driving licence"), looked up in your saved answers. None when
        the message is no short question for one."""
        words = text.split()
        if not 1 <= len(words) <= MAX_QUICK_WORDS or not re.fullmatch(r"[\w' ?/+#.-]+", text):
            return None
        name = text.strip(" ?.")
        found = quick.search(answers.items(self.state), name)
        if not found:
            return None  # the usual answer says how to save one
        if len(found) == 1:
            return [self._value_reply(quick.value(found[0]["a"]))]
        return [Reply(f"\"{name}\" is in {len(found)} saved answers. Which one?",
                      [(f"{r['q']}{answers._place(dict(r))}"[:60], f"qa:s:{quick.ident(r)}")
                       for r in found[:8]], column=True)]

    def answer_command(self, args: str) -> list[Reply]:
        """/answer <question> = <answer>: kept for every later Apply pack (feature 10)."""
        self._quick_kept = None
        return [Reply(answers.command(self.state, args, self.answer_bank, self.today()))]

    def answers_command(self, args: str = "") -> list[Reply]:
        """/answers: your saved form answers; /answers start: the starter pack questions."""
        from jobengine.apply import starter

        if args.strip().lower() == "start":
            return [Reply(starter.start(self.state, self.now()))]
        return [Reply(answers.listing(self.state)[:MAX_TEXT])]

    def starter_text(self, message: str) -> list[Reply] | None:
        """A plain message while a starter pack question waits is its answer."""
        from jobengine.apply import starter

        said = starter.reply(self.state, self.now(), message, self.answer_bank)
        return [Reply(said)] if said else None

    def cover_letter(self, job_id: str, values: dict[str, Any], body: list[str],
                     resume_pdf: bytes | None) -> cover.Letter | None:
        """Feature 4: None when there is no approved PDF to write from (/applypack)."""
        from jobengine.resume.builder import specific_details

        if resume_pdf is None or self.resume is None:
            return None
        jd, _kind = description(body)
        resume_text = cover.pdf_text(resume_pdf)
        if not resume_text.strip():  # nothing to write from (a PDF that cannot be read)
            log.info("approve resume: no cover letter, the PDF text is empty (%s)", job_id)
            return None
        log.info("approve resume: writing the cover letter for %s", job_id)
        return cover.write(
            self.resume.llm(self.deps.config()),
            company=without_region(values.get("Company") or ""), role=values.get("Role") or "",
            country=values.get("Country") or "", jd=jd,
            resume_text=resume_text, details=specific_details(body),
            gaps=split_gaps(values.get("Gaps")), key=job_id.replace("-", ""),
            facts=apply_facts.facts(self.s, self.deps.config()),
            name=str(self.deps.config().get("profile.name") or ""))

    def tips(self, categories: tuple[str, ...], country: str | None) -> list[str]:
        """Adopted strategy tips of these categories for this country (strategy/tips.py);
        none when the Strategy table cannot be read."""
        if self.strategy is None:
            return []
        try:
            return tips_mod.pick(tips_mod.adopted(self.strategy.existing()), categories,
                                 country)
        except Exception as exc:  # tips are extra: never fail a reply over them
            log.warning("strategy tips not read: %s", exc)
            return []

    def applypack_command(self, args: str) -> list[Reply]:
        """/applypack <job>: the Apply pack again."""
        if self.repo is None:
            return [Reply(NO_TARGET)]
        if not args.strip():
            return [Reply("Send /applypack <job URL or page id>.")]
        row = find_row(self.repo, args.strip())
        if row is None:
            return [Reply(f"No Job Opportunities row found for {args.strip()}")]
        return self.apply_pack(row.page_id)

    # ------------------------------------------------------------ interviews (feature 15)

    def _interview_job(self, ref: str, usage: str) -> tuple[str, dict[str, Any]] | Reply:
        if self.repo is None:
            return Reply(NO_TARGET)
        if not ref:
            return Reply(usage)
        row = find_row(self.repo, ref)
        if row is None:
            return Reply(f"No Job Opportunities row found for {ref}")
        return row.page_id, self.repo.get_values(row.page_id) or {}

    def _master_text(self) -> str:
        """Your Golden Master resume as plain text ("" when it cannot be read)."""
        from jobengine.resume.master import load_master, normalised_text

        if self.resume is None:
            return ""
        try:
            return normalised_text(load_master(self.resume.blocks(), self.deps.config()).html)
        except Exception as exc:  # the prep pack still has everything else
            log.info("interview prep: Golden Master not read: %s", exc)
            return ""

    def prep_command(self, args: str) -> list[Reply]:
        """/prep <job>: the interview prep pack (feature 15)."""
        from jobengine.apply.pack import names_gap
        from jobengine.resume import header
        from jobengine.resume.builder import specific_details

        found = self._interview_job(args.strip(), "Send /prep <job URL or page id>.")
        if isinstance(found, Reply):
            return [found]
        job_id, values = found
        body = self.repo.read_body(job_id) if self.repo else []
        jd, _kind = description(body)
        ref = self.reference()
        # F26-09: proper names (Go, not "go, golang"), and no skill you have under Gaps.
        # F26-10: skill names only, no AI comment in brackets and no line every job asks for.
        gaps = [g for g in clean_gaps(split_gaps(values.get("Gaps"))) if not owned_gap(ref, g)]
        have = tool_names(self.ranker().keywords(jd).have, ref) if jd else []
        company, role = without_region(values.get("Company") or ""), values.get("Role") or ""
        llm = self.resume.llm(self.deps.config()) if self.resume is not None else None
        qs = (interview.questions(llm, company=company, role=role, jd=jd,
                                  resume_text=self._master_text(), gaps=gaps,
                                  key=job_id.replace("-", ""),
                                  facts=apply_facts.facts(self.s, self.deps.config()))
              if llm is not None else interview.Questions(note="no AI in this environment"))
        config = self.deps.config()
        ask = [line.strip(" -") for line in str(config.get("interview.ask") or "").splitlines()
               if line.strip(" -")] or list(self.s.interview.get("ask") or [])
        text = interview.prep_text(
            company=company, role=role, where=header.place(values) or "unknown place",
            url=values.get("URL") or "", have=have, gaps=gaps,
            details=[d for d in specific_details(body) if not names_gap(d, gaps)],
            qs=qs, ask=ask, tips=self.tips(tips_mod.INTERVIEW, values.get("Country")))
        return [Reply(text[:MAX_TEXT])]

    def thanks_command(self, args: str) -> list[Reply]:
        """/thanks <job> [first name]: the thank-you mail after an interview (feature 15)."""
        from jobengine.apply.pack import names_gap
        from jobengine.resume.builder import specific_details

        ref, _, who = args.strip().partition(" ")
        found = self._interview_job(ref, "Send /thanks <job URL or page id> <interviewer first "
                                         "name>.")
        if isinstance(found, Reply):
            return [found]
        job_id, values = found
        body = self.repo.read_body(job_id) if self.repo else []
        gaps = split_gaps(values.get("Gaps"))
        detail = next((d.strip() for d in specific_details(body)
                       if d.strip() and not names_gap(d, gaps)), None)
        config = self.deps.config()
        template = str(config.get("interview.thanks") or self.s.interview.get("thanks") or "")
        if not template:
            return [Reply("No thank-you template: add interview.thanks in config/base.yaml or "
                          "Notion Config.")]
        first = who.split()[0] if who.split() else None
        name = " ".join(str(config.get("profile.name") or "").split())
        return [Reply(interview.thanks_text(
            template, first=first, company=without_region(values.get("Company") or ""),
            role=values.get("Role") or "", detail=detail, name=name))]

    # ------------------------------------------------------------ outreach budget (Module 10)

    def outreach_or_apply_only(self, job_id: str) -> list[Reply]:
        """After a resume is approved: paid contact lookup and cold mails for the best-ranked
        jobs within this week's credit budget; free contacts only for the rest."""
        if self.contacts is None:
            return []
        from jobengine.outreach import planner

        values = (self.repo.get_values(job_id) if self.repo else None) or {}
        c = self.contacts
        decision = planner.plan(c.state, c.config(), c.reference(), values, job_id, c.today(),
                                self.usable_providers())
        company = values.get("Company") or "this job"
        if decision.outreach:
            line = Reply(f"Outreach for {company}: yes ({decision.reason}; "
                         f"{max(decision.left - 1, 0)} of {decision.allowance} left this week).")
        else:
            line = Reply(f"Apply only for {company}: {decision.reason}. Free contacts (job "
                         "posting, Contacts cache) are still used; no credits are spent.",
                         [("Find contacts anyway", f"oc:{short_id(job_id)}")])
        if self.notify is None:
            return [line, *self.find_contacts(job_id, paid=decision.outreach)]
        self.say(line)
        return self.find_contacts(job_id, paid=decision.outreach)

    def outreach_tap(self, arg: str) -> list[Reply]:
        """oc:<job>: Find contacts anyway (counts against this week's budget)."""
        if self.contacts is None:
            return [Reply("Contact lookup is not available in this bot.")]
        from jobengine.outreach import planner
        from jobengine.resume.builder import notion_id

        job_id = notion_id(arg)
        c = self.contacts
        planner.force(c.state, c.config(), job_id, c.today(), self.usable_providers())
        return self.find_contacts(job_id)

    def usable_providers(self) -> set[str] | None:
        """The contact providers that can be asked now: a key set (first or second
        account) and not refused for this month (Snov's free plan, Phase 12 P12-11). None
        when look-ups answer from test files (every provider counts there)."""
        from jobengine.contacts.finder import OFF_KEY, providers_off

        s = self.s
        if not paid_api_allowed("hunter", s):
            return None
        keys = {"apollo": s.apollo_api_key or s.apollo_api_key_2,
                "hunter": s.hunter_api_key or s.hunter_api_key_2,
                "snov": (s.snov_client_id and s.snov_client_secret)
                or (s.snov_client_id_2 and s.snov_client_secret_2),
                "prospeo": s.prospeo_api_key or s.prospeo_api_key_2,
                "tomba": (s.tomba_api_key and s.tomba_api_secret)
                or (s.tomba_api_key_2 and s.tomba_api_secret_2)}
        month = self.today().strftime("%Y-%m")
        off = providers_off(s, self.deps.config())  # 3 Dec: switched off by you (Snov)
        return {p for p, key in keys.items()
                if key and p not in off
                and (self.state.get(OFF_KEY + p) or {}).get("month") != month}

    def outreach_command(self) -> list[Reply]:
        if self.contacts is None:
            return [Reply("Contact lookup is not available in this bot.")]
        from jobengine.outreach import planner

        c = self.contacts
        return [Reply(planner.status_text(c.state, c.config(), c.today(),
                                          self.usable_providers()))]

    # ------------------------------------------------------------ contacts (Module 05)

    def find_contacts(self, job_id: str, paid: bool = True) -> list[Reply]:
        """Contact lookup after a resume is approved, and for /contacts. `paid` False: free
        sources only (an apply-only job)."""
        if self.contacts is None:
            return []
        values = (self.repo.get_values(job_id) if self.repo else None) or {}
        what = "Finding contacts" if paid else "Checking free contacts"
        self.say(Reply(f"{what} for {values.get('Company') or 'this job'}..."))
        result = contact_finder.find_contacts(self.contacts, job_id, paid=paid)
        if result.status == "done":
            replies = self._then_drafts(Reply(result.message), job_id, result.contacts)
            self._add_connections(replies[0], job_id, values, result.contacts)
            return replies
        reply = _contacts_reply(result)
        self._add_connections(reply, job_id, values, [])
        return [reply]

    # ------------------------------------------------------------ referrals (feature 1)

    def _connections_at(self, values: dict[str, Any]) -> list[connections.Match]:
        if self.connections is None or not values.get("Company"):
            return []
        try:
            rows = self.connections.rows_like(values["Company"])
        except Exception as exc:  # the contacts answer still comes without them
            log.warning("LinkedIn connections not read: %s", exc)
            return []
        rows = self._locate(rows, values["Company"], values.get("Country") or "")
        return connections.at_company(rows, values["Company"], values.get("Country") or "")

    def _locate(self, rows: list[Any], company: str, country: str) -> list[Any]:
        """LOG-18: where the people with no country work, one Google search per company
        (connection_places.py; no paid credits). Config connections.locate = off stops it."""
        from jobengine.contacts import connection_places as places

        try:
            config = self.deps.config()
            if str(config.get(places.SWITCH) or "on").strip().lower() == "off":
                return rows
            if not places.unknown_people(rows, company, country) or \
                    not places.due(self.state, company, self.today()):
                return rows
            return places.locate(self.deps.llm(config), self.connections, self.state, rows,
                                 company, country, self.today())
        except Exception as exc:  # the connections are still shown, unordered by the search
            log.warning("where connections at %s work: not searched: %s", company, exc)
            return rows

    def _abroad_at(self, values: dict[str, Any]) -> dict[str, int]:
        if self.connections is None or not values.get("Company"):
            return {}
        try:
            return connections.abroad(self.connections.rows_like(values["Company"]),
                                      values["Company"], values.get("Country") or "")
        except Exception:  # only a count in the message
            return {}

    def helpful_connections(self, company: str, country: str) -> int:
        """Your connections at the company who can help with a job in `country`: not junior,
        not known to work in another country (LOG-18; at_company leaves those out)."""
        return len(self._connections_at({"Company": company, "Country": country}))

    def _juniors_at(self, values: dict[str, Any]) -> int:
        if self.connections is None or not values.get("Company"):
            return 0
        try:
            return connections.juniors_at(self.connections.rows_like(values["Company"]),
                                          values["Company"])
        except Exception:  # only a count in the message
            return 0

    def _add_connections(self, reply: Reply, job_id: str, values: dict[str, Any],
                         found: list[Any]) -> None:
        """Your LinkedIn connections at the company under the contacts answer, with a
        "Referral asks" button. People the finder found who are also your connections give
        the connection a country and work email (layer 1, free)."""
        matches = self._connections_at(values)
        if not matches:
            return
        if found and self.connections is not None:
            try:
                connections.learn_from_contacts(self.connections, matches, found)
                matches = self._connections_at(values)
            except Exception as exc:
                log.warning("LinkedIn connections not updated from contacts: %s", exc)
        company = without_region(values.get("Company") or "")
        reply.text += "\n\n" + connections.block(matches, company,
                                                  values.get("Country") or "", self.today())
        reply.buttons = [*reply.buttons, ("Referral asks", f"rf:{short_id(job_id)}")]
        if self.contacts is not None and any(m.row.person.url and not m.country
                                             for m in matches):
            reply.buttons = [*reply.buttons, ("Location and email",
                                              f"rl:{short_id(job_id)}")]

    def referral_hint(self, job_id: str,
                      values: dict[str, Any]) -> tuple[str, tuple[str, str]] | None:
        """S7 (23 Nov): an Apply high job at a company where you have LinkedIn connections
        not asked in the last 30 days: ask one of them for a referral before you apply, with
        the Referral asks button. None otherwise, or when Config apply.referral_first is
        false."""
        config = self.deps.config()
        if (config.get(REFERRAL_FIRST_KEY) or "true").strip().lower() == "false":
            return None
        if values.get("Screen verdict") != "Apply high":
            return None
        today = self.today()
        matches = [m for m in self._connections_at(values) if not m.asked_on(today)]
        if not matches:
            return None
        company = without_region(values.get("Company") or "") or "the company"
        names = ", ".join(m.row.person.name for m in matches[:3])
        more = f" and {len(matches) - 3} more" if len(matches) > 3 else ""
        text = (f"🤝 Referral first: {len(matches)} LinkedIn connection(s) at {company} "
                f"({names}{more}). Ask one of them for a referral before you apply: a "
                "referral gets an interview far more often than a cold application.")
        return text, (f"🤝 Referral asks: {company[:24]}", f"rf:{short_id(job_id)}")

    def referral_tap(self, job_id: str) -> list[Reply]:
        """A LinkedIn message per connection at the company (the peer note: they are already
        connected, so it is a message, not an invitation), and "Mail them" when some have an
        email."""
        from jobengine.resume.builder import notion_id

        if self.repo is None:
            return [Reply(NO_TARGET)]
        job_id = notion_id(job_id)
        values = self.repo.get_values(job_id) or {}
        matches = self._connections_at(values)
        if not matches:
            return [Reply(f"No LinkedIn connection at {values.get('Company') or 'this company'} "
                          "in the 🤝 LinkedIn Connections table.")]
        today = self.today()
        from jobengine.contacts import linkedin_notes

        stack = linkedin_notes.stack_words(matched_skills(self.repo.read_body(job_id)))
        reply = Reply(self.referral_messages(values, matches, stack)[:MAX_TEXT])
        pid = short_id(job_id)
        open_ones = [m for m in matches[:connections.MAX_SHOWN] if not m.asked_on(today)]
        if open_ones and self.connections is not None:  # LOG-02: mark them Asked
            reply.buttons = [(f"✅ I sent them ({len(open_ones)})", f"rk:{pid}")]
            reply.text += ("\n\nAfter you send them, tap I sent them: they are marked Asked "
                           f"for {connections.ASKED_DAYS} days, so Referral first and the next "
                           "asks leave them out.")
        can_mail = connections.mailable(matches, today)
        if can_mail and self.mail is not None:
            reply.buttons = [*reply.buttons, (f"Mail them ({len(can_mail)})", f"rm:{pid}")]
            reply.text += (f"\n\n{len(can_mail)} of them have an email: Mail them adds them as "
                           "contacts of this job, then Write Gmail drafts uses the referral "
                           "template word for word.")
        if self.contacts is not None and any(m.row.person.url and not m.country
                                             for m in matches[:connections.MAX_SHOWN]):
            reply.buttons = [*reply.buttons, ("Location and email", f"rl:{pid}")]
        return [reply]

    def referral_sent_tap(self, job_id: str) -> list[Reply]:
        """"I sent them" under the referral asks (LOG-02, 24 Nov: nobody was marked, so the
        30-day rule never worked): the connections shown and not asked yet are marked Asked
        today in 🤝 LinkedIn Connections."""
        from jobengine.resume.builder import notion_id

        if self.repo is None or self.connections is None:
            return [Reply("LinkedIn connections are not available in this bot.")]
        values = self.repo.get_values(notion_id(job_id)) or {}
        today = self.today()
        shown = [m for m in self._connections_at(values)[:connections.MAX_SHOWN]
                 if not m.asked_on(today)]
        company = without_region(values.get("Company") or "") or "the company"
        if not shown:
            return [Reply(f"Nothing to mark: the connections at {company} shown were already "
                          "marked Asked.")]
        connections.mark_asked(self.connections, shown, today)
        names = ", ".join(m.row.person.name for m in shown)
        return [Reply(f"Marked Asked on {today:%d %b} ({len(shown)} at {company}): {names}. "
                      f"Referral first and the next asks leave them out for "
                      f"{connections.ASKED_DAYS} days.")]

    def referral_messages(self, values: dict[str, Any], matches: list[connections.Match],
                          stack: str | None = None) -> str:
        """A LinkedIn message per connection (the peer note), to send yourself."""
        from jobengine.contacts import linkedin_notes

        config = self.deps.config()
        base = self.s.apply_pack.get("linkedin_notes") or {}
        template = (config.get("linkedin.note_peer") or base.get("peer")
                    or linkedin_notes.DEFAULTS["peer"])
        me = config.get("linkedin.signature") or self.s.apply_pack.get("linkedin_signature")
        company = without_region(values.get("Company") or "")
        today = self.today()
        head = (f"Referral asks for {values.get('Role') or 'the role'} at {company}: send "
                "each one yourself as a LinkedIn message (the bot never opens LinkedIn).")
        # LOG-02 (24 Nov): say how many, which company names counted, and who was left out.
        counted = connections.companies(matches)
        facts = [f"{len(matches)} connection(s)"]
        if len(counted) > 1:
            facts.append(f"counted as {company}: "
                         + ", ".join(f"{name} {n}" for name, n in counted))
        juniors = self._juniors_at(values)
        if juniors:
            facts.append(f"{juniors} junior left out (a junior cannot refer)")
        far = self._abroad_at(values)  # LOG-18: they cannot refer for a job in this country
        if far:
            facts.append(f"{sum(far.values())} more work in "
                         + ", ".join(f"{place} ({n})" for place, n in far.items())
                         + ": left out, they cannot refer for this job")
        head += "\n" + "; ".join(facts) + "."
        if len(matches) > connections.MAX_SHOWN:
            head += (f"\nShowing {connections.MAX_SHOWN} of {len(matches)}: the job's country "
                     "first, then location unknown (connected in "
                     f"{connections.RECENT_YEAR} or later, or the place in the title, first); "
                     "engineers first. The rest are in the 🤝 LinkedIn Connections table.")
        blocks = [head]
        for m in matches[:connections.MAX_SHOWN]:
            p = m.row.person
            asked = m.asked_on(today)
            note = linkedin_notes.note(template, name=p.name, role=values.get("Role") or "",
                                       company=company, link=values.get("URL") or "",
                                       me=str(me or ""), status=values.get("Status"),
                                       stack=stack or linkedin_notes.DEFAULT_STACK)
            head = f"{p.name} ({p.position or m.kind}, {m.country or 'location unknown'})"
            if asked:
                head += f": asked on {asked:%d %b}, wait before asking again"
            where = p.url or f'search "{p.name} {company}" on LinkedIn'
            blocks.append(f"{head}\n{where}\n{note}")
        return "\n\n".join(blocks)

    def connection_lookup_tap(self, job_id: str) -> list[Reply]:
        """Prospeo by the LinkedIn profile link for at most MAX_ON_DEMAND connections at the
        company without a country (1 credit each when found)."""
        from jobengine.contacts import connection_lookup as lookup
        from jobengine.resume.builder import notion_id

        c = self.contacts
        if self.repo is None or c is None or self.connections is None:
            return [Reply("Contacts are not available in this bot.")]
        if not paid_api_allowed("prospeo", self.s) or not self.s.prospeo_api_key:
            return [Reply("Prospeo is not asked here: " + contact_lookups(self.s))]
        job_id = notion_id(job_id)
        values = self.repo.get_values(job_id) or {}
        picks = [m.row for m in self._connections_at(values)
                 if m.row.person.url and not m.country][:lookup.MAX_ON_DEMAND]
        if not picks:
            return [Reply("Every connection there already has a country.")]
        request = c.request("prospeo")
        key = str(self.s.prospeo_api_key)
        out = lookup.run(self.connections, picks,
                         lambda row: lookup.prospeo_lookup(row, request, key),
                         pause=lambda: c.sleep(lookup.PROSPEO_PAUSE))
        company = without_region(values.get("Company") or "")
        text = lookup.summary("Prospeo", out, f"at {company}")
        matches = self._connections_at(values)
        text += "\n\n" + connections.block(matches, company, values.get("Country") or "",
                                            self.today())
        return [Reply(text[:MAX_TEXT], [("Referral asks", f"rf:{short_id(job_id)}")])]

    def leftover_tick(self) -> list[Reply]:
        """Your idea of 23 Oct, built in full 8 Dec (contacts/leftover.py): on the last day
        before an account renews, its credits left are spent: your LinkedIn connections,
        then contacts at Target Companies with no job yet, then checks of Unverified
        emails. Every account of Prospeo, Hunter and Tomba. Asked once a day."""
        from jobengine.contacts import connection_lookup as lookup
        from jobengine.contacts import leftover
        from jobengine.contacts.finder import accounts

        c = self.contacts
        if c is None or self.state is None:
            return []
        live = [(name, account, settings) for name in leftover.PROVIDERS
                if paid_api_allowed(name, self.s) for account, settings in accounts(name, self.s)
                if _has_key(name, settings)]
        today = self.today()
        if not live or lookup.checked_today(self.state, today):
            return []
        config = c.config()
        months = config.get_int("contacts.cache_months") or int(
            self.s.contacts.get("cache_months", 6))
        renewal = {"hunter": self.s.contacts.get("hunter_renewal_day"),
                   "tomba": self.s.contacts.get("tomba_renewal_day")}
        replies: list[Reply] = []
        rows: list[Any] | None = None
        jobs: list[dict[str, Any]] | None = None
        targets = list(c.reference().companies)
        for name, account, settings in live:
            request = c.request(name)
            try:
                left, renews = leftover.account_balance(name, settings, request, today,
                                                        renewal.get(name))
            except (http.HttpError, ValueError, TypeError) as exc:
                log.warning("%s balance not read for the leftover run: %s", account, exc)
                continue
            if not lookup.leftover_due(self.state, account, left, renews, today):
                continue
            assert renews is not None and left is not None
            if rows is None and self.connections is not None:
                rows = self.connections.rows()
            if jobs is None:
                jobs = [v for _, v in self.repo.query_rows()] if self.repo is not None else []
            spent = leftover.spend(
                name, account, settings, request, left, connections=self.connections,
                connection_rows=rows, targets=targets, contacts=c.contacts, job_rows=jobs,
                today=today, months=months, pause=lambda: c.sleep(lookup.PROSPEO_PAUSE),
                patterns=self.s.contacts.get("title_patterns"))
            lookup.mark_done(self.state, account, renews)
            line = spent.line() + f" New credits on {renews:%d %b}."
            leftover.note_report(self.state, today, [line])
            replies.append(Reply(line))
        return replies

    def referral_mail_tap(self, job_id: str) -> list[Reply]:
        """Adds the connections with an email as Peer contacts of the job (Source Other, a
        Notes line saying LinkedIn connection) and marks them Asked in the table."""
        from jobengine.resume.builder import notion_id

        if self.repo is None or self.contacts is None or self.contacts.contacts is None:
            return [Reply("Contacts are not available in this bot.")]
        job_id = notion_id(job_id)
        values = self.repo.get_values(job_id) or {}
        today = self.today()
        matches = connections.mailable(self._connections_at(values), today)
        if not matches:
            return [Reply("No connection to mail: none has an email, or all were asked in "
                          f"the last {connections.ASKED_DAYS} days.")]
        chosen = self.add_referral_contacts(job_id, values, matches)
        names = ", ".join(m.row.person.name for m in matches)
        return self._then_drafts(Reply(f"Added as contacts of this job: {names}. They are "
                                       "marked Asked in 🤝 LinkedIn Connections."),
                                 job_id, chosen)

    def add_referral_contacts(self, job_id: str, values: dict[str, Any],
                              matches: list[connections.Match]) -> list[Any]:
        """Connections with an email become Peer contacts of the job (Source Other, a Notes
        line saying LinkedIn connection) and are marked Asked in the table."""
        from jobengine.contacts.models import PEER, Chosen

        assert self.contacts is not None and self.contacts.contacts is not None
        today = self.today()
        by_email = {(v.get("Email") or "").strip().lower(): pid
                    for pid, v in self.contacts.contacts.all_rows() if v.get("Email")}
        chosen = []
        for m in matches:
            country = m.country if m.country in ("Poland", "Netherlands", "Ireland") else "Other"
            chosen.append(Chosen(
                name=m.row.person.name, title=m.row.person.position, email=m.email, type=PEER,
                source="Other", country=country,
                notes=f"LinkedIn connection ({m.kind}); referral ask",
                page_id=by_email.get(m.email.lower())))
        contact_finder.write_contacts(self.contacts, job_id, values, chosen, today)
        if self.connections is not None:
            connections.mark_asked(self.connections, matches, today)
        return chosen

    def _then_drafts(self, first: Reply, job_id: str, contacts: list[Any]) -> list[Reply]:
        """The contacts summary with a "Write Gmail drafts" button: drafts are only written
        when you tap it."""
        contact_finder.on_contacts_ready(job_id, contacts)
        if _contact_ids(contacts):  # notes to copy into LinkedIn yourself (feature 12)
            first.buttons = [*first.buttons, ("LinkedIn notes", f"ln:{short_id(job_id)}")]
        if self.mail is not None and _contact_ids(contacts):
            if self.sending():
                first.buttons = [*first.buttons, ("Check and send mails",
                                                  f"dr:{short_id(job_id)}")]
                first.text += ("\nNext: tap Check and send mails (mail mode send: each mail is "
                               "checked and sent only when every check passes).")
            else:
                first.buttons = [*first.buttons, ("Write Gmail drafts",
                                                  f"dr:{short_id(job_id)}")]
                first.text += "\nNext: tap Write Gmail drafts (they are never sent by themselves)."
        return [first]

    def linkedin_notes(self, job_id: str) -> list[Reply]:
        """The "LinkedIn notes" button: a connection note per contact (feature 12)."""
        from jobengine.contacts import linkedin_notes
        from jobengine.resume.builder import notion_id

        if self.repo is None or self.contacts is None or self.contacts.contacts is None:
            return [Reply("Contacts are not available in this bot.")]
        job_id = notion_id(job_id)
        values = self.repo.get_values(job_id) or {}
        wanted = {short_id(cid) for cid in values.get("Contacts") or []}
        rows = [v for pid, v in self.contacts.contacts.all_rows() if short_id(pid) in wanted]
        config = self.deps.config()
        base = self.s.apply_pack.get("linkedin_notes") or {}
        templates = {kind: config.get(f"linkedin.note_{kind}") or base.get(kind)
                     for kind in ("peer", "recruiter", "hiring")}
        me = config.get("linkedin.signature") or self.s.apply_pack.get("linkedin_signature")
        stack = linkedin_notes.stack_words(matched_skills(self.repo.read_body(job_id)))
        text = linkedin_notes.notes(
            rows, role=values.get("Role") or "",
            company=without_region(values.get("Company") or ""),
            link=values.get("URL") or "", me=str(me or ""),
            templates={k: v for k, v in templates.items() if v}, status=values.get("Status"),
            stack=stack)
        return [Reply(text[:MAX_TEXT])]

    # ------------------------------------------------------------ /fetchcontacts

    def applied_on(self, day: date) -> list[tuple[str, dict[str, Any]]]:
        """Jobs you marked I applied on this day, oldest row first."""
        from jobengine.notion_repo import select_filter

        assert self.repo is not None
        return [(pid, values) for pid, values in
                self.repo.query_rows(select_filter("Status", "Applied"))
                if values.get("Applied date") == day]

    def next_command(self) -> list[Reply]:
        """/next: today's steps in order, what is done and what to do now (9 Oct)."""
        from jobengine import next_steps
        from jobengine.sweep.runner import LAST_SUMMARY

        if self.repo is None:
            return [Reply(NO_TARGET)]
        today = self.today()
        last = self.state.get(LAST_SUMMARY) or {}
        counts = work_counts(self.repo, self.state)  # F26-02: the same numbers as /status
        applied = self.applied_on(today) if self.contacts is not None else []
        state = next_steps.DayState(
            fetched_today=last.get("at") == today.isoformat(),
            unscreened=counts.to_screen, waiting_jd=counts.waiting_jd,
            pending=counts.ready, applied_today=len(applied),
            contacts_done=bool(applied) and all(v.get("Contacts") for _, v in applied),
            also=tuple(self._also_due(today)))
        return [Reply(next_steps.checklist(state))]

    def _also_due(self, today: date) -> list[str]:
        """/next: the weekly and monthly steps that are due (27 Oct, Command guide)."""
        from jobengine import next_steps
        from jobengine.track import health_report

        out = next_steps.periodic_due(self.state, today)
        if self.strategy is not None and strategy_runner.open_review(self.strategy):
            out.append("/update: strategy tips wait for your Adopt or Reject")
        else:
            gate = health_report.gate_days(self.deps.config(), today, self.state, self.s)
            if gate is not None and gate <= health_report.GATE_SOON_DAYS:
                out.append("/update: the monthly strategy review, "
                           + (f"/fetch closes in {gate} day(s)" if gate > 0
                              else "/fetch is blocked until it is done"))
        when, _count = connections.last_import(self.state)
        if when is not None and (today - when).days >= connections.REFRESH_DAYS:
            out.append("LinkedIn export: send the new Connections zip to the bot (/connections)")
        return out

    def note_command(self, command: str | None) -> None:
        """Remember when you last used /stats, /gaps or /keywords (for /next)."""
        from jobengine import next_steps

        if command:
            next_steps.mark_used(self.state, command, self.today())

    def fetch_contacts_command(self) -> list[Reply]:
        """/fetchcontacts: what a run for today's applied jobs would do, and a Go button.
        Nothing is looked up or written before you tap Go."""
        if self.contacts is None or self.mail is None or self.repo is None:
            return [Reply("Contact lookup and Gmail drafts are not available in this bot.")]
        today = self.today()
        jobs = self.applied_on(today)
        if not jobs:
            return [Reply(f"No job is marked I applied today ({today.isoformat()}). Tap I "
                          "applied under a job first.")]
        saved = [(pid, v) for pid, v in jobs if v.get("Contacts")]
        lines = [f"Applied today ({today.isoformat()}): {len(jobs)} job(s)."]
        for _pid, values in jobs:
            count = len(values.get("Contacts") or [])
            what = f"{count} saved contact(s)" if count else "needs a lookup"
            if _agency(values):
                what = "agency post, no cold mails"
            lines.append(f"- {values.get('Company')}, {values.get('Role')}: {what}")
        need = len(jobs) - len(saved)
        if need:
            lines.append(f"{need} job(s) need a lookup: the Contacts cache and the job posting "
                         "first, then the paid providers (/credits shows what is left).")
            if not paid_api_allowed("apollo", self.s):
                lines.append(f"Contact lookups: {contact_lookups(self.s)}.")
        if self.sending():
            lines.append("Mail mode is send: each mail is checked and sent (in the "
                         "recipient's morning) only when every check passes.")
        else:
            lines.append("Then Gmail drafts with the resume attached (never sent by "
                         "themselves). Drafts already written are skipped.")
        lines.append("Tap Go to start.")
        return [Reply("\n".join(lines), [("Go", f"fx:{today.isoformat()}")])]

    def fetch_contacts_tap(self, day: str) -> list[Reply]:
        """fx:<date>: contacts, then drafts, for every job applied on that day. One short line
        per job as it goes, then a summary."""
        if self.contacts is None or self.mail is None or self.repo is None:
            return [Reply("Contact lookup and Gmail drafts are not available in this bot.")]
        try:
            when = date.fromisoformat(day)
        except ValueError:
            return [Reply("That button is no longer valid. Send /fetchcontacts.")]
        if when != self.today():
            return [Reply("That list was for another day. Send /fetchcontacts again.")]
        from jobengine.outreach import planner

        jobs = self.applied_on(when)
        out: list[Reply] = []

        def emit(reply: Reply) -> None:
            if self.notify is None:
                out.append(reply)
            else:
                self.notify(reply)

        drafted, dry = 0, False
        none: list[str] = []
        waiting: list[str] = []
        failed: list[str] = []
        agency: list[str] = []
        c = self.contacts
        for index, (job_id, values) in enumerate(jobs, 1):
            job = f"{values.get('Company')}, {values.get('Role')}"
            emit(Reply(f"{index}/{len(jobs)} {job}..."))
            if _agency(values):
                emit(Reply(f"{job}: a recruitment agency's post, no cold mails (apply through "
                           "the agency; /contacts <job> if you still want them)."))
                agency.append(job)
                continue
            if not values.get("Contacts"):
                planner.force(c.state, c.config(), job_id, c.today(),
                              self.usable_providers())  # still counted
                found = contact_finder.find_contacts(c, job_id)
                if found.status == "waiting_domain":
                    emit(_contacts_reply(found))  # answer it; then tap Write Gmail drafts
                    waiting.append(job)
                    continue
                if found.status != "done" or not _contact_ids(found.contacts):
                    emit(Reply(found.message[:MAX_TEXT]))
                    none.append(job)
                    continue
                contact_finder.on_contacts_ready(job_id, found.contacts)
            result = mail_drafter.create_drafts(self.mail, job_id)
            if self.sending() and result.ok and result.drafted:
                emit(Reply(mail_sender.send_checked(self.mail, self.state, result)
                           .message[:MAX_TEXT]))
            else:
                emit(Reply(result.message[:MAX_TEXT]))
            dry = dry or result.dry_run
            if result.ok:
                drafted += len(result.drafted)
            else:
                failed.append(job)
        mails = "mail(s) checked for sending" if self.sending() else "Gmail draft(s)"
        lines = [f"Done: {len(jobs)} job(s) applied today, {drafted} {mails}."]
        if dry:
            lines[0] += " DRY RUN: nothing was created in Gmail."
        if none:
            lines.append("No contacts found: " + "; ".join(none))
        if waiting:
            lines.append("Waiting for the email domain (answer the question, then tap Write "
                         "Gmail drafts): " + "; ".join(waiting))
        if failed:
            lines.append("Drafts not written (see the message above): " + "; ".join(failed))
        if agency:
            lines.append("Agency posts, no cold mails: " + "; ".join(agency))
        return [*out, Reply("\n".join(lines))]

    def contacts_command(self, args: str) -> list[Reply]:
        """/contacts <url or id>: the job's contacts and your LinkedIn connections there. A
        job link not in Job Opportunities is saved first (Phase 12 request 1, 28 Oct): a
        company page is read; a LinkedIn link (never opened) needs the company and country
        after it (request 2)."""
        if self.contacts is None or self.repo is None:
            return [Reply("Contact lookup is not available in this bot.")]
        if not args.strip():
            return [Reply(f"{self.contacts_overview()}\n\n{CONTACTS_USAGE}")]
        url, rest = jd_capture.parse_jd_command(args.strip())
        row = find_row(self.repo, url or args.strip())
        if row is None and url is not None:
            saved, replies = self._save_job_for_contacts(url, rest)
            if saved is None:
                return replies
            return [*replies, *self.outreach_tap(saved)]
        if row is None:
            return [Reply(f"No Job Opportunities row found for {args.strip()}\n"
                          f"{CONTACTS_USAGE}")]
        return self.outreach_tap(row.page_id)  # your explicit ask: paid lookup, counted

    def contacts_overview(self) -> str:
        """/contacts with no job (Phase 12 P12-11, 28 Oct): the Contacts table in numbers."""
        from jobengine.track.status import CONTACT_FINAL, CONTACT_ORDER

        c = self.contacts
        table = c.contacts if c is not None else None
        if table is None:
            return "Contacts: the table is not available here."
        rows = [v for _, v in table.all_rows()]
        counts = {s: sum(1 for v in rows if v.get("Status") == s)
                  for s in (*CONTACT_ORDER, *CONTACT_FINAL)}
        monday = self.today() - timedelta(days=self.today().weekday())

        def this_week(key: str) -> int:
            return sum(1 for v in rows if str(v.get(key) or "")[:10] >= monday.isoformat())

        parts = [f"{n} {s}" for s, n in counts.items() if n]
        return (f"Contacts: {len(rows)} in Notion" + (f" ({', '.join(parts)})" if parts else "")
                + f".\nThis week (from Monday {monday:%d %b}): {this_week('Date found')} found, "
                f"{this_week('Last contacted')} mailed.")

    def _save_job_for_contacts(self, url: str, rest: str) -> tuple[str | None, list[Reply]]:
        """A new Job Opportunities row (Status New, not screened) for /contacts, or None and
        why not. LinkedIn and sites that block the bot are never opened: their company and
        country come from your message ("<company>, <country>[, <role>]")."""
        assert self.repo is not None
        host = (urlsplit(url).hostname or "").lower()
        typed = add_link.parse_company_country(rest, Rules.from_config(self.s.sweep))
        if "linkedin" in host or http.host_in(host, blocked_hosts(self.s)):
            if typed is None:
                return None, [Reply(CONTACTS_LINKEDIN.format(host=host, url=url))]
            company, country, role = typed
            board = "LinkedIn" if "linkedin" in host else "Company site"
            page_id = self._add_row(add_link.PageJob(url, title=role, company=company,
                                                     location=country),
                                    url, country, None, board=board)
            return page_id, [Reply(f"Saved {company}, {role} ({country}) as a new job (not "
                                   "screened; the bot never opens that site). Finding "
                                   "contacts and your LinkedIn connections there...")]
        self.say(Reply("Reading the job page..."))
        try:
            gh = self._greenhouse_job(url)
            final, page = (url, "") if gh is not None else self._read_add_page(url)
            if gh is None and add_link.closed_board_page(final):
                raise JobClosed(url)
        except JobClosed:
            return None, [Reply(JOB_CLOSED.format(url=url))]
        except http.HttpError as exc:
            if typed is not None:
                company, country, role = typed
                page_id = self._add_row(add_link.PageJob(url, title=role, company=company,
                                                         location=country),
                                        url, country, None)
                return page_id, [Reply(f"The page did not open ({exc}); saved {company}, "
                                       f"{role} ({country}) from your message.")]
            return None, [Reply(f"Could not open the job page ({exc}). Send /contacts {url} "
                                "<company>, <country> to find contacts without it.")]
        job = gh or self._page_job(url, final, page)
        if gh is None and "/embed/" in final:
            final = url  # 6-01: a script page sent the bot to the board, keep the job link
        rules = Rules.from_config(self.s.sweep)
        country, city = place(job.location, rules)
        if country is None and job.description:
            country, city = place(job.description[:ADD_PLACE_CHARS], rules)
        if typed is not None:  # what you typed wins over the page
            job = replace(job, company=typed[0], title=job.title or typed[2])
            country, city = typed[1], city if country == typed[1] else None
        if not job.company or country not in add_link.COUNTRIES:
            missing = "company" if not job.company else "country (Poland, Netherlands or Ireland)"
            return None, [Reply(f"The page does not show the job's {missing}. Send /contacts "
                                f"{url} <company>, <country> instead.")]
        row = self._find(final)
        if row is not None:
            return row.page_id, []
        page_id = self._add_row(replace(job, title=job.title or "the role"), final, country,
                                city)
        size = int(self.s.screening.get("block_chars", 2000))
        if job.description:
            text = job.description
            self.repo.append_body(page_id, ["Description source: /contacts (full)",
                                            *textblocks.chunks(textblocks.tidy(text), size)])
        where = ", ".join(p for p in (city, country) if p)
        return page_id, [Reply(f"Saved {job.company}, {job.title or 'the role'} ({where}) as "
                               "a new job (not screened: /add <link> screens it and builds "
                               "the resume). Finding contacts...")]

    def credits(self) -> list[Reply]:
        """/credits: each provider's counter, when it was updated, and whether its key is set."""
        from jobengine.contacts.credits import (
            PROVIDERS,
            SECOND,
            account_label,
            monthly_reset,
            parse_counter,
        )

        config = (self.contacts.config if self.contacts else self.deps.config)()
        keys = {"apollo": self.s.apollo_api_key, "hunter": self.s.hunter_api_key,
                "snov": self.s.snov_client_id and self.s.snov_client_secret,
                "prospeo": self.s.prospeo_api_key,
                "tomba": self.s.tomba_api_key and self.s.tomba_api_secret,
                "apollo_2": self.s.apollo_api_key_2, "hunter_2": self.s.hunter_api_key_2,
                "snov_2": self.s.snov_client_id_2 and self.s.snov_client_secret_2,
                "prospeo_2": self.s.prospeo_api_key_2,
                "tomba_2": self.s.tomba_api_key_2 and self.s.tomba_api_secret_2}
        lines = ["Provider credits (reset on the 1st):"]
        for provider in (*PROVIDERS, *SECOND):
            key = f"credits.{provider}"
            if provider in SECOND and not keys[provider] and not config.get(key):
                continue  # no second account for this provider
            counter = parse_counter(config.get(key), config.updated(key))
            updated = config.updated(key)
            if counter:
                reset = monthly_reset(counter, self.today())
                value = reset.text() + (" (reset for this month)" if reset.used != counter.used
                                        else "")
            elif provider in SECOND:
                value = f"no Config {key} row (counted per run only)"
            else:
                value = config.get(key) or "not set"
            if not keys[provider]:
                # P28 / F25-34: "Apollo: 0 / 75 per month, no key" read like 0 left while
                # /outreach said 75 left; with no key nothing is asked or spent here.
                lines.append(f"{account_label(provider)}: not asked here (no key)")
                continue
            when = f", updated {updated.isoformat()}" if updated else ""
            lines.append(f"{account_label(provider)}: {value}{when}, key set")
        lines.append(f"Contact lookups: {contact_lookups(self.s)}.")
        if paid_api_allowed("hunter", self.s):
            # 22 Oct: the counters above are the bot's own count (only simulated on the PC);
            # the providers' own numbers are the truth.
            from jobengine.contacts import balance
            from jobengine.contacts.finder import providers_off
            from jobengine.contacts.providers.base import real_request

            lines += ["", "Real credits left (asked from each provider now, free):",
                      *balance.lines(self.s, lambda name: real_request(self.s),
                                     providers_off(self.s, config))]
        return [Reply("\n".join(lines))]

    def domain_answer(self, replied_to: str, text: str) -> list[Reply] | None:
        """An answer to "What is the email domain for ...? Ref JOB-xxxxxxxx": a Telegram
        reply to it, a tapped domain button, or (domain_text) the domain sent on its own."""
        if self.contacts is None or "Ref JOB-" not in replied_to:
            return None
        answer = contact_finder.answer_domain(self.contacts, replied_to, text)
        if answer is None:
            return None
        if isinstance(answer, str):
            return [Reply(answer)]
        if answer.status == "done":
            return self._then_drafts(Reply(answer.message), answer.job_id, answer.contacts)
        return [Reply(answer.message)]

    def domain_text(self, text: str) -> list[Reply] | None:
        """A plain message that is only a domain, while a domain question is open (Phase 6:
        the answer did not count unless sent as a Telegram reply)."""
        word = text.strip()
        if self.contacts is None or not contact_finder.looks_like_domain(word):
            return None
        asked = contact_finder.open_question(self.contacts.state)
        if asked is None:
            return None
        return self.domain_answer(f"Ref {asked['ref']}", word)

    def domain_tap(self, arg: str) -> list[Reply]:
        """A domain button under the question: dm:JOB-xxxxxxxx:example.com."""
        ref, _, domain = arg.partition(":")
        replies = self.domain_answer(f"Ref {ref}", domain)
        return replies or [Reply("That domain question is no longer open.")]

    # ------------------------------------------------------------ drafts (Module 06)

    def sending(self) -> bool:
        """Mail mode "send" (/mailmode): drafts that pass every check are sent."""
        return mail_sender.mode(self.state) == mail_sender.SEND

    def drafts(self, job_id: str, ids: list[str] | None = None,
               send: bool = True) -> list[Reply]:
        """Write the job's Gmail drafts; in mail mode send they are checked and sent, unless
        `send` is False (/drafts only writes drafts, Phase 12 P12-04, 28 Oct)."""
        assert self.mail is not None
        result = mail_drafter.create_drafts(self.mail, job_id, ids)
        if send and self.sending() and result.ok and result.drafted:
            sent = mail_sender.send_checked(self.mail, self.state, result)
            return [Reply(sent.message[:MAX_TEXT])]
        message = result.message
        if result.drafted:
            values = (self.repo.get_values(job_id) if self.repo else None) or {}
            message += tips_mod.lines("Outreach tips",
                                      self.tips(tips_mod.OUTREACH, values.get("Country")))
        return [Reply(message[:MAX_TEXT])]

    def on_holiday(self) -> bool:
        """/pause is on (Autopilot I8): nothing is approved or sent by itself."""
        from jobengine.track import holiday

        return holiday.active(self.state, self.tracking_now().date()) is not None

    def pause_command(self, args: str) -> list[Reply]:
        from jobengine.track import holiday

        return [Reply(holiday.pause(self.state, args, self.tracking_now().date()))]

    def resume_command(self) -> list[Reply]:
        from jobengine.screen import schedule
        from jobengine.track import holiday

        return [Reply(holiday.resume(self.state, self.tracking_now().date(),
                                     autopilot=schedule.plan(self).on))]

    def mail_queue_tick(self) -> list[Reply]:
        """Every few minutes: send one queued mail whose recipient's morning has come."""
        if self.mail is None or not self.sending() and not mail_timing.load(self.state):
            return []
        if self.on_holiday():  # the queue waits for you (I8)
            return []
        text = mail_sender.send_due(self.mail, self.state)
        return [Reply(text[:MAX_TEXT])] if text else []

    def mailqueue_command(self) -> list[Reply]:
        if self.mail is None:
            return [Reply("Gmail drafts are not available in this bot.")]
        return [Reply(mail_sender.queue_text(self.mail, self.state)[:MAX_TEXT])]

    def mailmode_command(self, args: str) -> list[Reply]:
        return [Reply(mail_sender.mode_command(self.state, args, self.mail))]

    def drafts_command(self, args: str) -> list[Reply]:
        """/drafts <job>: retry drafting for a job (drafts already made are skipped). It never
        sends, also in mail mode send."""
        if self.mail is None or self.repo is None:
            return [Reply("Gmail drafts are not available in this bot.")]
        if not args.strip():
            return [Reply("Send /drafts <job URL or page id>.")]
        row = find_row(self.repo, args.strip())
        if row is None:
            return [Reply(f"No Job Opportunities row found for {args.strip()}")]
        replies = self.drafts(row.page_id, send=False)
        if self.sending():
            replies.append(Reply("Mail mode is send, but /drafts only writes drafts: check "
                                 "them in Gmail and send them yourself. Mails go out by "
                                 "themselves only after Find contacts and Check and send mails."))
        return replies

    def fetchreport_command(self, args: str = "") -> list[Reply]:
        """/fetchreport [word]: where the postings of the last /fetch went, per source, and
        the dropped jobs by reason (FETCH 10)."""
        from jobengine.sweep.models import LossReport
        from jobengine.sweep.runner import LAST_REPORT, SOURCE_LABELS

        value = self.state.get(LAST_REPORT)
        if not value:
            return [Reply("No /fetch has run yet (or it ran before this report existed). "
                          "Send /fetch first.")]
        report = LossReport.from_state(value)
        word = args.strip()
        when = str(value.get("at") or "?")
        if word.lower() == "sources":  # 13 Nov (fetch idea 4); its own answer since 23 Nov
            return [Reply(self._sources_text()[:MAX_TEXT])]
        if word:
            return [Reply(report.report_text(dict(SOURCE_LABELS), when, word)[:MAX_TEXT])]
        # 23 Nov, your ask: a short overview; the jobs come with a word or a button. Telegram's
        # / menu cannot suggest the words after a command: one button per big reason opens it
        # instead (1 Oct test R3).
        buttons = [(f"{reason} ({n})", f"fr:{reason}"[:60])
                   for reason, n in report.reasons()[:REPORT_BUTTONS]]
        buttons.append(("Each source, all time", "fr:sources"))
        return [Reply(report.overview_text(dict(SOURCE_LABELS), when)[:MAX_TEXT], buttons)]

    def _sources_text(self) -> str:
        """Each source's jobs in Notion: found, approved, applied, answered (FETCH 11)."""
        from jobengine.track.stats import board_text

        if self.repo is None:
            return NO_TARGET
        try:
            text = board_text(v for _pid, v in self.repo.query_rows())
        except Exception:
            log.warning("each source's results not read", exc_info=True)
            return "Each source's results could not be read from Notion now: try again later."
        return text or "No jobs in Notion yet."

    def alertcheck_command(self) -> list[Reply]:
        """/alertcheck: the alert emails the next /fetch reads and the jobs in each."""
        from jobengine.sweep import fakes
        from jobengine.sweep.sources import gmail_alerts

        fake = isinstance(self.repo, FakeJobsRepo)
        text = gmail_alerts.check(self.s, fakes.gmail_messages if fake else None)
        return [Reply(text[:MAX_TEXT])]

    def gaps_command(self, limit: int = 15) -> list[Reply]:
        """Skills jobs asked for that you do not have yet, most common first (from the
        Gaps column that screening and resume building fill)."""
        if self.repo is None:
            return [Reply(NO_TARGET)]
        counts: dict[str, list[str]] = {}
        names: dict[str, str] = {}
        rows = 0
        per_job: list[list[str]] = []
        ref = self.reference()
        owned: dict[str, str] = {}  # gaps of old screenings you have now (casefold -> name)
        for _pid, values in self.repo.query_rows():
            gaps = []
            for raw in split_gaps(values.get("Gaps")):
                if raw.casefold() in NO_GAP:
                    continue
                # F25-03, P9: "Strong experience with Azure Cloud" -> Azure Cloud; "Istio or
                # Linkerd" -> both; a field, a soft skill or a sentence -> nothing
                for g in requirement_skills(raw, pairs=True):
                    # 3 Dec (Phase 24): Microsoft Azure, CloudFormation and GitLab were ranked
                    # (and AZ-104 planned on them) although Skills Inventory backs them now.
                    if owned_gap(ref, g):
                        owned.setdefault(g.casefold(), shown_gap(g, ref))  # F27-09: capital
                        continue
                    gaps.append(g)
            if not gaps:
                continue
            rows += 1
            # F26-13 (7 Dec, Full test 1 D-09): "AWS certification" and "AWS certifications",
            # "Azure Kubernetes Service" and "... (AKS)" were two gaps; the register name
            # ("OPTIVEUM SPÓŁKA Z OGRANICZONĄ ODPOWIEDZIALNOŚCIĄ") and "(unknown)" were shown.
            company = short_company(values.get("Company") or "")
            for g in gaps:
                key = gap_key(g)
                if len(g) > len(names.get(key, "")):
                    names[key] = shown_gap(g, ref)  # the fuller name: with its acronym
            per_job.append(list(dict.fromkeys(gap_key(g) for g in gaps)))
            for gap in dict.fromkeys(gap_key(g) for g in gaps):
                counts.setdefault(gap, []).append(company)
        if not counts and owned:
            return [Reply("No gaps left: every gap screening recorded is a skill you have now "
                          "(Skills Inventory or Term Map).")]
        if not counts:
            return [Reply("No gaps recorded yet. Screening and resume building add them.")]
        per_job = [[names[k] for k in keys] for keys in per_job]
        ranked = sorted(counts.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:limit]
        lines = [f"Skill gaps across {rows} jobs (most common first):"]
        for i, (key, companies) in enumerate(ranked, 1):
            known = [c for c in companies if c and c not in ("(unknown)", "?")]
            named = list(dict.fromkeys(known[:3]))
            shown = ", ".join(named) or "company not known"
            more = f" +{len(companies) - len(named)}" if named and len(companies) > len(named) \
                else ""
            jobs = f"{len(companies)} job{'s' if len(companies) != 1 else ''}"
            lines.append(f"{i}. {names[key]}: {jobs} ({shown}{more})")
        lines += learning.plan(per_job, self.s.learning.get("certificates") or {})
        if owned:
            shown = ", ".join(sorted(owned.values(), key=str.casefold)[:6])
            more = f" and {len(owned) - 6} more" if len(owned) > 6 else ""
            lines.append(f"Left out, you have them now (Skills Inventory or Term Map): "
                         f"{shown}{more}.")
        lines.append("")
        lines.append("Learned one? Add it to Skills Inventory as Hands-on or Production: "
                     "screening and resumes then count it as yours.")
        replies = [Reply("\n".join(lines)[:MAX_TEXT])]
        if self.add_skill is not None:
            replies += self._skill_buttons([names[key] for key, _ in ranked])
        return replies

    def connections_command(self) -> list[Reply]:
        """/connections: when the LinkedIn connections were last updated and how to update."""
        return [Reply(connections.status(self.state, self.today(),
                                         self.connections is not None))]

    def connections_file(self, name: str, data: bytes) -> list[Reply]:
        """Your LinkedIn export (zip or Connections.csv), sent to the bot as a file."""
        if self.connections is None:
            return self.connections_command()

        def say(text: str) -> None:
            if self.notify is not None:
                self.notify(Reply(text))

        return [Reply(connections.run_import(self.connections, self.state, data, name,
                                             self.today(), say))]

    def connections_reminder(self) -> list[Reply]:
        """The monthly reminder to send a new export (once a week while it is due)."""
        if self.connections is None:
            return []
        text = connections.reminder(self.state, self.today())
        return [Reply(text)] if text else []

    def keywords_command(self) -> list[Reply]:
        """/keywords: the tools your best jobs name most, against your LinkedIn profile text
        (feature 8)."""
        if self.repo is None:
            return [Reply(NO_TARGET)]
        best = [(pid, v) for pid, v in self.repo.query_rows()
                if v.get("Status") in keywords_report.BEST]
        best.sort(key=lambda row: str(row[1].get("First seen") or ""), reverse=True)
        jobs = []
        for pid, _values in best[:keywords_report.MAX_JOBS]:
            jd, _kind = description(self.repo.read_body(pid))
            if jd:
                found = self.ranker().keywords(jd)
                ref = self.reference()  # F26-09: "GCP", "Go", one entry for go and golang
                jobs.append((tool_names(found.have, ref), tool_names(found.missing)))
        config = self.deps.config()
        profile = " ".join(str(config.get(k) or "") for k in keywords_report.PROFILE_KEYS)
        same = keywords_report.aliases(self.reference().term_map)
        return [Reply(keywords_report.report(jobs, profile, same)[:MAX_TEXT])]

    def _skill_buttons(self, gaps: list[str]) -> list[Reply]:
        """One small message per short gap name with Hands-on and Production buttons (your
        idea of 5 Oct): only you decide which skills you have and at which level."""
        ref = self.reference()
        out: list[Reply] = []
        for name in gaps:
            data = f"gs:p:{name}"
            if (len(name.split()) > MAX_SKILL_WORDS or len(data.encode()) > 64
                    or ref.lookup(name) is not None):
                continue  # a sentence, not a skill name; or already yours
            out.append(Reply(f"{name}: do you have it?",
                             [("Hands-on", f"gs:h:{name}"), ("Production", data)]))
            if len(out) >= MAX_SKILL_BUTTONS:
                break
        if out:
            out.insert(0, Reply("Tap Hands-on (projects or labs) or Production (used at work) for "
                                "a skill you already have. Skip the ones you do not."))
        return out

    def skill_tap(self, arg: str) -> list[Reply]:
        code, _, name = arg.partition(":")
        level = {"h": "Hands-on", "p": "Production"}.get(code)
        if self.add_skill is None or not level or not name:
            return [Reply("That button is no longer valid. Send /gaps.")]
        known = self.reference().lookup(name)
        if known is not None and known.kind != SIMILAR:  # RESUME-14: you may really have it
            return [Reply(f"{name} is already in your skills.")]
        try:
            self.add_skill(name, level, f"Added from /gaps on {self.today().isoformat()}.")
        except http.HttpError as exc:
            return [Reply(f"Could not add {name} to Skills Inventory: {exc}")]
        self._reference = None  # screening and resumes see it at once
        return [Reply(f"Added {name} to Skills Inventory as {level}. Screening, /pending cards "
                      "and resumes count it from now on. Category and Where used can be filled "
                      "in Notion.")]

    def correction(self, replied_to: str, text: str) -> list[Reply] | None:
        """A reply to a preview ("Ref RL-xxxxxxxx" in it) builds the next revision. None when
        the replied-to message is not a preview."""
        if self.resume is None or "Ref RL-" not in replied_to:
            return None
        self.state.delete(REBUILD_KEY)
        log_id = resume_builder.find_log_by_ref(self.resume, replied_to)
        job_id = resume_builder.job_for_log(self.resume, log_id) if log_id else None
        if not job_id:
            return [Reply("That resume preview is no longer in Resume Log.")]
        values = (self.repo.get_values(job_id) if self.repo else None) or {}
        return self.on_job_approved(job_id, values, correction=text.strip(), force=True)

    # ------------------------------------------------------------ tracking (Module 07)

    def report_problem(self, said: str, replied: dict[str, Any] | None) -> str:
        """S2 (23 Nov): your "wrong: ..." reply or /bug, one Error Log row with the message."""
        from jobengine.track import reports

        return reports.save(self.error_log_table, self.tracking_now, said, replied)

    def tracking_now(self) -> datetime:
        """Now, with the configured UTC offset (default +05:30) when the clock is naive."""
        now = (self._track_now or self.now)()
        if now.tzinfo is not None:
            return now
        return now.replace(tzinfo=tracking_zone(self.s))

    def _no_track(self) -> list[Reply] | None:
        return [Reply("Tracking is not available in this bot.")] if self.track is None else None

    def report_replies(self, report: DailyReport) -> list[Reply]:
        if report.ok:  # Phase 23 1-08: each good daily check (07:30, 21:30, /today) pings too
            self.heartbeat(True)
        from jobengine.track import run_log

        # S10: the counts and what needs you here, the full check in its Run Log page.
        replies = [Reply(run_log.brief(report.text(), report.short_text())[:MAX_TEXT])]
        replies += [Reply(card.text[:MAX_TEXT], card.buttons) for card in report.cards]
        replies += self.add_applied_companies(report.applied_jobs)
        if report.retention is not None:
            replies.append(Reply(report.retention.text, report.retention.buttons))
        return replies

    def today_command(self) -> list[Reply]:
        """/today: the daily check now."""
        if self.track is None:
            return self._no_track() or []
        self.say(Reply("Running the daily check..."))
        return self.report_replies(track_runner.run_daily(self.track, self.tracking_now()))

    def tracking_tick(self, force: bool = False) -> list[Reply]:
        """Every few minutes: the daily check by itself at 07:30 and 21:30 (track/timed.py).
        `force` (/runnow daily, AUTO-MON-02): now, and today's checks still come."""
        from jobengine.track import daily_report, timed

        if self.track is None:
            return []
        config = self.deps.config()
        now = self.tracking_now()
        local = daily_report.local(now, config)
        at = local.time() if force else timed.due(config, self.state, local)
        if at is None:
            return []
        if not force:
            timed.mark(self.state, local.date(), at)
        return self.daily_check_replies(track_runner.run_daily(self.track, now), at)

    def daily_check_replies(self, report: DailyReport, at: Any) -> list[Reply]:
        """A scheduled daily check. S12: a quiet morning check (07:30) sends nothing, the
        morning message already said what today holds; its Run Log row keeps the check."""
        from jobengine.track import morning, run_log

        if (morning.is_on(self.deps.config()) and morning.morning(at)
                and morning.quiet(report)):
            if report.ok:
                self.heartbeat(True)
            run_log.details([report.text()])
            return []
        return self.report_replies(report)

    def reply_ping_tick(self) -> list[Reply]:
        """Every few minutes: ping new replies from contacts and employers (track/ping.py).
        A Gmail or Notion failure is only logged: the daily check reports token problems."""
        from jobengine.track import ping

        if self.track is None:
            return []
        now = self.tracking_now()
        if not ping.due(self.track, now):
            return []
        try:
            pings = ping.check_pings(self.track, now)
        except Exception as exc:
            log.warning("reply check failed: %s", exc)
            return self._token_alert(str(exc), now.date())
        texts = [p.text for p in pings]
        day_ledger.count("replies", len(texts))
        if any(ping.INTERVIEW_HINT in text for text in texts):
            extra = tips_mod.lines("Interview tips", self.tips(tips_mod.INTERVIEW, None))
            texts = [text + extra if ping.INTERVIEW_HINT in text else text for text in texts]
        out: list[Reply] = []
        for p, text in zip(pings, texts, strict=True):
            buttons: list[tuple[str, str]] = []
            if p.answer is not None and self.mail is not None:
                key = self._keep_answer(p.answer)
                buttons = [("✉️ Send in their morning", f"ym:{key}"), ("Send now", f"yn:{key}")]
            out.append(Reply(text[:MAX_TEXT], buttons))
            if p.interview and p.job_id:
                out += self.auto_prep(p.job_id, now.date())
        return out

    def _keep_answer(self, answer: dict[str, str]) -> str:
        """The draft answer under a reply ping, kept for its buttons (the last 30)."""
        key = hashlib.sha1((answer.get("message_id") or answer.get("thread_id") or "")
                           .encode()).hexdigest()[:10]
        kept = dict((self.state.get(ANSWERS_KEY) or {}).get("items") or {})
        kept[key] = answer
        self.state.set(ANSWERS_KEY, {"items": dict(list(kept.items())[-30:])})
        return key

    def answer_tap(self, action: str, key: str) -> list[Reply]:
        """ym: the draft answer as a Gmail draft, sent in the recipient's morning; yn: now.
        Both after the same checks as every mail (5 Nov, the autopilot timetable)."""
        from jobengine.mail import compose as mail_compose
        from jobengine.safety import gmail_write_allowed, route_recipients
        from jobengine.track.followup import reply_subject

        kept = dict((self.state.get(ANSWERS_KEY) or {}).get("items") or {})
        answer = kept.get(key)
        if answer is None or self.mail is None:
            return [Reply("This draft answer is no longer kept: answer in Gmail yourself.")]
        config = self.mail.config()
        to, _cc, subject = route_recipients([answer["to"]], [],
                                            reply_subject(answer.get("subject") or ""), self.s)
        sig = mail_compose.signature(config)
        mail = mail_compose.compose(to[0], subject, answer["draft"], sig, None)
        if answer.get("message_id"):
            mail.message["In-Reply-To"] = answer["message_id"]
            mail.message["References"] = answer["message_id"]
        if not gmail_write_allowed(self.s):
            return [Reply(f"DRY RUN: would write your answer to {answer['name']} as a Gmail "
                          "draft and send it" + (" now." if action == "yn" else
                                                 " in their morning."))]
        draft = self.mail.gmail().create_draft(mail.raw(), thread_id=answer["thread_id"])
        kept.pop(key, None)
        self.state.set(ANSWERS_KEY, {"items": kept})
        first = sig.text.strip().splitlines()[0] if sig.text.strip() else ""
        now = self.mail.now()
        window = mail_timing.window(self.s.mail, config)
        country = answer.get("country") or ""
        at = (mail_timing.next_start(window, country, now) if window.enabled and action == "ym"
              else mail_timing.aware(now))
        item = mail_timing.QueueItem(
            draft_id=draft.draft_id, job_id=answer.get("job_id") or "",
            page_id=answer.get("page_id") or "", name=answer["name"], to=to[0],
            subject=subject, template="reply", thread_id=answer["thread_id"], country=country,
            signature=first, due=at.astimezone(UTC).isoformat(),
            rank=mail_timing.rank_of("reply", None))
        if action == "yn":
            return [Reply(mail_sender.send_item(self.mail, self.state, config, now, item,
                                                when="now, as you asked")[:MAX_TEXT])]
        mail_timing.add(self.state, item)
        when = ("at the next queue check (their morning is now)"
                if mail_timing.inside(window, country, now) or not window.enabled
                else mail_timing.when_text(at))
        return [Reply(f"Your answer to {answer['name']} is a Gmail draft in the same thread "
                      f"(edit it there if you like). It goes {when}, after the same checks "
                      "(/mailqueue).")]

    def auto_prep(self, job_id: str, today: date) -> list[Reply]:
        """Autopilot D: a reply about an interview or a call comes with the /prep pack for
        that job, once a day per job (one AI call; a failure only loses the pack)."""
        done = dict(((self.state.get(AUTO_PREP_KEY) or {}).get("jobs")) or {})
        if done.get(job_id) == today.isoformat():
            return []
        if isinstance(self._interview_job(job_id, ""), Reply):
            # 17 Nov, a simulated autopilot day: a reply whose job is gone from Notion sent
            # "Prepare for it now:" and then "No Job Opportunities row found". The ping is
            # enough; /prep <job> still works by hand.
            log.info("auto /prep skipped: no job row for %s", job_id)
            return []
        try:
            replies = self.prep_command(job_id)
        except Exception as exc:  # the ping still comes
            log.warning("auto /prep failed for %s: %s", job_id, exc)
            return []
        done[job_id] = today.isoformat()
        recent = sorted(done.items(), key=lambda kv: kv[1])[-50:]
        self.state.set(AUTO_PREP_KEY, {"jobs": dict(recent)})
        return [Reply("\U0001F3AF Prepare for it now:"), *replies]

    # ------------------------------------------------------------ daily report (H1, H3)

    def daily_report_text(self, short: bool = False) -> str:
        """/report and the evening report: what the bot did today (track/daily_report.py).
        `short`: the Telegram message (S10), the full one goes to the Run Log page."""
        return self.daily_report_texts()[1 if short else 0]

    def daily_report_texts(self) -> tuple[str, str]:
        """The daily report, full and short (S10), from one read."""
        from jobengine import gmail_renew
        from jobengine.contacts.credits import CreditBook
        from jobengine.screen import schedule
        from jobengine.track import costs, daily_report

        config = self.deps.config()
        today = daily_report.local(self.tracking_now(), config).date()
        waiting: list[str] = []
        if self.repo is not None:
            try:
                no_jd = waiting_for_jd(self.repo, self.state)
                recent = sum(1 for r in no_jd if jd_recent(r, self.today()))  # as /jd
                waiting = [f"{len(pending_rows(self.repo))} job(s) in /pending",
                           f"{len(no_jd)} need a description, all days ({recent} of the last "
                           f"{JD_DAYS} days: /jd)"]
                from jobengine.contacts import leftover

                waiting += leftover.report_lines(self.state, today)  # one line per account
            except Exception as exc:  # the report still comes without these two counts
                log.warning("daily report: could not count waiting jobs: %s", exc)
        entry = day_ledger.day(self.state, today)
        # F25-06 (3 Dec): both Gmail tokens failed in /today, but the report said "Problems
        # 0". A token Google refuses now counts as a problem of the day (shown, not stored).
        bad = gmail_renew.failing_tokens(self.s)
        if bad:
            entry = {**entry, "problems": int(float(entry.get("problems") or 0)) + len(bad),
                     "failed": [*(entry.get("failed") or []),
                                *(f"Gmail token {a}" for a in bad)]}
        history = [day_ledger.day(self.state, today - timedelta(days=k))
                   for k in range(1, daily_report.HISTORY_DAYS + 1)]
        book = CreditBook(config, today)
        warned = daily_report.warnings(
            entry, history, tokens=gmail_renew.token_left(self.s, config, today),
            used_up=book.used_up(), missed=schedule.missed(self))
        texts = tuple(daily_report.text(
            entry, today, month_cost=costs.month_line(self.state, today), credits=book.line(),
            tokens=gmail_renew.days_left(self.s, config, today), waiting=waiting,
            warned=warned, short=short) for short in (False, True))
        return texts[0], texts[1]

    def report_command(self) -> list[Reply]:
        from jobengine.track import run_log

        return [Reply(run_log.brief(*self.daily_report_texts())[:MAX_TEXT])]

    def table_query(self, source: str) -> Any:
        """Read one row of a Notion table (the morning check); raises when it cannot."""
        if not self.s.notion_token:
            raise RuntimeError("NOTION_TOKEN is not set")
        from jobengine.notion_repo import NotionClient

        client = NotionClient(self.s.notion_token, self.s)
        return client.request("POST", f"/data_sources/{source}/query", {"page_size": 1})

    def health_report_text(self, short: bool = False) -> str:
        """The morning check (Autopilot C, track/health_report.py): what would stop the run
        first, with the fix. `short`: the Telegram message (S10)."""
        return self.health_report_texts()[1 if short else 0]

    def health_report_texts(self) -> tuple[str, str]:
        """The morning check, full and short (S10), from one round of checks."""
        from jobengine import gmail_renew
        from jobengine.contacts import connections as connections_mod
        from jobengine.contacts.credits import CreditBook
        from jobengine.screen import schedule
        from jobengine.strategy import auto_update
        from jobengine.track import cost_guard, costs, daily_report, health_report

        config = self.deps.config()
        today = daily_report.local(self.tracking_now(), config).date()
        blockers, soon, fine = [], [], []
        from jobengine.track import holiday as holiday_mode

        back = holiday_mode.active(self.state, today)
        if back is not None:  # /pause (I8)
            soon.append(f"🏖 Holiday mode until {back:%a %d %b}: nothing is approved or "
                        "mailed by itself. /resume ends it.")
        found = health_report.tables(self.s.notion_read, self.s.notion_write)
        problems = health_report.table_problems(found, self.table_query)
        blockers += problems
        if not problems:
            fine.append(f"Notion: {len(found)} tables reachable")
        if self.track is not None:
            for name in ("alerts", "sender"):
                reason = self.track.token_check(name)
                if reason is not None:
                    blockers.append(f"Gmail {name} token: {reason}. Fix: /gmailtoken")
            if self.s.anthropic_api_key:
                try:
                    problem = self.track.key_check()
                except Exception as exc:  # report, never raise
                    problem = f"not checked ({type(exc).__name__})"
                if problem is not None:
                    blockers.append(f"Anthropic key: {problem}")
            else:
                blockers.append("Anthropic key: missing in .env")
        for account, left in gmail_renew.token_left(self.s, config, today):
            if left <= health_report.TOKEN_SOON_DAYS:
                soon.append(f"Gmail token {account}: {max(left, 0)} day(s) left. Fix: "
                            f"/gmailtoken {account}")
        gate = health_report.gate_days(config, today, self.state, self.s)
        if gate is None or gate < 0:
            blockers.append("The /fetch gate is closed: run /update (the monthly strategy "
                            "check).")
        elif gate <= health_report.GATE_SOON_DAYS:
            soon.append(f"/update is due in {gate} day(s), then /fetch stops until you run "
                        "it." + (" The bot runs the research by itself (once, from 07:00); "
                                 "you adopt or reject the tips." if auto_update.is_on(config)
                                 else ""))
        else:
            fine.append(f"/fetch gate open for {gate} more days")
        for cap in (cost_guard.health_line(config, self.state, today),
                    cost_guard.claude_health_line(config, self.state, today),
                    cost_guard.gemini_health_line(config, self.state, today)):
            if cap is not None:
                (blockers if cap[0] == "blocker" else soon).append(cap[1])
        from jobengine.track import audit as audit_mod

        missing, review = audit_mod.morning_lines(
            self.state, daily_report.local(self.tracking_now(), config), self.audit_rows())
        blockers += missing
        soon += review
        book = CreditBook(config, today)
        if book.used_up():
            soon.append(f"No contact credit left this month: {', '.join(book.used_up())}")
        fine.append(book.line())
        when, _count = connections_mod.last_import(self.state)
        if when is not None and (today - when).days >= connections_mod.REFRESH_DAYS:
            soon.append(f"LinkedIn connections export is {(today - when).days} days old: "
                        "send a new one (/connections).")
        plan = schedule.plan(self)
        if not plan.on:
            soon.append("The autopilot schedule is off (Notion Config schedule.autopilot).")
        fine.append(costs.month_line(self.state, today))
        from jobengine.track import balancer

        fine.append(balancer.line(config, self.state, today))
        from jobengine.sweep.runner import LAST_SUMMARY

        last = (self.state.get(LAST_SUMMARY) or {}).get("at")
        fine.append(f"Last /fetch: {last or 'never'}")
        # 17 Nov, a simulated week: Saturday's check named the 19:30 run (Mon to Fri) and
        # Sunday's both runs (none on Sunday). Only today's runs are named.
        todays = [f"{at:%H:%M}" for at in plan.starts if today.weekday() in plan.days_for(at)]
        starts = (" and ".join(todays) or health_report.NO_RUN) if plan.on else ""
        steps = self.morning_steps(config, today, todays if plan.on else [])
        return (health_report.text(today, blockers, soon, fine, starts) + steps,
                health_report.text(today, blockers, soon, fine, starts, short=True) + steps)

    def morning_steps(self, config: Any, today: date, runs: list[str]) -> str:
        """S12 (23 Nov, your ask): the morning check ends with today's steps, what the bot
        runs and what waits for you, so the morning is one message (track/morning.py)."""
        from jobengine.screen import schedule
        from jobengine.track import apply_today, daily_report, morning, nudge

        if not morning.is_on(config):
            return ""

        def count(read: Callable[[], int]) -> int | None:
            try:
                return read()
            except Exception as exc:  # the morning check never fails over a count
                log.warning("morning steps: a count was not read: %s", exc)
                return None

        pending: list[JobRow] = []
        if self.repo is not None:
            pending = count(lambda: pending_rows(self.repo)) or []  # type: ignore[assignment]
        ready = count(lambda: len(self._ready())) if self.repo is not None else None
        jd = count(lambda: len(self.jd_rows())) if self.repo is not None else None
        high = sum(1 for r in pending if r.screen_verdict == "Apply high")

        def at(key: str, default: str) -> str:
            return f"{schedule._time(config.get(key), default):%H:%M}"

        apply_at = (at(apply_today.TIME_KEY, apply_today.DEFAULT_TIME)
                    if apply_today.is_on(config) else None)
        nudge_on = (config.get(nudge.SWITCH_KEY) or "true").strip().lower() != "false"
        nudge_at = at(nudge.TIME_KEY, nudge.DEFAULT_TIME) if nudge_on else None
        bot = morning.bot_line(today, runs, apply_at,
                               f"{daily_report.report_time(config):%H:%M}", nudge_at)
        return morning.block(today, bot, morning.you_lines(ready, len(pending), high, jd))

    def health_report_tick(self, force: bool = False) -> list[Reply]:
        """Every few minutes (and POST /tasks/health): the morning check, once a day.
        `force` (/runnow morning, AUTO-MON-02): now, and today's check still comes."""
        from jobengine.track import daily_report, health_report

        config = self.deps.config()
        now = self.tracking_now()
        if not force:
            if not health_report.due(config, self.state, now):
                return []
            health_report.mark_sent(self.state, daily_report.local(now, config).date())
        from jobengine.track import run_log

        # S10: what needs you here, every check that passed in the Run Log page.
        return [Reply(run_log.brief(*self.health_report_texts())[:MAX_TEXT])]

    # ------------------------------------------------- bills and expiry dates (REMIND-01)

    def _bills_check(self) -> tuple[Any, list[Reply]]:
        """Ask the services, and the warnings of today as one mail and one message."""
        from jobengine.track import bills, daily_report

        config = self.deps.config()
        now = daily_report.local(self.tracking_now(), config).replace(tzinfo=None)
        found = bills.check(self.bills_table, self.s, config, self.state, now,
                            lambda row: bills.ask(row, self.s, config, self.state, now.date(),
                                                  self._balance_request))
        if not found.text:
            return found, []
        why = self.owner_mail(bills.subject(found), found.text)
        note = f"\n\n(The mail could not be sent: {why})" if why else ""
        return found, [Reply(found.text[:MAX_TEXT - 200] + note, bills.buttons(found),
                             column=True)]

    def _balance_request(self, provider: str) -> Any:
        """The request function of a contact finder, for its free balance call only."""
        from jobengine.contacts.providers.base import real_request

        return real_request(self.s)

    def bills_tick(self) -> list[Reply]:
        """Once a day in prod: the check. At once when Anthropic refused a call for credit."""
        from jobengine.track import bills, daily_report

        if self.bills_table is None:
            return []
        now = daily_report.local(self.tracking_now(), self.deps.config()).replace(tzinfo=None)
        if not bills.due_now(self.s, self.deps.config(), self.state, now):
            return []
        return self._bills_check()[1]

    def bills_command(self, args: str) -> list[Reply]:
        """/bills: the list, the next due first; /bills check: ask the services now."""
        from jobengine.track import bills

        if self.bills_table is None:
            return [Reply("/bills needs the Notion table \"Bills and expiry dates\", which this "
                          "bot does not write.")]
        if args.strip().lower() in ("check", "now"):
            _found, replies = self._bills_check()
            return replies or [Reply("Checked: nothing is due and no balance is low. /bills "
                                     "shows the list.")]
        return [Reply(bills.listing(self.bills_table, self.tracking_now().date())[:MAX_TEXT])]

    def bill_paid(self, data: str) -> list[Reply]:
        from jobengine.track import bills

        _bp, _, rest = data.partition(":")
        page, _, due = rest.partition(":")
        if self.bills_table is None:
            return [Reply("The table of bills is not available in this bot.")]
        return [Reply(bills.paid(self.bills_table, self.state, page, due,
                                 self.tracking_now().date()))]

    def ai_cap_tick(self) -> list[Reply]:
        """Every few minutes (and the daily task): the AI cap message at 80% and at 100% of
        Config ai.monthly_cap, once a month each (Autopilot I6)."""
        from jobengine.track import cost_guard

        today = self.tracking_now().date()
        config = self.deps.config()
        replies = self._ai_watch(config, today)
        found = cost_guard.alert(config, self.state, today)
        if found is not None:
            text, button = found
            replies.append(Reply(text, [(f"Allow AI for the rest of {today:%B}", "ai:on")]
                                 if button else []))
        for text in (cost_guard.claude_alert(config, self.state, today),
                     cost_guard.gemini_alert(config, self.state, today)):
            if text:
                replies.append(Reply(text))
        return replies

    def _ai_watch(self, config: Any, today: date) -> list[Reply]:
        """27 Oct: DeepSeek (or Gemini) failing again and again is told at once, with what
        failed, at most every 3 hours. The failures are kept in memory (no Notion read)."""
        from jobengine import llm
        from jobengine.track import cost_guard, costs

        now = datetime.now()
        self._ai_fails = [*getattr(self, "_ai_fails", []), *llm.take_fallbacks()]
        last = getattr(self, "_ai_watch_sent", None)
        if len(self._ai_fails) < cost_guard.WATCH_MIN or (
                last is not None and now - last < timedelta(hours=cost_guard.WATCH_EVERY_HOURS)):
            return []
        fails, self._ai_fails, self._ai_watch_sent = self._ai_fails, [], now
        text = cost_guard.watch_text(
            fails, fails[0][0], costs.provider_spent(self.state, today, "claude"),
            cost_guard.cap(config, cost_guard.CLAUDE_CAP_KEY),
            cost_guard.claude_paused(config, self.state, today))
        return [Reply(text[:MAX_TEXT])]

    def ai_allow(self) -> list[Reply]:
        from jobengine.track import cost_guard

        today = self.tracking_now().date()
        cost_guard.allow(self.state, today)
        return [Reply(f"✅ AI allowed for the rest of {today:%B}. The cap counts again from the "
                      "1st.")]

    def daily_report_tick(self, force: bool = False) -> list[Reply]:
        """Every few minutes (and POST /tasks/report): the evening report, once a day, on
        Telegram and by email. `force` (/runnow report, AUTO-MON-02): now, email too, and
        the evening report still comes."""
        from jobengine.track import daily_report

        config = self.deps.config()
        now = self.tracking_now()
        if not force:
            if not daily_report.due(config, self.state, now):
                return []
            daily_report.mark_sent(self.state, daily_report.local(now, config).date())
        from jobengine.track import run_log

        full, short = self.daily_report_texts()
        subject = f"Job Engine daily report {now:%d %b}" + (" (run now)" if force else "")
        why = self.owner_mail(subject, full)  # the full one
        text = run_log.brief(full, short)  # S10: short here, full in the Run Log page
        if why:
            text += f"\n(The email copy was not sent: {why})"
        self.heartbeat(True)  # no report for about 26 hours: healthchecks.io emails you
        return [Reply(text[:MAX_TEXT])]

    def alert_failure(self, what: str, error: object) -> None:
        """A scheduled run failed: mail you at once (at most once an hour per run, H3)."""
        try:
            if alerts.mail_failure(self.state, self.owner_mail, what, str(error),
                                   self.tracking_now()):
                self.heartbeat(False)
        except Exception:  # an alert must never stop the bot
            log.exception("could not mail the failure of %s", what)

    def _token_alert(self, error: str, today: date) -> list[Reply]:
        """An expired Gmail token (invalid_grant) is told in Telegram once a day; before
        7 Oct it only filled the log every 5 minutes and /health was the only way to see it."""
        if not any(word in error for word in TOKEN_ERRORS):
            return []
        if (self.state.get(TOKEN_ALERT_KEY) or {}).get("day") == today.isoformat():
            return []
        self.state.set(TOKEN_ALERT_KEY, {"day": today.isoformat()})
        return [Reply(TOKEN_ALERT)]

    def track_tap(self, action: str, data: str) -> list[Reply]:
        if self.track is None:
            return self._no_track() or []
        now = self.tracking_now()
        if action == "rc":
            return [Reply(track_runner.apply_choice(self.track, now, data))]
        if action == "lk":
            return [Reply(track_runner.link_choice(self.track, now, data))]
        return [Reply(track_runner.retention_choice(self.track, now, data))]

    def followups_command(self) -> list[Reply]:
        if self.track is None:
            return self._no_track() or []
        return [Reply(track_commands.followups_text(self.track, self.tracking_now().date()))]

    def stats_command(self) -> list[Reply]:
        from jobengine.track.stats import stats_text

        if self.track is None:
            return self._no_track() or []
        jobs = [v for _, v in self.track.jobs.query_rows()] if self.track.jobs else []
        contacts = [v for _, v in self.track.contacts.all_rows()] if self.track.contacts else []
        return [Reply(stats_text(jobs, contacts, self.tracking_now().date())[:MAX_TEXT])]

    def what_works_command(self) -> list[Reply]:
        """/stats works (S6): found > approved > applied > answered by source, country and
        verdict, and the days from posting to applying."""
        from jobengine.track import what_works

        if self.track is None or self.track.jobs is None:
            return self._no_track() or [Reply(NO_TARGET)]
        jobs = [v for _, v in self.track.jobs.query_rows()]
        return [Reply(what_works.text(jobs)[:MAX_TEXT])]

    def sources_command(self) -> list[Reply]:
        if self.track is None:
            return self._no_track() or []
        return [Reply(track_commands.sources_text(self.track))]

    def health_command(self) -> list[Reply]:
        from jobengine.track import run_log

        if self.track is None:
            return self._no_track() or []
        checks = track_commands.health_checks(self.track)
        try:
            self.permits()
            checks.append((f"Irish permits list: {self.permits_note}",
                           not self.permits_note.startswith("NOT")))
        except Exception as exc:  # /health never fails over the permits list
            checks.append((f"Irish permits list: not checked ({type(exc).__name__})", False))
        for name, table in (("JD research", self.research_table),  # FETCH-43, APPLY-22
                            ("Auto-apply issues", self.autoapply_issues)):
            if table is None:
                continue
            try:
                lacks = table.missing_columns()
                checks.append((f"{name} table: lacks the column(s) {', '.join(lacks)}"
                               if lacks else f"{name} table: OK", not lacks))
            except Exception as exc:  # /health names it, never fails
                checks.append((f"{name} table: not readable ({exc})", False))
        try:  # Phase 19 A-00 (3 Nov): the AI money lines were only in the morning check
            from jobengine.track import balancer, costs

            today = self.tracking_now().date()
            checks += [(costs.month_line(self.state, today), None),
                       (balancer.line(self.deps.config(), self.state, today), None)]
        except Exception as exc:  # /health never fails over the cost lines
            checks.append((f"AI cost: not checked ({type(exc).__name__})", False))
        full = "\n".join(line for line, _ok in checks)
        # S10: the problems here, every line in the Run Log page.
        problems = [line for line, ok in checks if ok is False]
        passed = sum(1 for _line, ok in checks if ok)
        env = next((line for line, _ok in checks if line.startswith("Environment:")), "")
        # F26-13 (7 Dec, Full test 1 A-04): "3 check(s) OK" did not say which.
        ok_names = [line.split(":")[0].strip() for line, ok in checks if ok]
        short = "\n".join([
            "🩺 Health: " + (f"{len(problems)} problem(s), {passed} check(s) OK"
                            if problems else f"all {passed} checks OK"),
            *(f"❌ {line}" for line in problems),
            *([f"✅ OK: {', '.join(ok_names)}"] if ok_names else []), *([env] if env else [])])
        return [Reply(run_log.brief(full, short))]

    def agencies_command(self, args: str) -> list[Reply]:
        """/agencies: recruitment agencies by country; /agencies <name> the intro mail;
        /agencies sent <name> records the contact (feature 7)."""
        from jobengine.contacts import agencies as ag

        found = ag.load(self.s)
        config = self.deps.config()
        text = args.strip()
        sent = re.match(r"(?:sent|done)\s+(.+)", text, re.I)
        query = sent.group(1) if sent else text
        if not query:
            return [Reply(ag.listing(found, self.state, config)[:MAX_TEXT])]
        matches = ag.find(found, query)
        if len(matches) != 1:
            names = ", ".join(a.name for a in (matches or found))
            return [Reply(f"Which agency? {names}")]
        agency = matches[0]
        if sent:
            ag.mark(self.state, agency, self.today())
            return [Reply(f"Recorded: {agency.name} contacted on {self.today().isoformat()}. "
                          f"The digest reminds you after {ag.FOLLOW_UP_DAYS} days.")]
        return [Reply(ag.intro(self.s, config, agency)[:MAX_TEXT])]

    # ------------------------------------------------------------ apply today (S4)

    def apply_today(self) -> list[Reply]:
        """The 3 to 5 best fresh jobs to apply to now (/applytoday, and 08:30 by itself)."""
        from jobengine.track import apply_today, nudge

        if self.repo is None:
            return [Reply("Apply today needs Notion; it is not available here.")]
        today = self._nudge_here().date()
        rows = self.repo.query_rows(select_filter("Status", apply_today.READY))
        picks = apply_today.pick(rows, today)
        if not picks:
            return [Reply("☀️ Apply today: no fresh job (posted in the last 2 days, Apply high "
                          "or normal, resume built) is waiting. /pending shows the rest.")]
        jobs = [(pid, values, short_id(pid)) for pid, values in picks]
        minutes = nudge.minutes_per_job(self.deps.config())
        text = apply_today.text(jobs, today, minutes)
        buttons = apply_today.buttons(jobs)
        hints = [h for h in (self.referral_hint(pid, dict(values)) for pid, values, _r in jobs)
                 if h]
        if hints:  # S7: referral first for the Apply high jobs with connections
            text += "\n\n" + "\n".join(h[0] for h in hints)
            buttons += [h[1] for h in hints]
        return [Reply(text[:MAX_TEXT], buttons, column=True)]

    def apply_today_tick(self, force: bool = False) -> list[Reply]:
        """08:30 India time (Config schedule.apply_today_time): the card, once a day, only
        when a fresh ready job waits (S4). `force` (/runnow apply, AUTO-MON-02): now, and
        the 08:30 card still comes."""
        from jobengine.track import apply_today

        here = self._nudge_here()
        if self.repo is None:
            return []
        if not force and not apply_today.due(self.deps.config(), self.state, here):
            return []
        if self.on_holiday():
            return []
        if not force:
            apply_today.mark_sent(self.state, here.date())
        rows = self.repo.query_rows(select_filter("Status", apply_today.READY))
        return self.apply_today() if apply_today.pick(rows, here.date()) else []

    # ------------------------------------------------------------ apply nudge (H7)

    def _nudge_here(self) -> datetime:
        from jobengine.track import daily_report

        return daily_report.local(self.tracking_now(), self.deps.config())

    def _ready(self) -> list[str]:
        """Jobs whose resume is built and that wait for you to apply, oldest first."""
        from jobengine.track import nudge

        if self.repo is None:
            return []
        return nudge.ready_ids(self.repo.query_rows(select_filter("Status", "Resume built")))

    def nudge_on(self) -> bool:
        from jobengine.track import nudge

        return nudge.active(self.state, self._nudge_here())

    def nudge_tick(self, force: bool = False) -> list[Reply]:
        """From 22:00 India time: the first message, then a reminder every 30 minutes.
        `force` (/runnow nudge, AUTO-MON-02): the message now, never counted, so tonight's
        nudge and its 5 reminders still come."""
        from jobengine.track import nudge

        config = self.deps.config()
        here = self._nudge_here()
        ready = self._ready()
        if force:
            if not ready or self.on_holiday():
                return []
        elif not nudge.due(config, self.state, here, len(ready)) or self.on_holiday():
            return []
        evening = nudge.evening_of(here)
        value = nudge.get(self.state, evening)
        minutes = nudge.minutes_per_job(config)
        if force:
            return [Reply(nudge.first_text(len(ready), minutes, evening.weekday() >= 5,
                                           nudge.streak(self.state, evening)),
                          [*nudge.energy_buttons(), *nudge.later_buttons()], column=True)]
        if not value.get("sent"):
            text = nudge.first_text(len(ready), minutes, evening.weekday() >= 5,
                                    nudge.streak(self.state, evening))
            reply = Reply(text, [*nudge.energy_buttons(), *nudge.later_buttons()], column=True)
        else:
            target = nudge.goal(value, len(ready))
            text = nudge.reminder_text(len(ready), int(value.get("applied") or 0), target,
                                       minutes)
            reply = Reply(text, [("▶️ Next job", "nj:1"), *nudge.later_buttons()], column=True)
        value.update(sent=int(value.get("sent") or 0) + 1, last=here.isoformat())
        nudge.save(self.state, value)
        return [reply]

    def nudge_card(self) -> list[Reply]:
        """The next ready job, with I applied, Not applying and Done for today."""
        from jobengine.track import nudge

        here = self._nudge_here()
        evening = nudge.evening_of(here)
        value = nudge.get(self.state, evening)
        ready = self._ready()
        target = nudge.goal(value, len(ready))
        applied = int(value.get("applied") or 0)
        if not ready or (target is not None and applied >= target):
            return self.nudge_finish()
        job_id = ready[0]
        values = (self.repo.get_values(job_id) if self.repo else None) or {}
        ref = short_id(job_id)
        text = nudge.card_text(values, applied + 1, target, ref)
        buttons = [("✅ I applied", f"ia:{ref}"), ("Not applying", f"na:{ref}"),
                   ("Done for today", "dd:1")]
        hint = self.referral_hint(job_id, values)
        if hint:  # S7: referral first
            text += f"\n\n{hint[0]}"
            buttons.insert(0, hint[1])
        return [Reply(text, buttons, column=hint is not None)]

    def nudge_applied(self) -> list[Reply]:
        """After I applied tonight: count it, then the next job or the well done."""
        from jobengine.track import nudge

        evening = nudge.evening_of(self._nudge_here())
        value = nudge.get(self.state, evening)
        value["applied"] = int(value.get("applied") or 0) + 1
        nudge.save(self.state, value)
        nudge.record_streak(self.state, evening)
        return self.nudge_card()

    def nudge_finish(self) -> list[Reply]:
        from jobengine.track import nudge

        evening = nudge.evening_of(self._nudge_here())
        value = nudge.get(self.state, evening)
        value["done"] = True
        value["sent"] = max(int(value.get("sent") or 0), 1)
        nudge.save(self.state, value)
        applied = int(value.get("applied") or 0)
        days = nudge.record_streak(self.state, evening) if applied else 0
        return [Reply(nudge.finish_text(applied, days))]

    def nudge_tap(self, action: str, arg: str) -> list[Reply]:
        from jobengine.track import nudge

        here = self._nudge_here()
        value = nudge.get(self.state, nudge.evening_of(here))
        if action == "dd":
            return self.nudge_finish()
        if action == "sz":
            value["snooze"] = (here + nudge.SNOOZE).isoformat()
            value["sent"] = max(int(value.get("sent") or 0), 1)
            nudge.save(self.state, value)
            return [Reply(f"😴 Snoozed: the next reminder comes after "
                          f"{here + nudge.SNOOZE:%H:%M}.")]
        if action == "en" and arg in (*nudge.GOALS, "high"):
            value.update(goal=arg, done=False, sent=max(int(value.get("sent") or 0), 1))
            nudge.save(self.state, value)
            target = nudge.goal(value, len(self._ready()))
            head = Reply(f"Tonight's goal: {target} job(s). One at a time; tap I applied when "
                         "it is sent.")
            return [head, *self.nudge_card()]
        return self.nudge_card()

    # ------------------------------------------------------------ spot check (H5)

    def spot_check(self) -> list[Reply]:
        """2 of the week's approved resumes, with their match and cover letter (H5)."""
        from jobengine.mail.drafter import resume_pdf
        from jobengine.track import spot_check

        if self.resume is None or self.resume.resume_log is None or self.repo is None:
            return [Reply("The spot check needs the Resume Log; it is not available here.")]
        today = self.tracking_now().date()
        picks = spot_check.pick(self.resume.resume_log.all_rows(), today)
        if not picks:
            return [Reply("🔍 Spot check: no resume was approved in the last 7 days.")]
        replies, cards = [], {}
        for log_id, row in picks:
            job_id = (row.get("Job") or [""])[0]
            values = (self.repo.get_values(job_id) if job_id else None) or {}
            job = f"{values.get('Company') or '?'}, {values.get('Role') or '?'}"
            body = self.repo.read_body(job_id) if job_id else []
            pdf = None
            if self.mail is not None:
                try:
                    pdf = resume_pdf(self.mail, dict(row))
                except Exception as exc:  # the card still comes without the PDF
                    log.info("spot check: no PDF for %s: %s", job, exc)
            jd, _kind = description(body)
            terms = list(self.ranker().keywords(jd).have) if jd else []
            # P28 / F25-34: it said "no job description" when the PDF was what was missing.
            match = (cover.cover_line(terms, cover.pdf_text(pdf), button=False)
                     if pdf and jd else
                     spot_check.NO_PDF if pdf is None else spot_check.NO_JD)
            ref = spot_check.ref(log_id)
            cards[ref] = job
            text = spot_check.card(job, match, spot_check.letter(body), log_id)
            buttons = [("👍 Looks fine", f"sf:{ref}"), ("⚠️ Something is wrong", f"sw:{ref}")]
            name = str(row.get("Resume name") or "resume").removesuffix(".pdf") + ".pdf"
            replies.append(Reply(text[:1000] if pdf else text[:MAX_TEXT], buttons,
                                 document=(name, pdf) if pdf else None))
        spot_check.remember(self.state, cards)
        return replies

    def expired_check_tick(self) -> list[Reply]:
        """Every few minutes (and the digest task): the weekly link check, which marks open
        jobs whose posting closed Expired (Autopilot I1)."""
        from jobengine.track import daily_report, expired_check

        if self.repo is None:
            return []
        config = self.deps.config()
        now = daily_report.local(self.tracking_now(), config)
        if not expired_check.due(config, self.state, now):
            return []
        # The week counts as done only when the check ended (23 Nov: the bot was stopped 35 s
        # into Monday's check and, marked done at the start, it waited a whole week). A check
        # that fails is marked too, so it is not tried again every few minutes; stopping the
        # bot (Ctrl+C) is not an Exception, so the check runs again after the restart.
        try:
            rows = [job_row(pid, values) for pid, values in self.repo.query_rows(
                select_filter("Status", *expired_check.OPEN_STATUSES))]
            if rows and self.notify is not None:
                # 17 Nov, your choice: on the PC the bot answers no command while this runs
                # (Mondays when Sunday was missed), so it says so first.
                self.notify(Reply(f"\U0001F9F9 Weekly link check started: {len(rows)} open "
                                  "job(s) to look at, this takes a few minutes. Commands you "
                                  "send now are answered as soon as it ends."))
            result = expired_check.check(rows, self.get_page, now.date())
            expired_check.expire(result, self.repo.update, now.date())
        except Exception:
            expired_check.mark_done(self.state, now.date())
            raise
        expired_check.mark_done(self.state, now.date())
        return [Reply(result.text()[:MAX_TEXT])]

    def board_check_tick(self) -> list[Reply]:
        """Every few minutes (and the digest task): the weekly job board check, Sunday from
        10:00 India time on the prod bot; a message only when a board changed (28 Oct)."""
        import tempfile

        from jobengine.sweep import board_watch
        from jobengine.track import daily_report

        if self.board_reader is None:
            return []
        config = self.deps.config()
        now = daily_report.local(self.tracking_now(), config)
        if not board_watch.due(self.s, config, self.state, now):
            return []
        if self.notify is not None:  # 3 Dec: commands wait behind it, as for the link check
            self.notify(Reply(f"\U0001F50E Weekly job board check started: "
                              f"{len(self.reference().companies)} Target Companies to look "
                              "at, this takes a few minutes. Commands you send now are "
                              "answered as soon as it ends."))
        with tempfile.TemporaryDirectory() as folder:  # the saved pages are not needed here
            checks = self.board_reader(now.date(), Path(folder))
        week = board_watch.record(self.state, now.date(), checks)
        message = board_watch.text(week)
        return [Reply(message[:MAX_TEXT])] if message else []

    def ind_names(self, config: Any) -> list[str]:
        """The Dutch IND sponsor register's names ([] when it cannot be read)."""
        from jobengine.ind_register import load_register

        url = config.get("ind_register.url")
        if not url:
            return []
        try:
            return load_register(str(url), self.deps.get_text).names
        except (http.HttpError, ValueError) as exc:
            log.warning("IND register not read for the sponsor companies: %s", exc)
            return []

    def sponsor_tick(self) -> list[Reply]:
        """Every few minutes (and the daily task): companies from the visa sponsor lists with
        jobs for you, as /newcompanies suggestions, Saturday from 11:00 India time (28 Oct)."""
        from jobengine.sweep import discover, sponsors
        from jobengine.track import daily_report

        if self.sponsor_reader is None:
            return []
        config = self.deps.config()
        now = daily_report.local(self.tracking_now(), config)
        today = now.date()
        run = sponsors.open_run(self.state)  # 5 Dec: a run that stopped goes on first
        if run is None:
            if not sponsors.due(config, self.state, now):
                return []
            sponsors.mark_done(self.state, today)
            run = {"date": today.isoformat(), "checked": 0, "found": []}
        elif not sponsors.is_on(config):
            return []
        permits = self.permits()
        known = [c.name for c in self.reference().companies]
        open_names = [str(v.get("name") or "")
                      for _, v in discover.suggestions(self.state, self.reference().companies)]
        picked = sponsors.candidates(
            self.ind_names(config), permits.counts if permits is not None else {},
            [*known, *open_names], discover.skipped(self.state),
            sponsors.checked(self.state, today),  # those checked in an earlier part are out
            lambda name: bool(agency_by_name(name, config)),
            limit=max(0, sponsors.MAX_CHECKS - int(run.get("checked") or 0)))
        if not picked:
            return self._sponsor_end(run)
        if self.notify is not None:
            # 3 Dec (Phase 24): on the PC it ran silently on a Thursday catch-up and every
            # command waited minutes behind it; it says so first, like the link check.
            head = (f"\U0001F6C2 New companies check started: {len(picked)} companies from "
                    "the visa sponsor lists to look at" if not run.get("checked") else
                    f"\U0001F6C2 New companies check goes on: {len(picked)} companies left "
                    f"from the visa sponsor lists ({run['checked']} checked so far)")
            self.notify(Reply(f"{head}. This part takes up to {sponsors.RUN_MINUTES} "
                              "minutes; what is left goes on in the next run. Commands you "
                              "send now are answered as soon as it ends."))
        fits = sponsors.place_check(self.s, config)
        stop_at = self.sponsor_clock() + sponsors.RUN_MINUTES * 60
        for candidate in picked:
            if self.sponsor_clock() >= stop_at:
                log.info("sponsor check: %s minutes up after %s companies; the rest goes on "
                         "in the next run", sponsors.RUN_MINUTES, run["checked"])
                return []
            try:
                result = self.sponsor_reader(candidate, today, fits)
            except Exception:  # one company never stops the others
                log.exception("sponsor company %s not checked", candidate.name)
                result = None
            # Saved after each company, so a run Cloud Run ends loses nothing (5 Dec).
            sponsors.remember(self.state, today, [candidate.name])
            run["checked"] = int(run.get("checked") or 0) + 1
            if result is not None and result.roles:
                discover.record(self.state, discover.Found(new={
                    discover.company_key(sponsors.short_name(candidate.name)):
                        sponsors.item(result, today)}), today)
                run.setdefault("found", []).append(
                    {"name": candidate.name, "label": candidate.label,
                     "roles": list(result.roles[:3])})
            sponsors.save_run(self.state, run)
        return self._sponsor_end(run)

    def _sponsor_end(self, run: dict[str, Any]) -> list[Reply]:
        """The week's check is finished: one message for all its parts."""
        from jobengine.sweep import sponsors

        sponsors.end_run(self.state)
        message = sponsors.text(int(run.get("checked") or 0), sponsors.found_so_far(run))
        return [Reply(message[:MAX_TEXT])] if message else []

    # ------------------------------------------------------------ weekly audit (27 Oct)

    def weekly_audit_tick(self) -> list[Reply]:
        """Every few minutes (and the digest and daily tasks): write the week's warnings and
        errors to Bot State (at most every 30 minutes), and the weekly audit once it is due
        (Sunday from 20:00 India time). Bot State is read for it once a day at most."""
        from jobengine.track import audit, daily_report, issue_log

        config = self.deps.config()
        now = daily_report.local(self.tracking_now(), config)
        issue_log.flush(self.state, now.date(), now)
        if self._audit_checked == now.date() or not audit.due(self.state, now):
            self._audit_checked = now.date()
            return []
        self._audit_checked = now.date()
        return self.run_audit(audit.audited_week(now)[0])

    def audit_command(self, args: str) -> list[Reply]:
        """/audit: the self-audit of the last full week now (it also comes every Sunday)."""
        from jobengine.track import audit, daily_report

        now = daily_report.local(self.tracking_now(), self.deps.config())
        return self.run_audit(audit.audited_week(now)[0])

    def audit_rows(self) -> list[dict[str, Any]]:
        """The Weekly Audit rows, newest first ([] when there is no table here)."""
        if self.audit_table is None:
            return []
        rows = self.audit_table.rows()
        return sorted(rows, key=lambda r: str(r.get("Week start") or ""), reverse=True)

    def _error_rows(self, monday: date, sunday: date) -> dict[str, int] | None:
        """The Error Log rows of the week by Level (F26-13), None when not read."""
        if self.error_log_table is None:
            return None
        try:
            rows = self.error_log_table.recent(monday)
        except Exception as exc:  # the audit never fails over the count
            log.info("audit: Error Log not read: %s", exc)
            return None
        out: dict[str, int] = {}
        for _pid, values in rows:
            day = values.get("Day")
            day = day.date() if isinstance(day, datetime) else day
            if isinstance(day, str):
                day = date.fromisoformat(day[:10])
            if isinstance(day, date) and day > sunday:
                continue
            level = str(values.get("Level") or "Warning")
            out[level] = out.get(level, 0) + 1
        return out

    def run_audit(self, monday: date) -> list[Reply]:
        """Build the audit of the week starting `monday`, write it to Notion and say so."""
        from jobengine.sweep import board_watch, filter_watch
        from jobengine.track import audit, daily_report, day_ledger, issue_log, spot_check

        config = self.deps.config()
        now = daily_report.local(self.tracking_now(), config)
        issue_log.flush(self.state, now.date(), now, force=True)
        if self.track is not None:
            jobs = [v for _, v in self.track.jobs.query_rows()] if self.track.jobs else []
            contacts = ([v for _, v in self.track.contacts.all_rows()]
                        if self.track.contacts else [])
        else:
            jobs = [v for _, v in self.repo.query_rows()] if self.repo is not None else []
            contacts = []
        ledger = dict(((self.state.get(day_ledger.KEY) or {}).get("days")) or {})
        previous = [r for r in self.audit_rows()
                    if str(r.get("Week start") or "") < monday.isoformat()]
        forms = self.autoapply_issues.rows() if self.autoapply_issues is not None else []
        data = audit.AuditInput(
            today=now.date(), jobs=jobs, contacts=contacts, ledger=ledger,
            issues=issue_log.week(self.state, monday), previous=previous,
            ways=self._week_ways(jobs, monday),
            ways_before=self._week_ways(jobs, monday - timedelta(days=7)),
            spot_notes=spot_check.notes(self.state), form_issues=forms,
            fetch=filter_watch.week_of(self.state.get(filter_watch.KEY), monday),
            boards=self.state.get(board_watch.KEY),
            error_rows=self._error_rows(monday, monday + timedelta(days=6)))
        report = audit.build(data, monday)
        blocks: list[tuple[str, ...]] = []
        for head, lines in report.sections:
            blocks.append(("heading_2", head))
            blocks += [("paragraph", line) for line in lines]
        if self.audit_table is None:
            audit.mark_done(self.state, monday)
            return [Reply(report.summary), Reply(
                ("DRY RUN: there is no Weekly Audit table in this environment, so the audit "
                 "is here only.\n\n" + report.text())[:MAX_TEXT])]
        try:
            page_id = self.audit_table.create_page(report.props, blocks)
        except Exception as exc:  # said once; the next try is tomorrow or /audit
            log.exception("weekly audit not written")
            return [Reply(f"The weekly audit could not be written to Notion: {exc}. It tries "
                          "again tomorrow; /audit tries now.\n\n" + report.text()[:3000])]
        audit.mark_done(self.state, monday)
        link = f"https://www.notion.so/{str(page_id).replace('-', '')}"
        return [Reply(f"{report.summary}\n{link}")]

    def screen_check(self) -> list[Reply]:
        """S3 (23 Nov): 10 of the week's verdicts into Notion Screening Check, last week's
        result in the message (/screencheck, and Sunday 19:30 by itself)."""
        from jobengine.notion_repo import select_filter
        from jobengine.track import screen_check

        if self.repo is None or self.screen_check_table is None:
            return [Reply("The screening check needs Notion (the Screening Check table); it "
                          "is not available here.")]
        jobs = self.repo.query_rows(select_filter("Screen verdict", *screen_check.VERDICTS))
        text = screen_check.run(self.screen_check_table, self.error_log_table, self.state,
                                jobs, self.tracking_now(), body=self.repo.read_body)
        return [Reply(text[:MAX_TEXT])]

    def screen_check_tick(self) -> list[Reply]:
        """Sunday 19:30 India time: the screening check, once a week (S3)."""
        from jobengine.track import screen_check

        now = self.tracking_now()
        if not screen_check.due(self.state, now):
            return []
        screen_check.mark_sent(self.state, now.date())
        return self.screen_check()

    def spot_check_tick(self) -> list[Reply]:
        """Sunday 20:00 India time (with the digest): the spot check, once a week."""
        from jobengine.track import spot_check

        now = self.tracking_now()
        if not spot_check.due(self.state, now):
            return []
        spot_check.mark_sent(self.state, now.date())
        return self.spot_check()

    def spot_check_command(self, args: str) -> list[Reply]:
        """/spotcheck: a spot check now; /spotcheck notes: your notes for Claude Code."""
        from jobengine.track import spot_check

        if args.strip().lower() == "notes":
            return [Reply(spot_check.notes_text(self.state)[:MAX_TEXT])]
        return self.spot_check()

    def spot_tap(self, action: str, ref: str) -> list[Reply]:
        from jobengine.track import spot_check

        job = spot_check.job_of(self.state, ref)
        if action == "sf":
            return [Reply(f"👍 Thanks: {job} looks fine.")]
        return [Reply(spot_check.question(job, ref))]

    def spot_note(self, replied_to: str, text: str) -> list[Reply] | None:
        from jobengine.track import spot_check

        saved = spot_check.add_note(self.state, replied_to, text, self.tracking_now().date())
        return [Reply(saved)] if saved else None

    def digest_command(self) -> list[Reply]:
        if self.track is None:
            return self._no_track() or []
        from jobengine.track import digest, run_log

        # F27-05 (Full test 2 F-06): 7.4 s with nothing shown; a first line at once, as /today.
        self.say(Reply("Building the weekly digest..."))
        full = run_weekly_digest(self.track, self.tracking_now(), self._master_title())
        return [Reply(run_log.brief(full, digest.short(full)))]  # S10

    def _master_title(self) -> str | None:
        """The headline a resume gets when the job's role names none of your approved
        titles: the Golden Master's first title, else its whole headline (LOG-14)."""
        from jobengine.resume import header
        from jobengine.resume.master import load_master

        if self.resume is None:
            return None
        try:
            master = load_master(self.resume.blocks(), self.deps.config())
        except Exception as exc:  # the digest goes on with the fallback words
            log.info("digest: Golden Master not read: %s", exc)
            return None
        return header.main_title(master.html) or header.headline_text(master) or None

    def status_lines(self) -> str | None:
        lines = (track_commands.status_lines(self.track, self.today())
                 if self.track is not None else None)
        if self.repo is not None:  # F26-02: what the statuses mean for today, as /next says
            todo = work_counts(self.repo, self.state).line()
            lines = f"{lines}\n{todo}" if lines else todo
        return lines

    # ------------------------------------------------------------ strategy (Module 08)

    def update_command(self, args: str) -> list[Reply]:
        """/update: research for your review; /update new forces a new run."""
        if self.strategy is None:
            return [Reply("/update is not available in this bot.")]
        force = args.strip().lower() == "new"
        if force or not strategy_runner.open_review(self.strategy):
            self.say(Reply(strategy_runner.STARTED))
        result = strategy_runner.run_update(self.strategy, force=force)
        return [*(Reply(m[:MAX_TEXT]) for m in result.messages),
                *(Reply(c.text, c.buttons) for c in result.cards)]

    def auto_update_tick(self) -> list[Reply]:
        """Every few minutes (and the daily task): the monthly /update by itself, once, when
        the /fetch gate is near: Friday evening, else its last 2 days (Autopilot I5, 5 Nov)."""
        from jobengine.strategy import auto_update
        from jobengine.sweep.gate import last_update
        from jobengine.track import daily_report

        if self.strategy is None:
            return []
        config = self.deps.config()
        now = daily_report.local(self.tracking_now(), config)
        updated = last_update(config, self.strategy.state, self.strategy.s)
        if updated is None or not auto_update.due(
                config, self.strategy.state, updated, now,
                strategy_runner.open_review(self.strategy)):
            return []
        left = auto_update.days_left(updated, config.get_int("strategy_refresh_days"),
                                     now.date())
        result = strategy_runner.run_update(self.strategy)
        ok = strategy_runner.open_review(self.strategy)
        auto_update.mark(self.strategy.state, updated, now.date(), ok=ok)
        first = auto_update.intro(left or 0) if ok else auto_update.FAILED
        return [Reply(first), *(Reply(m[:MAX_TEXT]) for m in result.messages),
                *(Reply(c.text, c.buttons) for c in result.cards)]

    def strategy_tap(self, action: str, arg: str) -> list[Reply]:
        if self.strategy is None:
            return [Reply("/update is not available in this bot.")]
        if action == "sc":
            messages = strategy_runner.confirm_review(self.strategy, arg)
        elif action == "sx":
            messages = strategy_runner.reject_rest(self.strategy, arg)
        else:
            messages = strategy_runner.decide(self.strategy, arg, adopt=action == "sa")
        replies = [Reply(m[:MAX_TEXT]) for m in messages]
        if action == "sc":  # F26-12: the tapped card loses its button
            replies.insert(0, Reply(strategy_runner.CONFIRMED, edit=True))
        run_id, left = strategy_runner.open_count(self.strategy)
        if left and replies:  # the last message gets the way to close the review at once
            replies[-1] = Reply(replies[-1].text, [(f"Reject the rest ({left})", f"sx:{run_id}")])
        return replies

    def strategy_note(self, replied_to: str, text: str) -> list[Reply] | None:
        """A reply to a tip card (Ref ST-...) is stored in that tip's Notes."""
        if self.strategy is None or "Ref ST-" not in replied_to:
            return None
        saved = strategy_runner.add_note(self.strategy, replied_to, text)
        return [Reply(saved)] if saved else None

    def rules_command(self, args: str = "") -> list[Reply]:
        from jobengine.strategy.rules_view import rules_text

        word, _, rest = (args or "").strip().partition(" ")
        if word.lower() == "form":  # FORM-RULES: your Form rules table, as the bot reads it
            return [Reply(form_rules.listing(form_rules.load(self.form_rules_rows))[:MAX_TEXT])]
        if word.lower() == "test":
            if not rest.strip():
                return [Reply("Use /rules test <words of a form question>, e.g. "
                              "/rules test notice period")]
            return [Reply(form_rules.test_text(form_rules.load(self.form_rules_rows),
                                               rest.strip())[:MAX_TEXT])]
        if self.strategy is None:
            return [Reply("/rules is not available in this bot.")]
        d = self.strategy
        text = rules_text(d.config(), d.v16_blocks(), d.existing(), d.today(), d.state, self.s,
                          self.s.resume)
        _run_id, left = strategy_runner.open_count(d)
        if left:  # Phase 22 Q-03: the research ran, but the gate moves only when you decide
            text += (f"\nAn /update review is open: {left} tip{'s' if left != 1 else ''} wait "
                     "for Adopt or Reject. The date above moves (and /fetch opens for the next "
                     "month) when every tip is decided: /update shows them.")
        return [Reply(text[:MAX_TEXT])]

    # ------------------------------------------------------------ /screen and /fetch

    def _summary_text(self, summary: ScreenSummary) -> str:
        assert self.repo is not None
        # F26-02: every /screen shows the one shared count (all days), as /next, /jd and
        # /digest do; it showed 7 (this run's) where /screen collect and /next said 17.
        summary.waiting_for_jd = len(waiting_for_jd(self.repo, self.state))
        summary.waiting_scope = WAITING_SCOPE["all"]
        from jobengine.track import run_log

        # 23 Nov, your ask: Telegram gets the short text, the Run Log page the full one.
        run_log.details([summary.text()])
        ready = len(pending_rows(self.repo))
        text = summary.short_text()
        if ready and not summary.results:  # nothing screened now (stopped, or nothing to do)
            text += f"\n{ready} screened earlier still wait in /pending."
        elif ready:
            text += f"\n\U0001F4CB {ready} ready to review: /pending"
        # LOG-12 (24 Nov): /fetch and the S10 messages end with where the full report is;
        # /screen did not, although its Run Log page holds the full text.
        run = run_log.current()
        if run is not None and run.logged:
            text += f"\n{run_log.report_line(run)}"
        return text

    def screen(self, args: str = "", progress: Callable[[str], None] | None = None) -> str:
        return self._screen(args, progress)[0]

    def screen_replies(self, args: str = "",
                       progress: Callable[[str], None] | None = None,
                       limit: int | None = None) -> list[Reply]:
        """The screening summary, then an alert card for each new Apply high job. `limit`
        (a /screen choice button) screens that many now, over today's limit if needed."""
        word = args.strip()
        if word.lower() in SCREEN_SCOPES:  # /screen today, week or all (6 Nov)
            text, summary = self._screen("", progress, limit, SCREEN_SCOPES[word.lower()])
            return [Reply(text), *self.high_alerts(summary)]
        if word and word.lower() not in ("batch", "collect") and not _job_ref(word):
            return [Reply(SCREEN_USAGE)]
        text, summary = self._screen(args, progress, limit)
        return [Reply(text), *self.high_alerts(summary)]

    def screen_choice(self, scope: str = "all") -> Reply | None:
        """/screen with more jobs waiting than today's limit leaves (Phase 9 P9-19: it stopped
        silently at 30 with 109 waiting): ask first. None: run as usual."""
        if self.repo is None:
            return None
        from jobengine.screen import daily

        # 5 Nov: only jobs with a description can be screened; the others wait for /jd and
        # cost nothing (310 "waiting" were 40 to screen and 270 without a description).
        no_jd = {r.page_id for r in waiting_for_jd(self.repo, self.state)}
        waiting = len([r for r in unscreened_rows(self.deps, self.today(), scope)
                       if r.page_id not in no_jd])
        cap = daily.daily_limit(self.s)
        room = max(0, cap - daily.used_today(self.state, self.today()))
        if waiting <= room:
            return None
        buttons = []
        tag = "" if scope == "all" else f":{scope}"
        if room:
            buttons.append((f"Today's {room}", f"sc:{room}{tag}"))
        more = min(waiting, room + cap) if room else min(waiting, cap)
        if more > room:
            buttons.append((f"{more} (over the limit)", f"sc:{more}{tag}"))
        if waiting > more:
            buttons.append((f"All {waiting}", f"sc:{waiting}{tag}"))
        found = f" ({scope_text(scope)})" if scope_text(scope) else ""
        lines = [f"{waiting} jobs with a description wait to be screened{found}. Today's limit: "
                 f"{cap} a day, {room} left ({cap - room} screened today)."]
        if no_jd:
            lines.append(f"{len(no_jd)} more have no description yet: they wait for /jd and "
                         "are not counted.")
        if room:
            lines.append(f"Today's {room}: the best {room} now, the rest wait for tomorrow.")
        model, cost = screen_cost(self.s, self.deps.config())
        lines.append(f"Over the limit: about ${cost:.4f} a job ({model}), so all {waiting} cost "
                     f"about ${waiting * cost:.2f}.")
        return Reply("\n".join(lines), buttons)

    def high_alerts(self, summary: ScreenSummary | None) -> list[Reply]:
        """Apply high jobs this screening found, each with Approve and Skip, so you can
        apply the same day. Jobs already handled are left out."""
        if summary is None or self.repo is None:
            return []
        ids = list(dict.fromkeys(r.page_id for r in summary.results
                                 if r.verdict == "Apply high"))
        replies: list[Reply] = []
        for page_id in ids[:MAX_HIGH_ALERTS]:
            values = self.repo.get_values(page_id)
            if not values or values.get("Status") != "Screened":
                continue
            card = self.card(job_row(page_id, values), len(replies), min(len(ids),
                                                                           MAX_HIGH_ALERTS))
            keys = [b for b in card.buttons if b[0] in ("Approve", "Skip", "More")]
            replies.append(Reply(f"{HIGH_ALERT}\n{card.text}", keys))
        if len(ids) > MAX_HIGH_ALERTS:
            replies.append(Reply(f"{len(ids) - MAX_HIGH_ALERTS} more Apply high jobs are "
                                 "waiting: /pending"))
        return replies

    def _screen(self, args: str, progress: Callable[[str], None] | None,
                limit: int | None = None,
                scope: str = "all") -> tuple[str, ScreenSummary | None]:
        if self.repo is None:
            return NO_TARGET, None
        word = args.strip().lower()
        try:
            if word == "batch":  # half price, answers later (screen/batch.py)
                summary = batch.submit(self.s, self.deps, self.today())
            elif word == "collect":
                summary = batch.collect(self.s, self.deps, self.today())
            elif args.strip():
                summary = screen_one(self.s, self.deps, self.today(), args.strip())
            else:
                summary = screen_pending(self.s, self.deps, self.today(), progress, limit,
                                         scope)
        except http.HttpError as exc:
            # Not a page id: only for a job you named. LOG-21 C (29 Dec): a filter Notion
            # refused in prod was shown as "No job found for ." with 113 new jobs there.
            if (exc.status == 400 and args.strip() and word not in ("batch", "collect")
                    and "/query" not in str(exc)):
                return f"No job found for {args.strip()}.\n{SCREEN_USAGE}", None
            return self._screen_failed(exc), None
        except (ScreenError, LLMError) as exc:
            return self._screen_failed(exc), None
        # Rows with no description wait for /jd, whatever their board (8 Oct).
        no_text = [r.page_id for r in summary.results if r.verdict == "Unscreened"
                   and r.description_kind in ("none", "snippet")]
        waiting.note(self.state, no_text, self.today())
        if no_text and self.research_table is not None:  # FETCH-43: onto the work list
            from jobengine.sweep import jd_research

            jd_research.note_run(lambda: jd_research.sync(
                self.research_table, self.repo, self.state, self.s.app_env, self.today(),
                int(self.s.screening.get("full_min_chars", FULL_MIN_CHARS)), {},
                only=set(no_text), new_rows=bool(
                    self.s.sweep.get("jd_research_new_rows", True))))
        return self._summary_text(summary) + self._find_forms(progress), summary

    # ----------------------------------------------- the form of each job (APPLY-25)

    def _blocked(self) -> tuple[str, ...]:
        from jobengine.sweep import fulltext

        return fulltext.blocked_hosts(self.s)

    def _platform_of(self, company: str) -> str:
        """The form system Target Companies names for the company ("Workday"), or ""."""
        try:
            found = self.reference().company(company)
        except Exception:  # the mark then comes from the link alone
            return ""
        if found is None:
            return ""
        name = str(found.ats_platform or "")
        return account_site(found.careers_url or "") or refusing_site(
            found.careers_url or "") or ("" if name in ("Unknown", "Custom") else name)

    def way_of(self, page_id: str, url: str | None, company: str,
               saved: dict[str, Any] | None = None, postings: str = "") -> form_finder.Way:
        return form_finder.way_of(page_id, url, self.state,
                                  self._marks() if saved is None else saved,
                                  self._platform_of(company), self._blocked(),
                                  postings)

    def _marks(self) -> dict[str, dict[str, str]]:
        """The marks, read from Bot State once in a while: Next must stay quick."""
        now = self.now()
        if self._ways is None or now - self._ways[0] > timedelta(seconds=LIST_TTL_SECONDS):
            self._ways = (now, form_finder.marks(self.state))
        return self._ways[1]

    def _week_ways(self, jobs: list[dict[str, Any]], monday: date) -> dict[str, int]:
        """The week's screened jobs by who fills their form, for the weekly report."""
        out: dict[str, int] = {}
        for v in jobs:
            seen = str(v.get("First seen") or "")[:10]
            if not monday.isoformat() <= seen <= (monday + timedelta(days=6)).isoformat() \
                    or v.get("Screen verdict") not in REVIEW_VERDICTS:
                continue
            way = v.get(form_finder.COLUMN) or self.way_of("", v.get("URL"),
                                                           v.get("Company") or "", {}).way
            out[way] = out.get(way, 0) + 1
        return out

    def _find_forms(self, progress: Callable[[str], None] | None = None) -> str:
        """After a /screen: the application form and the mark of the jobs for /pending that
        have none yet. Never fails the /screen."""
        if self.find_forms is None or self.repo is None:
            return ""
        try:
            known = form_finder.marks(self.state)
            # APPLY-28 A: first the jobs you approved already (BearingPoint, Kaizo, MORO)
            ready = [job_row(pid, v) for pid, v in self.repo.query_rows(
                select_filter("Status", "Approved", "Resume built"))]
            everything = [*ready, *pending_rows(self.repo)]
            self._column_follows([r for r in everything if r.page_id in known], known)
            rows = [r for r in everything if r.page_id not in known or form_finder.look_again(
                r, known[r.page_id], self._platform_of, self._blocked())]
            line = self.find_forms(rows, self._platform_of, progress).line() if rows else ""
            self._ways = None
        except Exception:
            log.exception("the application forms were not looked for")
            return "\nThe application forms could not be looked for (the Error Log says why)."
        return f"\n{line}" if line else ""

    def _column_follows(self, rows: list[JobRow], known: dict[str, dict[str, str]]) -> None:
        """APPLY-28, retest of 30 Dec: Capgemini said Assisted on the card and By hand in the
        table. A mark that is another one now is saved and written to the column too."""
        assert self.repo is not None
        new: dict[str, form_finder.Way] = {}
        for r in rows:
            way = self.way_of(r.page_id, r.url, r.company, known, r.posting_ids or "")
            if way.way == known[r.page_id].get("way"):
                continue
            try:
                self.repo.update(r.page_id, {form_finder.COLUMN: way.way})
            except Exception as exc:  # tried again after the next /screen
                log.warning("could not correct the mark of %s: %s", r.company, exc)
                continue
            new[r.page_id] = way
        form_finder.save(self.state, new, self.today())

    def look_for_form(self, page_id: str, values: dict[str, Any]) -> None:
        """APPLY-28 A: the form and the mark of one job, now. Never stops what you tapped."""
        if self.find_forms is None or not values or form_finder.mark_of(
                form_finder.marks(self.state), page_id):
            return
        try:
            self.find_forms([job_row(page_id, values)], self._platform_of, None)
            self._ways = None
        except Exception:
            log.exception("the application form of one job was not looked for")

    @staticmethod
    def _screen_failed(exc: Exception) -> str:
        """The answer of a /screen that could not run; its Run Log row says Failed."""
        from jobengine.track import run_log

        run_log.failed(f"screening could not run: {exc}")
        return f"Screening could not run: {exc}"

    # ------------------------------------------------------------ /autopilot

    def autopilot(self, fetch: autopilot.Fetch | None,
                  progress: Callable[[str], None] | None = None) -> list[Reply]:
        return autopilot.run(self, fetch, progress or (lambda text: None))

    def autopilot_tick(self) -> list[Reply] | None:
        """Called every few minutes by long polling: finishes a waiting /autopilot."""
        return autopilot.tick(self)

    def autopilot_scheduled(self, fetch: autopilot.Fetch | None,
                            progress: Callable[[str], None] | None = None,
                            force: bool = False) -> list[Reply] | None:
        """The morning schedule: carries on with a waiting run, else starts today's run when
        Config schedule.autopilot is true and it is due (screen/schedule.py). `force`
        (/runnow autopilot): now, and today's runs still come."""
        return autopilot.scheduled(self, fetch, progress or (lambda text: None), force)

    def check_scheduled(self, fetch: autopilot.Fetch | None,
                        progress: Callable[[str], None] | None = None,
                        force: bool = False) -> list[Reply] | None:
        """The afternoon check (screen/check.py): /fetch and /screen at Config
        schedule.check_times when Config schedule.check is true. `force` (/runnow check):
        now, and the afternoon check still comes."""
        from jobengine.screen import check

        return check.scheduled(self, fetch, progress or (lambda text: None), force)

    def run_now_command(self, args: str, fetch: autopilot.Fetch | None = None,
                        progress: Callable[[str], None] | None = None) -> list[Reply]:
        """/runnow <step> (AUTO-MON-02): a scheduled step now, the way the schedule runs it."""
        from jobengine.screen import run_now

        return run_now.command(self, args, fetch, progress or (lambda text: None))

    def timetable_command(self) -> list[Reply]:
        """/timetable: when everything runs, in your time and theirs (5 Nov)."""
        from jobengine.screen import timetable

        return [Reply(timetable.text(self)[:MAX_TEXT])]

    def autopilot_when(self) -> list[Reply]:
        """/autopilot when: the schedule and the next run, and the afternoon check."""
        from jobengine.screen import check, schedule
        from jobengine.track import timed

        return [Reply(f"{schedule.status_text(self)}\n\n{check.status_text(self)}\n\n"
                      f"{timed.text(self.deps.config())}")]

    # ------------------------------------------------------------ /jd and /done

    def _discarded(self, capture: Capture) -> Reply:
        self.captures.clear()
        minutes = int(self.captures.window.total_seconds() // 60)
        return Reply(
            f"Your /jd paste from {capture.started().strftime('%H:%M')} was older than "
            f"{minutes} minutes and was discarded. Start again with /jd <url>."
        )

    def _create_row(self, capture: Capture) -> str | None:
        assert self.repo is not None
        company = capture.fields.get("company")
        role = capture.fields.get("role")
        if not company or not role:
            return None
        today = self.today()
        country = capture.fields.get("country")
        city = capture.fields.get("city")
        plan: dict[str, Any] = {
            "Company": company,
            "Role": role,
            "URL": capture.url,
            "Board": jd_capture.board_for_url(
                capture.url, (self.s.sweep.get("gmail") or {}).get("sender_boards") or {}
            ),
            "Status": "New",
            "Screen verdict": "Unscreened",
            "First seen": today,
            "Swept date": today,
            "Times seen": 1,
            "Dedupe key": dedupe_key(company, role, city, country or ""),
        }
        posting = jd_capture.linkedin_posting_id(capture.url)
        if posting:
            plan["Posting IDs"] = posting
        if country:
            plan["Country"] = country
        if city:
            plan["City"] = city
        page_id = self.repo.create(plan, [])
        capture.page_id = page_id
        self.captures.save(capture)
        return page_id

    def _find(self, url: str) -> JobRow | None:
        assert self.repo is not None
        # JD-01 (14 Dec): a LinkedIn job from an alert mail is saved as "gmail:<id>", so its
        # own link said "not in Notion yet". find_row tries the link, then every posting ID.
        posting = jd_capture.linkedin_posting_id(url)
        return (find_row(self.repo, posting) if posting else None) or find_row(self.repo, url)

    def jd(self, args: str) -> list[Reply]:
        if self.repo is None:
            return [Reply(NO_TARGET)]
        url, rest = jd_capture.parse_jd_command(args)
        if url is None:
            if rest.strip().lower() == "list":
                return [self.waiting_list()]
            if rest:
                return [Reply("Send /jd <job URL>, then paste the description.")]
            return self.jd_menu()  # 10 Nov: a board, then its jobs one at a time
        row = self._find(url)
        if not rest.strip():  # FETCH-21: a company's job link is read, not pasted
            kind = jd_link.link_kind(url, blocked_hosts(self.s))
            if kind == "read":
                return self.jd_link(url, row)
            if kind == "closed":
                host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
                return self._paste_window(url, rest, row, jd_link.CLOSED.format(host=host))
        return self._paste_window(url, rest, row)

    def _paste_window(self, url: str, rest: str, row: JobRow | None,
                      note: str = "") -> list[Reply]:
        """The 20-minute paste window for the job of `url` (`row`), `note` first."""
        capture = self.captures.start(url, self.now(), row.page_id if row else None)
        if rest:
            capture = self.captures.add(capture, rest)
        if row is None:
            self._create_row(capture)
        lead = f"{note}\n" if note else ""
        if capture.page_id is None:
            return [Reply(
                f"{lead}This job is not in Notion yet. Send the company and role first, as two "
                "lines:\nCompany: <name>\nRole: <title>\nThen paste the description and "
                "send /done."
            )]
        name = f"{row.company}, {plain_role(row.role, row.company)}" if row else (
            f"{capture.fields.get('company')}, {capture.fields.get('role')}"
        )
        got = f" Got {capture.chars} characters so far." if capture.chars else ""
        return [Reply(f"{lead}Collecting the job description for {name}.{got} Paste the text "
                      "(several messages are fine), then send /done. Or send the page saved "
                      "in your browser (Ctrl+S) as a file.")]

    # --------------------------------------------- /jd <company job link> (FETCH-21, 24 Dec)

    def jd_link(self, url: str, row: JobRow | None) -> list[Reply]:
        """/jd with a company's job link (screen/jd_link.py): the page is read, the waiting
        job filled and screened. Never approves, never builds a resume."""
        assert self.repo is not None
        self.say(Reply("Reading the job page..."))
        read = self._read_jd_link(url, row)
        if isinstance(read, list):
            return read
        final, job, country, city = read
        if row is None and final != url:
            row = self._find(final)
        if row is not None:
            return self._fill_from_link(row, final, job, country, city)
        found = self._waiting_match(job)
        clear = found.clear(country)
        if clear is None and not found.any():
            # FETCH-35 A: no waiting job has the page's company name ("Acuityinc" for
            # Acuity), but the address names one
            found = jd_link.match_site(final, job, waiting_for_jd(self.repo, self.state))
            clear = found.clear(country, city)
        if clear is not None:
            return self._fill_from_link(clear, final, job, country, city)
        # FETCH-38 B: the same title and city under another company name, only offered, never
        # filled. FETCH-39 B: also when the page's company has other waiting jobs.
        own = found.choices()
        twins = [r for r in jd_link.same_job_elsewhere(
            job, city, waiting_for_jd(self.repo, self.state))
            if r.page_id not in {o.page_id for o in own}]
        if twins:
            return self._offer_twins(url, job, country, city, twins, own)
        # Unsure, or no waiting job fits: you choose. A page that is not the job (a careers
        # list a closed job leads to) never becomes a new row by itself.
        choices = found.choices()
        self.state.set(jd_link.PICK_KEY, {
            "url": url, "at": self.now().isoformat(),
            "rows": [short_id(r.page_id) for r in choices]})
        where = ", ".join(p for p in (city, country) if p) or job.location or "place not given"
        buttons = [(jd_link.button_label(r), f"jl:{short_id(r.page_id)}") for r in choices]
        if found.exact or found.close:
            text = jd_link.PICK.format(company=job.company, title=job.title, where=where)
        else:
            others = (f", or tap one of {job.company}'s jobs that wait for it" if choices
                      else "")
            text = jd_link.NO_FIT.format(company=job.company, title=job.title, where=where,
                                         others=others)
        return [Reply(text, [*buttons, ("New job", f"jl:{jd_link.NEW_JOB}")])]

    def _offer_twins(self, url: str, job: add_link.PageJob, country: str | None,
                     city: str | None, twins: list[JobRow],
                     own: list[JobRow]) -> list[Reply]:
        """The waiting jobs with exactly the page's title and city as buttons (Sogeti's page is
        on careers.capgemini.com), before the `own` waiting jobs of the page's company. You
        decide: the company is not proven."""
        rows = [*twins, *own][:jd_link.MAX_PICKS]
        self.state.set(jd_link.PICK_KEY, {"url": url, "at": self.now().isoformat(),
                                          "rows": [short_id(r.page_id) for r in rows]})
        where = ", ".join(p for p in (city, country) if p)
        text = (jd_link.TWINS_TOO if own else jd_link.TWINS).format(
            company=job.company, title=job.title, where=where)
        buttons = [(jd_link.button_label(r, company=True), f"jl:{short_id(r.page_id)}")
                   for r in rows]
        return [Reply(text, [*buttons, ("New job", f"jl:{jd_link.NEW_JOB}")])]

    def _waiting_match(self, job: add_link.PageJob) -> jd_link.Match:
        assert self.repo is not None
        return jd_link.match(job.company, job.title, waiting_for_jd(self.repo, self.state))

    def _read_jd_link(self, url: str, row: JobRow | None) -> (
            list[Reply] | tuple[str, add_link.PageJob, str | None, str | None]):
        """(final link, job, country, city) of a company's job page, or the answer when it
        cannot be used: closed, not opened, or less than a whole description (then nothing
        is saved and the paste window opens, for the waiting job when one clearly fits)."""
        try:
            gh = self._greenhouse_job(url)
            final, page = (url, "") if gh is not None else self._read_add_page(url)
            if gh is None and add_link.closed_board_page(final):
                raise JobClosed(url)
        except JobClosed:
            return [Reply(JOB_CLOSED.format(url=url))]
        except http.HttpError as exc:
            return self._link_not_opened(url, row, jd_link.NOT_OPENED.format(error=exc))
        job = gh or self._page_job(url, final, page)
        rules = Rules.from_config(self.s.sweep)
        country, city = place(job.location, rules)
        full_min = int(self.s.screening.get("full_min_chars", FULL_MIN_CHARS))
        text = (job.description or "").strip()
        if country is None and text:
            country, city = place(text[:ADD_PLACE_CHARS], rules)
        if country not in add_link.COUNTRIES:
            country, city = None, None
        if not job.title or not job.company or len(text) < full_min:
            if row is None and job.title and job.company:
                row = self._waiting_match(job).clear(country)
            return self._paste_window(url, "", row, jd_link.UNREADABLE)
        return final, job, country, city

    def _link_not_opened(self, url: str, row: JobRow | None, note: str) -> list[Reply]:
        """FETCH-32 part A: the page gave nothing. Without a known job, the waiting jobs of the
        company the address names are buttons; the tapped one gets the paste window."""
        assert self.repo is not None
        if row is None:
            found = jd_link.of_site(url, waiting_for_jd(self.repo, self.state))
            found = found[:jd_link.MAX_PICKS]
            if found:
                self.state.set(jd_link.PICK_KEY, {
                    "url": url, "at": self.now().isoformat(), "paste": note,
                    "rows": [short_id(r.page_id) for r in found]})
                buttons = [(jd_link.button_label(r), f"jl:{short_id(r.page_id)}")
                           for r in found]
                text = jd_link.PICK_PASTE.format(note=note, company=found[0].company)
                return [Reply(text, [*buttons, ("New job", f"jl:{jd_link.NEW_JOB}")])]
        return self._paste_window(url, "", row, note)

    def _fill_from_link(self, row: JobRow, final: str, job: add_link.PageJob,
                        country: str | None, city: str | None) -> list[Reply]:
        """The page's description on `row`, the company link as its URL (the LinkedIn link
        stays on the page and in Posting IDs), then screening and the job's card."""
        assert self.repo is not None
        self.captures.clear()
        full_min = int(self.s.screening.get("full_min_chars", FULL_MIN_CHARS))
        body = self.repo.read_body(row.page_id)
        _old, kind = description(body, full_min)
        same_intro = not says_more(body, job.description)  # SCREEN-20
        values = self.repo.get_values(row.page_id) or {}
        name = f"{row.company}, {plain_role(row.role, row.company)}"
        if kind == "full" or same_intro:  # the same link twice: nothing changes
            second = self._second_copies(row, final, job, city)
            verdict = str(values.get("Screen verdict") or "Unscreened")
            if verdict != "Unscreened":
                return [Reply(jd_link.HAS_IT.format(company=row.company, title=row.role,
                                                    chars=len(_old), verdict=verdict)), *second]
            if same_intro:
                return [Reply(f"{name}: this page shows the same introduction again, without any "
                              "requirement. The job waits for a longer text: paste the full "
                              "description after /jd. Nothing changed."), *second]
            return [Reply(f"{name} has its description already. Screening it now..."),
                    Reply(self.screen(row.page_id)), *self._card_for(row.page_id), *second]
        old_url = str(row.url or "")
        update: dict[str, Any] = {}
        if final != old_url:
            update["URL"] = final
        posting = jd_capture.linkedin_posting_id(old_url)
        ids = parse_posting_ids(row.posting_ids)
        if posting and posting not in ids:
            update["Posting IDs"] = format_posting_ids([*ids, posting])
        if country and not row.country:
            update["Country"] = country
            if city and not row.city:
                update["City"] = city
        if update:
            self.repo.update(row.page_id, update)
        if old_url and old_url != final:
            self.repo.append_body(row.page_id, [f"{EARLIER_LINK} ({row.board or 'job board'}): "
                                                f"{old_url}"])
        text = job.description or ""
        where = ", ".join(p for p in (city, country) if p) or job.location or "place not given"
        host = (urlsplit(final).hostname or "").lower().removeprefix("www.")
        replies = [Reply(f"Read {job.company}, {job.title} ({where}) on {host}: "
                         f"{len(text)} characters, for the job {name}.")]
        return [*replies, *self._save_description(row.page_id, text, f"company page {final}")]

    def _new_from_link(self, final: str, job: add_link.PageJob, country: str | None,
                       city: str | None) -> list[Reply]:
        """New job: the job saved as a new row (one of the same company, title
        and country is used instead), then filled and screened."""
        assert self.repo is not None
        page_id = self._add_row(job, final, country, city)
        values = self.repo.get_values(page_id) or {}
        return self._fill_from_link(job_row(page_id, values), final, job, country, city)

    def _second_copies(self, row: JobRow, final: str, job: add_link.PageJob,
                       city: str | None) -> list[Reply]:
        """FETCH-41 B: the waiting jobs that may be this described one, as buttons. A tap fills
        the tapped job from the same link (jd_link_tap); nothing is filled without it."""
        assert self.repo is not None
        rows = jd_link.second_copies(row, job, city, waiting_for_jd(self.repo, self.state))
        if not rows:
            return []
        self.state.set(jd_link.PICK_KEY, {"url": final, "at": self.now().isoformat(),
                                          "rows": [short_id(r.page_id) for r in rows]})
        return [Reply(jd_link.SECOND, [(jd_link.button_label(r, company=True),
                                        f"jl:{short_id(r.page_id)}") for r in rows])]

    def jd_link_tap(self, arg: str) -> list[Reply]:
        """A button under "which waiting job is it?": that job, or New job."""
        assert self.repo is not None
        pick = self.state.get(jd_link.PICK_KEY) or {}
        minutes = int(self.captures.window.total_seconds() // 60)
        gone = [Reply(jd_link.PICK_GONE.format(minutes=minutes))]
        try:
            asked = datetime.fromisoformat(str(pick.get("at")))
        except ValueError:
            return gone
        if self.now() - asked > self.captures.window or not pick.get("url"):
            self.state.delete(jd_link.PICK_KEY)
            return gone
        if arg != jd_link.NEW_JOB and arg not in (pick.get("rows") or []):
            return gone
        row = None
        if arg != jd_link.NEW_JOB:
            row = find_row(self.repo, arg)
            if row is None:
                return [Reply("That job is no longer in Job Opportunities.")]
        self.state.delete(jd_link.PICK_KEY)
        url = str(pick["url"])
        if pick.get("paste"):  # FETCH-32: the page did not open, so its text is pasted
            return self._paste_window(url, "", row)
        self.say(Reply("Reading the job page..."))
        read = self._read_jd_link(url, row)
        if isinstance(read, list):
            return read
        final, job, country, city = read
        if row is None:
            return self._new_from_link(final, job, country, city)
        return self._fill_from_link(row, final, job, country, city)

    # ------------------------------------------------ jobs waiting for a description (/jd)

    def jd_rows(self, board: str | None = None, recent: bool = True) -> list[JobRow]:
        """Jobs that wait for their description, new and never screened (10 Nov, your
        request: one flow for every board). Only those posted in the last JD_DAYS days
        (older ones are not worth applying to), of one board when given; best /fetch match
        score first (they have no verdict before their description), newest first."""
        from jobengine.sweep import best

        assert self.repo is not None
        today = self.today()
        rows = waiting_for_jd(self.repo, self.state)  # its statuses (F27-08: Approved too)
        top = board == backlog.TOP_BOARD  # S5: today's top 5 of every board
        if top:  # FETCH-26 B: the jobs of the 7 days the go-live rate counts
            rows = [r for r in rows if jd_rate_day(r, today)]
        elif recent:
            rows = [r for r in rows if jd_recent(r, today)]
        if board and not top:
            rows = [r for r in rows if (r.board or "Other") == board]
        scores = best.scores(self.state, today)
        rows.sort(key=lambda r: r.posted_date or r.swept_date or date.min, reverse=True)
        rows.sort(key=lambda r: scores.get(r.page_id.replace("-", ""), float("-inf")),
                  reverse=True)
        rows.sort(key=lambda r: backlog.teaser_only(r))  # FETCH-35 C: their link has no text
        return rows[:self.jd_top()] if top else rows

    def jd_top(self) -> int:
        """FETCH-26 B: how many jobs the /jd top list shows: as many as are needed to reach
        90% with a description over the last 7 days (at most jd_rate.MAX_LIST), else 5."""
        from jobengine.sweep import jd_rate

        full, total = jd_rate.counts(self.state, self.today())
        more = jd_rate.needed(full, total)
        return min(more, jd_rate.MAX_LIST) if more else backlog.TOP

    def jd_rate_text(self) -> str:
        """FETCH-26 B: the 7-day rate for the /jd menu, "" before the first counted /fetch."""
        from jobengine.sweep import jd_rate

        full, total = jd_rate.counts(self.state, self.today())
        if not total:
            return ""
        more = jd_rate.needed(full, total)
        goal = round(jd_rate.GOAL * 100)
        head = (f"Last {jd_rate.DAYS} days: {jd_rate.percent(full, total)}% of the new jobs "
                f"have a description ({full} of {total}).")
        return (f"{head} {more} more reach the {goal}% go-live line: send /jd <company "
                "link> for the jobs below." if more else f"{head} The {goal}% go-live line "
                "is reached.")

    def jd_backlog_tick(self) -> list[Reply]:
        """Once a day (S5): never screened jobs more than 7 days old are set Expired, at
        most 100 a run. LOG-11 (24 Nov): one message a day, when none is left, with the day's
        total (it came after each run: 100, then 2 before /screen and 2 before /fetchreport)."""
        if self.repo is None or not backlog.due(self.state, self.today()):
            return []
        today = self.today()
        rows = [job_row(pid, values) for pid, values in self.repo.query_rows(
            select_filter("Screen verdict", "Unscreened"))]
        old = self._without_full_text(backlog.to_expire(rows, today))
        done, left = backlog.expire(old, self.repo.update, today, self.state)
        total = backlog.day_total(self.state, today)
        if left or not total:
            return []  # the rest go in the next runs today; the message comes then
        return [Reply(backlog.text(total, 0, len(self.jd_rows())))]

    def _without_full_text(self, old: list[JobRow]) -> list[JobRow]:
        """FETCH-28: a never screened job whose page holds its full description is not set
        Expired: it is remembered, and the next /screen takes it. The page is read for the
        jobs this run would expire."""
        from jobengine.sweep.fulltext import Config

        assert self.repo is not None
        from jobengine.sweep import reopen

        known = waiting.described(self.state)
        listed = reopen.still_listed(self.state, self.today())  # FETCH-40 B: came back
        old = [r for r in old if r.page_id not in known
               and not reopen.is_listed(r.page_id, listed)]
        full_min = Config.from_settings(self.s).full_min
        found = []
        for row in old[:backlog.MAX_PER_RUN]:
            try:
                if description(self.repo.read_body(row.page_id), full_min)[1] == "full":
                    found.append(row.page_id)
            except Exception as exc:  # its page did not answer: it expires as before
                log.info("page of %s not read before it expires: %s", row.page_id, exc)
        waiting.mark_described(self.state, found, self.today())
        return [r for r in old if r.page_id not in found]

    def jd_board(self) -> str | None:
        return (self.state.get(JD_BOARD_KEY) or {}).get("board")

    def jd_menu(self) -> list[Reply]:
        """/jd: one button per board with its jobs of the last JD_DAYS days (10 Nov)."""
        if self.repo is None:
            return [Reply(NO_TARGET)]
        self.captures.clear()
        rows = self.jd_rows()
        older = len(self.jd_rows(recent=False)) - len(rows)
        old = (f" ({older} older one(s) not shown: /jd list lists them all)"
               if older else "")
        if not rows:
            return [Reply(f"No jobs from the last {JD_DAYS} days wait for a description.{old}")]
        counts: dict[str, int] = {}
        for row in rows:
            counts[row.board or "Other"] = counts.get(row.board or "Other", 0) + 1
        order = sorted(counts, key=lambda b: (b != "LinkedIn", -counts[b], b))
        best = self.jd_rows(backlog.TOP_BOARD)  # FETCH-26 B: as many as reach 90%
        top = len(best) or min(len(rows), backlog.TOP)
        buttons = [(f"⭐ Top {top}", f"jb:{backlog.TOP_BOARD}")]  # S5 (23 Nov): start here
        buttons += [(f"{b} ({counts[b]})", f"jb:{b[:40]}") for b in order]
        buttons.append((f"All ({len(rows)})", "jb:"))
        lines = "\n".join(backlog.top_lines(best or rows, top, short_link))
        rate = self.jd_rate_text()
        return [Reply(f"{len(rows)} job(s) of the last {JD_DAYS} days wait for a description"
                      f"{old}.\n" + (f"{rate}\n" if rate else "") + f"\nThe best {top}, best "
                      f"match first, each with its link (⭐ Top {top} takes them one at a "
                      f"time):\n{lines}\n\nOr tap a board.", buttons)]

    def jd_board_tap(self, board: str) -> list[Reply]:
        self.state.set(JD_BOARD_KEY, {"board": board or None})
        return self.jd_walk(0)

    def jd_walk(self, index: int = 0) -> list[Reply]:
        """The jobs without a description one at a time (of the board you tapped). Each one
        opens a /jd capture: send its saved page (or paste the text and tap Done); it is
        saved, screened, its card comes, then the next job."""
        if self.repo is None:
            return [Reply(NO_TARGET)]
        board = self.jd_board()
        rows = self.jd_rows(board)
        if not rows:
            self.captures.clear()
            if board == backlog.TOP_BOARD:
                return [Reply("Today's top jobs all have their description now. /jd shows "
                              "the boards.")]
            where = f" on {board}" if board else ""
            return [Reply(f"No jobs from the last {JD_DAYS} days wait for a description"
                          f"{where}. /jd shows the other boards.")]
        i = index % len(rows)
        row = rows[i]
        self.captures.start(row.url or "", self.now(), row.page_id)
        place = ", ".join(p for p in (row.city, row.country) if p) or "place unknown"
        posted = row.posted_date or row.swept_date
        when = f", posted {posted.isoformat()}" if isinstance(posted, date) else ""
        text = (f"Job {i + 1} of {len(rows)} without a description ({row.board or 'Other'}"
                f"{when}):\n{row.company}, {plain_role(row.role, row.company)}\n{place}\n"
                f"{short_link(row.url) or '(no link)'}"
                + (f" ({backlog.TEASER_NOTE}: search the company's own site)"
                   if backlog.teaser_only(row) else "") + f"\n\n{LINKEDIN_PASTE}")
        pid = short_id(row.page_id)
        buttons = [("Done", "li:done"), ("Next", f"li:next:{i + 1}"),
                   ("Not interested", f"li:skip:{pid}")]
        return [Reply(text, buttons)]

    def linkedin_command(self, index: int = 0) -> list[Reply]:
        """/linkedin: the LinkedIn jobs of the /jd flow (10 Nov: one flow for every board)."""
        return self.jd_board_tap("LinkedIn")

    def jd_left(self) -> list[Reply]:
        """After a description was saved: the next job, one tap away."""
        left = len(self.jd_rows(self.jd_board())) if self.repo is not None else 0
        if not left:
            return [Reply("No more jobs wait for a description.")]
        return [Reply(f"{left} more job(s) wait for a description.",
                      [("Next job", "li:next:0")])]

    def linkedin_tap(self, arg: str) -> list[Reply]:
        action, _, rest = arg.partition(":")
        if action == "done":
            capture = self.captures.get()
            if capture is None or not capture.chars:
                # 10 Nov: Done after a saved page said "Nothing to finish": the page was
                # already saved, so the next job comes instead.
                self.captures.clear()
                return self.jd_walk(0)
            return [*self.done(), *self.jd_left()]
        if action == "skip" and rest and self.repo is not None:
            from jobengine.resume.builder import notion_id

            self.captures.clear()
            self.repo.update(notion_id(rest), {"Status": "Declined", "Skip reason": "Other"})
            return [Reply("Skipped that job."), *self.jd_walk(0)]
        index = int(rest) if rest.isdigit() else 0
        return self.jd_walk(index)

    def waiting_list(self) -> Reply:
        assert self.repo is not None
        rows = waiting_for_jd(self.repo, self.state)
        if not rows:
            return Reply("No jobs are waiting for a description. Use /jd <url> to paste one.")
        # Newest first within each board, LinkedIn first (8 Oct: other boards are listed too).
        rows.sort(key=lambda r: r.swept_date or date.min, reverse=True)
        rows.sort(key=lambda r: (backlog.teaser_only(r), r.board != "LinkedIn", r.board or ""))
        jobs = f"{len(rows)} jobs wait" if len(rows) > 1 else "1 job waits"
        lines = [f"{jobs} for a description ({_by_board(rows)}). Open the link, copy the job "
                 "text, then send /jd <url> and paste it:"]
        # Every board gets its share of the list (9 Oct: 28 LinkedIn jobs filled all 25 places
        # and the Pracuj.pl and IrishJobs links never showed).
        groups: dict[str, list[JobRow]] = {}
        for row in rows:
            groups.setdefault(row.board or "Other", []).append(row)
        share = max(MIN_PER_BOARD, MAX_WAITING_LIST // len(groups))
        for board, group in groups.items():
            lines.append(f"\n{board}:")
            for row in group[:share]:
                role = plain_role(row.role, row.company)  # F26-13 (B-05)
                lines.append(f"- {_one_line(row.company)}, {_one_line(role)}\n"
                             f"  {row.url or '(no URL)'}"
                             + (f" ({backlog.TEASER_NOTE})" if backlog.teaser_only(row)
                                else ""))
            if len(group) > share:
                lines.append(f"  ... {len(group) - share} more {board} jobs")
        return Reply("\n".join(lines))

    def text(self, message: str) -> list[Reply] | None:
        """A plain text message. None when no capture is active (the bot answers as usual)."""
        # 10 Nov (6-01): the answer to a domain question went into an open /jd paste of
        # another job and became its "description". A bare domain answers the question.
        answer = self.domain_text(message)
        if answer is not None:
            return answer
        capture = self.captures.get()
        if capture is None:
            return self._rebuild_answer(message) or self.starter_text(message)
        if self.captures.expired(capture, self.now()):
            return [self._discarded(capture)]
        if self._rebuild_asked_after(capture.started()):
            # F27-04 (7 Dec, Full test 2 D-10): a Rebuild tapped after /jd started; its answer
            # went into the paste ("Got it (35 characters so far)"). The newest question wins.
            answer = self._rebuild_answer(message)
            if answer is not None:
                return answer
        capture = self.captures.add(capture, message)
        if capture.page_id is None and self._create_row(capture) is None:
            return [Reply("Still need the company and role as two lines:\n"
                          "Company: <name>\nRole: <title>")]
        return [Reply(f"Got it ({capture.chars} characters so far). Send /done when finished.")]

    def _rebuild_asked_after(self, when: datetime) -> bool:
        ask = self.state.get(REBUILD_KEY) or {}
        try:
            asked = datetime.fromisoformat(str(ask.get("at")))
        except ValueError:
            return False
        if (asked.tzinfo is None) != (when.tzinfo is None):
            asked, when = asked.replace(tzinfo=None), when.replace(tzinfo=None)
        return bool(ask.get("log")) and asked > when

    def close_paste(self) -> str | None:
        """F27-04: /end closes an open /jd paste (it said "Nothing is running" and the paste
        kept taking your messages). None when no paste was open."""
        capture = self.captures.get()
        if capture is None:
            return None
        self.captures.clear()
        what = (f"the {capture.chars} characters pasted were not saved" if capture.chars
                else "nothing was pasted")
        return f"Closed the /jd paste ({what}). /jd <link> starts again."

    def _rebuild_answer(self, message: str) -> list[Reply] | None:
        """The message right after a Rebuild tap is the correction for that resume."""
        ask = self.state.get(REBUILD_KEY)
        if not ask or not ask.get("log"):
            return None
        try:
            asked = datetime.fromisoformat(str(ask.get("at")))
        except ValueError:
            asked = None
        if asked is None or self.now() - asked > timedelta(minutes=REBUILD_ASK_MINUTES):
            self.state.delete(REBUILD_KEY)
            return None
        return self.correction(f"Ref {resume_builder.short_ref(ask['log'])}", message)

    def done(self) -> list[Reply]:
        if self.repo is None:
            return [Reply(NO_TARGET)]
        capture = self.captures.get()
        if capture is None:
            return [Reply("Nothing to finish. Start with /jd <url>.")]
        if self.captures.expired(capture, self.now()):
            return [self._discarded(capture)]
        if capture.page_id is None and self._create_row(capture) is None:
            return [Reply("Send the company and role first, as two lines:\n"
                          "Company: <name>\nRole: <title>")]
        text = capture.text()
        if not text:  # F27-04: the paste stayed open and took the next message
            self.captures.clear()
            return [Reply("No description was pasted, so the /jd paste is closed. /jd <link> "
                          "starts again.")]
        if len(text) < MIN_PASTE_CHARS:  # 10 Nov: "manychat.com" was saved as a description
            return [Reply(f"Only {len(text)} characters collected: that is not a job "
                          "description. Paste the whole text (or send the saved page), then "
                          "/done.")]
        if len(text) < SNIPPET_PASTE_CHARS and capture.fields.get("short_ok") != str(len(text)):
            # F25-30 (4 Dec): 145 characters were saved and screened as the description.
            capture.fields["short_ok"] = str(len(text))
            self.captures.save(capture)
            return [Reply(f"Only {len(text)} characters: this looks like a snippet, not the "
                          "whole job page. Paste more (or send the saved page), or send /done "
                          "again to use it anyway.")]
        assert capture.page_id is not None
        self.captures.clear()
        return self._save_description(capture.page_id, text, "pasted")

    def _save_description(self, page_id: str, text: str, how: str) -> list[Reply]:
        """The description on the job's page, then screening and the job's card."""
        assert self.repo is not None
        size = int(self.s.screening.get("block_chars", 2000))
        limit = int(self.s.screening.get("max_blocks", 90))
        chunks = textblocks.chunks(textblocks.tidy(text), size, limit)
        self.repo.append_body(page_id, [f"Description source: {how} (full)", *chunks])
        self._fold_old_snippets(page_id)
        from jobengine.sweep import jd_rate

        jd_rate.mark_full(self.state, page_id)  # FETCH-26: counts at once in the 7-day rate
        if len(text) >= int(self.s.screening.get("full_min_chars", FULL_MIN_CHARS)):
            waiting.mark_described(self.state, [page_id], self.today())  # FETCH-28
        replies = [Reply(f"Saved the description ({len(text)} characters). Screening it now...")]
        replies.append(Reply(self.screen(page_id)))
        replies.extend(self._card_for(page_id))
        return replies

    def _fold_old_snippets(self, page_id: str) -> None:
        """P14 / F25-31 (4 Dec, Lufthansa): the page kept the Adzuna snippet, a pasted snippet
        and their "snippet only" notes above the full description, so it read as if the job
        still had a snippet only. Once a full description is saved, the older snippet sections
        and those notes give way to one line. Never stops the save."""
        from jobengine.screen.runner import DESCRIPTION_HEADER, SECTION_PREFIX
        from jobengine.screen.tiering import SNIPPET_NOTE

        assert self.repo is not None
        try:
            blocks = self.repo.body_blocks(page_id)
            starts = [i for i, (_id, text) in enumerate(blocks)
                      if text.startswith(DESCRIPTION_HEADER)]
            if len(starts) < 2:
                return
            old: list[str] = []
            for n, start in enumerate(starts[:-1]):  # every description before the newest
                end = starts[n + 1]
                section = blocks[start:end]
                stop = next((k for k, (_i, t) in enumerate(section)
                             if k and t.startswith(SECTION_PREFIX)), len(section))
                body = "\n".join(t for _i, t in section[1:stop])
                if "(snippet only)" in section[0][1] or len(body) < SNIPPET_PASTE_CHARS:
                    old += [block_id for block_id, _t in section[:stop]]
            old += [block_id for block_id, text in blocks[:starts[-1]]
                    if text.startswith("Note:") and SNIPPET_NOTE in text]
            old = list(dict.fromkeys(old))
            if old:
                self.repo.replace_blocks(page_id, old[0], old, [
                    f"Older snippet text removed ({self.today().isoformat()}): the full "
                    "description below replaces it."])
        except Exception as exc:  # the full description is saved; the tidy can wait
            log.info("old snippet sections of %s not folded: %s", page_id, exc)

    def saved_page_file(self, name: str, data: bytes) -> list[Reply]:
        """A job page you saved in the browser and sent as a file (10 Nov, screen/
        saved_page.py): its description for the open /jd job, else for the job whose link
        the page names. The site itself is never opened."""
        if self.repo is None:
            return [Reply(NO_TARGET)]
        page = saved_page.read(name, data)
        text = saved_page.description(page.html)
        capture = self.captures.get()
        if capture is not None and self.captures.expired(capture, self.now()):
            self.captures.clear()
            capture = None
        row = None
        if capture is None:
            row = self._find(page.url) if page.url else None
            if row is None:
                return [Reply(SAVED_PAGE_WHICH.format(name=name))]
        if len(text) < saved_page.MIN_PART:  # the /jd stays open: paste or send it again
            return [Reply(SAVED_PAGE_EMPTY.format(name=name, chars=len(text)))]
        if capture is not None and capture.page_id is None:
            job = add_link.read_page(page.url or capture.url, page.html)
            if job.company and "company" not in capture.fields:
                capture.fields["company"] = job.company
            if job.title and "role" not in capture.fields:
                capture.fields["role"] = job.title
            if self._create_row(capture) is None:
                return [Reply("Send the company and role first, as two lines:\n"
                              "Company: <name>\nRole: <title>\nThen send the saved page "
                              "again.")]
        page_id = capture.page_id if capture is not None else row.page_id if row else None
        assert page_id is not None
        if capture is not None:
            self.captures.clear()
        replies = self._save_description(page_id, text, "saved page")
        return [*replies, *self.jd_left()] if capture is not None else replies

    # ------------------------------------------------------------ /add <job link> (23 Oct)

    def add_anyway(self, job_ref: str) -> list[Reply]:
        """/add, then "Build the resume anyway": your choice wins over the Skip verdict; the
        Skip reason stays on the row and the verdict becomes Needs review."""
        row = find_row(self.repo, job_ref) if self.repo is not None else None
        if row is None:
            return [Reply("That job is no longer in Job Opportunities.")]
        self.repo.update(row.page_id, {"Screen verdict": "Needs review", "Status": "Approved"})
        return self.on_job_approved(row.page_id, self.repo.get_values(row.page_id) or {})

    def _greenhouse_job(self, url: str) -> add_link.PageJob | None:
        """A Greenhouse job link read through its public API (10 Nov), None otherwise."""
        api = add_link.greenhouse_api(url)
        if api is None:
            return self._greenhouse_by_gh_jid(url)
        try:
            _final, raw = self.get_json_page(api)
        except http.HttpError as exc:
            if exc.status == 404:  # 6-01 (11 Nov): Greenhouse no longer has the job
                raise JobClosed(url) from None
            log.info("greenhouse job not read through its API: %s", exc)
            return None
        return add_link.from_greenhouse(url, raw)

    def _greenhouse_by_gh_jid(self, url: str) -> add_link.PageJob | None:
        """F26-07: the company's own page of a Greenhouse job (?gh_jid=...): the job read
        through Greenhouse's API under the board names that fit, else None (the page)."""
        companies = [(c.name, c.careers_url) for c in self.reference().companies]
        for api in add_link.gh_jid_apis(url, companies):
            try:
                _final, raw = self.get_json_page(api)
            except http.HttpError as exc:  # a board name that does not fit: the next one
                log.info("greenhouse job not found at %s: %s", http.safe_url(api), exc)
                continue
            job = add_link.from_greenhouse(url, raw)
            if job is not None:
                return job
        return None

    def _read_add_page(self, url: str) -> tuple[str, str]:
        """The /add page, waiting up to ADD_TIMEOUT, with one more try after a time-out."""
        try:
            return self.get_slow_page(url)
        except http.HttpError as exc:
            if "Timeout" not in str(exc):
                raise
            log.info("/add: %s timed out, trying once more", http.safe_url(url))
            return self.get_slow_page(url)

    def _page_job(self, url: str, final: str, page: str) -> add_link.PageJob:
        """The job on a page; when its link or page belongs to a job system the bot has a
        reader for, with that system's title, place, text and company (FETCH-38)."""
        readers = job_system.Readers(self.get_api, self.get_json_page, self.get_feed)
        return job_system.read(url, final, page, add_link.read_page(final, page), readers)

    def add_command(self, args: str) -> list[Reply]:
        """/add <job link>: the company's own job page (LinkedIn and other apps usually send
        you there). Reads it, saves and screens the job, adds the company to Target
        Companies, then builds the resume (you apply to it, so it is Approved)."""
        if self.repo is None:
            return [Reply(NO_TARGET)]
        url, _ = jd_capture.parse_jd_command(args)
        if url is None:
            return [Reply(ADD_USAGE)]
        host = (urlsplit(url).hostname or "").lower()
        if "linkedin" in host or http.host_in(host, blocked_hosts(self.s)):
            return [Reply(ADD_BLOCKED.format(host=host, url=url))]
        self.say(Reply("Reading the job page..."))
        try:
            gh = self._greenhouse_job(url)
            final, page = (url, "") if gh is not None else self._read_add_page(url)
            if gh is None and add_link.closed_board_page(final):
                raise JobClosed(url)
        except JobClosed:
            return [Reply(JOB_CLOSED.format(url=url))]
        except http.HttpError as exc:
            return [Reply(f"Could not open the job page ({exc}).\n{ADD_PASTE.format(url=url)}")]
        job = gh or self._page_job(url, final, page)
        if not job.description or not job.title or not job.company:
            missing = "description" if not job.description else "company or role"
            return [Reply(f"The page does not show the job's {missing} in a way the bot can "
                          f"read.\n{ADD_PASTE.format(url=url)}")]
        rules = Rules.from_config(self.s.sweep)
        country, city = place(job.location, rules)
        if country is None and job.description:
            # Phase 13 B-03: no place in the page's data (Comarch): read it from the text.
            country, city = place(job.description[:ADD_PLACE_CHARS], rules)
        if country not in add_link.COUNTRIES:
            country, city = None, None
        row = self._find(final) or self._find(url)
        page_id = row.page_id if row else self._add_row(job, final, country, city)
        size = int(self.s.screening.get("block_chars", 2000))
        limit = int(self.s.screening.get("max_blocks", 90))
        text = job.description
        # A row from an alert has only a snippet: the company page's text is newer and wins
        # (description() reads the newest), so its "minimum 5 years" counts (Phase 13 B-03).
        old, kind = description(self.repo.read_body(page_id)) if row else ("", "none")
        if text.strip() != old.strip() and (
                kind != "full" or len(text) > len(old) + ADD_LONGER_CHARS):
            self.repo.append_body(page_id, ["Description source: /add (full)",
                                            *textblocks.chunks(textblocks.tidy(text), size,
                                                               limit)])
        where = ", ".join(p for p in (city, country) if p) or job.location or "place not given"
        replies = [Reply(f"{'Found' if row else 'Saved'}: {job.company}, {job.title} ({where})."
                         " Screening it now...")]
        if job.company_from_link:
            replies.append(Reply(f"(The page does not name the company: \"{job.company}\" is "
                                 "taken from the link. Fix the Company field in Notion if it "
                                 "is wrong.)"))
        if not rules.remote_jobs and remote_only(job.location, job.title, city):
            replies.append(Reply("Note: this job looks remote (you want office or hybrid). "
                                 "It is saved because you chose it."))
        replies.append(Reply(self.screen(page_id)))
        replies.extend(self._add_company(job.company, final, country))
        values = self.repo.get_values(page_id) or {}
        if values.get("Screen verdict") == "Skip":
            ref = short_id(page_id)
            try:  # F27-01: the row may have an approved resume already
                approved = resume_builder.has_approved_resume(self.resume, page_id) \
                    if self.resume is not None else False
            except Exception as exc:  # only the wording depends on it
                log.info("resume log not read: %s", exc)
                approved = False
            have = ("Your approved resume stays." if approved else "No resume yet.")
            replies.append(Reply(
                f"Screening says Skip: {values.get('Skip reason') or 'no reason given'}. "
                f"{have} You chose this job: build it anyway, or leave it.",
                [("Build the resume anyway", f"aa:{ref}"), ("Not applying", f"na:{ref}")]))
            return replies
        if values.get("Status") not in LATER_STATUSES:
            # F26-01 (7 Dec): a row with a resume (or applied) keeps its Status; /add set it
            # back to Approved, and "I applied" then refused it.
            self.repo.update(page_id, {"Status": "Approved"})
            values = {**values, "Status": "Approved"}
        replies.extend(self.on_job_approved(page_id, values))
        return replies

    def _same_job(self, company: str, title: str, country: str | None) -> str | None:
        """A row of the same company and title in the same country, in any city or none
        (13 Nov: /contacts with a LinkedIn link saved Capgemini's "DevOps Engineer - NL" in
        the Netherlands next to its 2 Nov row in Utrecht). Its page id, else None."""
        from jobengine.sweep.normalize import dedupe_company

        assert self.repo is not None
        if not country or not title or not company:
            return None
        try:
            rows = self.repo.query_rows({"and": [
                {"property": "Role", "rich_text": {"equals": title}},
                select_filter("Country", country)]})
        except Exception:  # a failed look-up never stops the save
            log.warning("same-job look-up failed for %s, %s", company, title, exc_info=True)
            return None
        want = dedupe_company(company)
        return next((pid for pid, v in rows if dedupe_company(v.get("Company")) == want), None)

    def _add_row(self, job: add_link.PageJob, url: str, country: str | None,
                 city: str | None, board: str = "Company site") -> str:
        assert self.repo is not None
        same = self._same_job(job.company, job.title, country)
        if same is not None:
            log.info("%s, %s is in Notion already (%s): no second row", job.company,
                     job.title, same)
            return same
        today = self.today()
        plan: dict[str, Any] = {
            "Company": job.company, "Role": job.title, "URL": url, "Board": board,
            "Status": "New", "Screen verdict": "Unscreened", "First seen": today,
            "Swept date": today, "Times seen": 1,
            "Dedupe key": dedupe_key(job.company, job.title, city, country or ""),
        }
        if country:
            plan["Country"] = country
        if city:
            plan["City"] = city
        return self.repo.create(plan, [])

    def _add_company(self, company: str, url: str, country: str | None,
                     note: str | None = None) -> list[Reply]:
        """The job's company into Target Companies, unless it is there or an agency."""
        known = add_link.known_company(company, [c.name for c in self.reference().companies])
        if known:
            return [Reply(f"{known} is already in Target Companies.")]
        if agency_by_name(company, self.deps.config()):
            return [Reply(f"{company} looks like a recruitment agency: not added to Target "
                          "Companies.")]
        if self.companies is None:
            return [Reply(f"{company} is not in Target Companies; it cannot be added from "
                          "here (no Notion access).")]
        props = add_link.company_props(company, url, country, self.today(), note)
        page_id = self.companies.add(props)
        self._reference = None  # read Target Companies again next time
        board = props["ATS platform"]
        if not props.get("Careers URL"):
            how = "no link yet (the next /fetch looks for its job board by the name)"
        elif board not in ("Custom", "Unknown"):
            how = f"its {board} job board: {props['Careers URL']}"
        else:
            how = f"its site (the job board is found on the next /fetch): {props['Careers URL']}"
        return [Reply(f"Added {company} to Target Companies with {how}\nEvery /fetch checks "
                      "it from now on.", [("Undo", f"tu:{short_id(page_id)}")])]

    def add_applied_companies(self, job_ids: list[str]) -> list[Reply]:
        """Autopilot A2: the company of a job you applied to goes into Target Companies (with
        Undo), so /fetch reads its job board from then on. Only with Notion Config
        apply.add_companies = true (Target Companies is shared with prod); a company already
        there or an agency is skipped without a message."""
        from jobengine.resume.builder import notion_id
        from jobengine.sweep import discover

        config = self.deps.config()
        if (config.get(ADD_COMPANIES_KEY) or "false").strip().lower() != "true":
            return []
        if self.repo is None or self.companies is None:
            return []
        out: list[Reply] = []
        for job_id in job_ids:
            values = self.repo.get_values(notion_id(job_id)) or {}
            company = without_region(values.get("Company") or "").strip()
            if not company or agency_by_name(company, config):
                continue
            if add_link.known_company(company, [c.name for c in self.reference().companies]):
                continue
            url, _platform = discover.site_of([values.get("URL") or ""])
            country = values.get("Country") if values.get("Country") in add_link.COUNTRIES \
                else None
            note = f"Added from your application on {self.today().isoformat()}"
            out += self._add_company(company, url, country, note)
        return out

    # ------------------------------------------------------------ /newcompanies (C1)

    def newcompanies_command(self, args: str = "") -> list[Reply]:
        """New companies hiring for your roles (sweep/discover.py), one at a time."""
        from jobengine.sweep import discover

        items = discover.suggestions(self.state, self.reference().companies)
        if not items:
            return [Reply("No new companies to suggest. After each /fetch, companies with jobs "
                          "for your roles that are not in Target Companies show up here.")]
        key, item = items[0]
        url, platform = discover.careers_of(item)
        roles = item.get("roles") or []
        shown = "; ".join(roles[:discover.MAX_ROLES])
        more = f" and {len(roles) - discover.MAX_ROLES} more" if len(roles) > discover.MAX_ROLES \
            else ""
        if platform in form_finder.FILLABLE.values():  # FETCH-44
            fits = item.get("fits")
            site = (f"Form: {platform}, the autopilot can fill it. Its own job list: {url}"
                    + (f"\nOpen jobs there that fit: {fits}" if fits is not None else ""))
        elif url and platform not in ("Unknown", "Custom"):
            site = f"Job board: {platform}, {url} (every /fetch can read it)"
        elif url:
            site = f"Site: {url} (the next /fetch looks for its job board there)"
        else:
            site = "Site: not known yet (the next /fetch looks for its job board by the name)"
        ref = discover.ref(key)
        visa = f"Visa: {item['sponsor']}\n" if item.get("sponsor") else ""
        return [Reply(
            f"\U0001F50E New company 1 of {len(items)}: {item.get('name')}\n"
            f"Jobs seen ({', '.join(item.get('countries') or [])}): {shown}{more}\n"
            f"Found through: {', '.join(item.get('boards') or [])}\n{visa}{site}\n"
            "Add it to Target Companies, so every /fetch reads its own job board?",
            [("Add to Target Companies", f"dc:{ref}"), ("Not interested", f"dn:{ref}"),
             *([(f"Add all {len(items)}", "da:all")] if len(items) > 1 else [])],
            column=len(items) > 1)]  # three buttons: one per row, so none is cut short

    def newcompanies_add_all(self) -> list[Reply]:
        """5 Nov, your ask: every open suggestion into Target Companies in one tap (agencies
        and companies already there are left out), with one Undo for all of them."""
        from jobengine.sweep import discover

        items = discover.suggestions(self.state, self.reference().companies)
        if not items:
            return [Reply("No new companies to suggest.")]
        if self.companies is None:
            return [Reply("Target Companies cannot be changed from here (no Notion access).")]
        config = self.deps.config()
        added: list[str] = []
        ids: list[str] = []
        agencies: list[str] = []
        for key, item in items:
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            if agency_by_name(name, config):
                agencies.append(name)
                discover.drop(self.state, key, never_again=True)
                continue
            if add_link.known_company(name, [c.name for c in self.reference().companies]):
                discover.drop(self.state, key)
                continue
            url, _platform = discover.careers_of(item)
            country = next((c for c in item.get("countries") or [] if c in add_link.COUNTRIES),
                           None)
            note = (f"Added by /newcompanies (Add all) on {self.today().isoformat()}: jobs "
                    f"seen through {', '.join(item.get('boards') or [])}")
            props = add_link.company_props(name, url, country, self.today(), note)
            ids.append(self.companies.add(props))
            self._reference = None
            added.append(name)
            discover.drop(self.state, key)
        if self.state is not None:
            self.state.set(ADDED_ALL_KEY, {"ids": ids, "day": self.today().isoformat()})
        shown = ", ".join(added[:MAX_ADDED_NAMES])
        more = f" and {len(added) - MAX_ADDED_NAMES} more" if len(added) > MAX_ADDED_NAMES else ""
        lines = [f"Added {len(added)} companies to Target Companies: {shown}{more}."
                 if added else "No company added."]
        if added:
            lines.append("Every /fetch checks them from now on; the next /fetch looks for each "
                         "one's job board by its name.")
        if agencies:
            lines.append(f"Not added, recruitment agencies: {', '.join(agencies)}.")
        buttons = [("Undo all", "ua:last")] if ids else []
        return [Reply("\n".join(lines), buttons)]

    def newcompanies_undo_all(self) -> list[Reply]:
        value = (self.state.get(ADDED_ALL_KEY) if self.state is not None else None) or {}
        ids = [str(i) for i in value.get("ids") or []]
        if not ids or self.companies is None:
            return [Reply("Nothing to undo.")]
        for page_id in ids:
            self.companies.deactivate(page_id)
        self._reference = None
        self.state.set(ADDED_ALL_KEY, {"ids": []})
        return [Reply(f"Undone: the {len(ids)} companies stay in Target Companies with Active "
                      "unticked, so /fetch no longer checks them.")]

    def newcompany_tap(self, action: str, short: str) -> list[Reply]:
        from jobengine.sweep import discover

        found = discover.find_ref(self.state, short)
        if found is None:
            return [Reply("That suggestion is no longer open."), *self.newcompanies_command()]
        key, item = found
        if action == "dn":
            discover.drop(self.state, key, never_again=True)
            return [Reply(f"OK: {item.get('name')} is not suggested again."),
                    *self.newcompanies_command()]
        url, _platform = discover.careers_of(item)
        country = next((c for c in item.get("countries") or [] if c in add_link.COUNTRIES), None)
        note = (f"Added by /newcompanies on {self.today().isoformat()}: jobs seen through "
                f"{', '.join(item.get('boards') or [])}")
        replies = self._add_company(item.get("name") or "", url, country, note)
        discover.drop(self.state, key)
        return [*replies, *self.newcompanies_command()]

    def add_undo(self, arg: str) -> list[Reply]:
        from jobengine.resume.builder import notion_id

        if self.companies is None:
            return [Reply("Target Companies cannot be changed from here.")]
        self.companies.deactivate(notion_id(arg))
        self._reference = None
        return [Reply("Undone: the company stays in Target Companies with Active unticked, "
                      "so /fetch no longer checks it.")]

    def _card_for(self, page_id: str) -> list[Reply]:
        assert self.repo is not None
        # 10 Nov (3-06): a job from /jd is often outside the /pending day or country you
        # chose, and then only a line came, without the card's buttons.
        rows = self.all_ranked()
        for i, row in enumerate(rows):
            if same_page(row.page_id, page_id):
                return [self.card(row, i, len(rows))]
        values = self.repo.get_values(page_id)
        if not values:
            return []
        row = job_row(page_id, values)
        reason = f" ({values.get('Skip reason')})" if values.get("Skip reason") else ""
        if row.screen_verdict == "Skip":  # SCREEN-12: "Skip (Other)" did not say why
            gate = gate_note(self.repo.read_body(page_id))
            reason = f": {gate} (rule, no AI)" if gate else reason
        role = plain_role(row.role, row.company)
        return [Reply(f"{row.company}, {role}: {row.screen_verdict}{reason}")]


_GATE_NOTE = re.compile(r"^Note: gate \d+: (.+) \(no AI used\)$")


def gate_note(body: Iterable[str]) -> str:
    """The reason of the latest free skip on a job's page ("German required"), or ""."""
    for line in reversed(list(body or [])):
        found = _GATE_NOTE.match(str(line).strip())
        if found:
            return found.group(1)
    return ""


def pending_in_scope(row: JobRow, scope: str, today: date | None) -> bool:
    """/pending's Today and Last 3 days, by the day a /fetch first found the job (12 Nov, like
    the Notion "By day" view); else the Swept date, else the Posted date."""
    if scope not in ("today", "week", "days7") or today is None:
        return True
    day = next((d for d in (row.first_seen, row.swept_date, row.posted_date)
                if isinstance(d, date)), None)
    if not isinstance(day, date):
        return False
    if scope == "today":
        return day >= today
    days = PENDING_WEEK_DAYS if scope == "days7" else PENDING_RECENT_DAYS
    return day > today - timedelta(days=days)


def pending_scope_text(scope: str) -> str:
    return {"today": "found today",
            "week": f"found in the last {PENDING_RECENT_DAYS} days",
            "days7": f"found in the last {PENDING_WEEK_DAYS} days"}.get(scope, "")


def jd_rate_day(row: JobRow, today: date) -> bool:
    """Found (else posted) in the 7 days the go-live rate counts (FETCH-26 B)."""
    from jobengine.sweep import jd_rate

    day = row.first_seen or row.swept_date or row.posted_date
    return isinstance(day, date) and day > today - timedelta(days=jd_rate.DAYS)


def jd_recent(row: JobRow, today: date) -> bool:
    """Posted (else found) in the last JD_DAYS days."""
    day = row.posted_date or row.swept_date
    return isinstance(day, date) and day > today - timedelta(days=JD_DAYS)


def tracking_zone(s: Settings) -> timezone:
    """Your clock's UTC offset (Settings tracking.utc_offset, default +05:30)."""
    sign, _, hm = str(s.tracking.get("utc_offset", "+05:30")).partition("+")
    hours, _, minutes = (hm or sign.lstrip("-")).partition(":")
    delta = timedelta(hours=int(hours or 0), minutes=int(minutes or 0))
    return timezone(-delta if sign.startswith("-") else delta)


def _real_find_forms(s: Settings, desk: Desk, client: Any, rows: list[JobRow],
                     platform: Callable[[str], str],
                     progress: Callable[[str], None] | None) -> form_finder.Result:
    """APPLY-25 with the real network: public job lists and freehire.me's search only."""
    from jobengine.notion_repo import NotionReader
    from jobengine.sweep import fulltext, job_links

    companies = NotionReader(client, s).target_companies()
    deps = job_links.Deps(
        s=s, repo=desk.repo, page=fulltext.page_getter(s),
        get=lambda url, params: http.get_json(url, params=params or None, s=s),
        post=lambda url, body: http.post_json(url, json=body, s=s),
        feed=lambda url: http.get_page(url, s=s, accept_feed=True,
                                       blocked=fulltext.blocked_hosts(s)),
        state=desk.state, today=desk.today(), careers=job_links.careers_of(companies),
        targets=companies)
    return form_finder.run(deps, rows, fulltext.blocked_hosts(s), platform,
                           write=desk.deps.write, progress=progress)


def fake_desk(s: Settings, today: date, now: Callable[[], datetime] | None = None) -> Desk:
    """In-memory desk for --fake: the sweep and screening fixtures in one Job Opportunities,
    a FakeLLM that says "nothing stated" for rows without a fixture, and in-memory bot_state."""
    from jobengine.llm import FakeLLM
    from jobengine.screen.runner import fake_deps
    from jobengine.sweep import fakes

    deps = fake_deps(s)
    if deps.repo is not None:
        merged = fakes.jobs_repo()
        assert isinstance(deps.repo, FakeJobsRepo)
        merged.rows.update(deps.repo.rows)
        deps.repo = merged
    llm = FakeLLM(default={})  # one instance: a half-price batch is kept until collected
    deps.llm = lambda config: llm
    clock = now or (lambda: datetime.combine(today, datetime.min.time()).replace(hour=9))
    resume = resume_builder.fake_deps(s, jobs=deps.repo, out_dir=ROOT_DIR / "out" / "fake")
    resume.today = lambda: today
    state = FakeBotState()
    contacts = contact_finder.fake_deps(s, jobs=deps.repo, state=state)
    contacts.today = lambda: today
    mail = mail_drafter.fake_deps(s, jobs=deps.repo, contacts=contacts.contacts,
                                  resume_log=resume.resume_log, drive=resume.drive())
    mail.today = lambda: today
    # Tracking works on its own fixture world (fixtures/track), written for FAKE_NOW.
    from jobengine.track.fakes import FAKE_NOW

    track = track_runner.fake_deps(s, state=state)
    strategy = strategy_runner.fake_deps(s, state=state)
    strategy.today = lambda: today
    strategy.ind_deps.today = lambda: today  # type: ignore[attr-defined]
    desk = Desk(s, deps, state, today=lambda: today, now=clock, resume=resume,
                contacts=contacts, mail=mail, track=track, track_now=lambda: FAKE_NOW,
                strategy=strategy)

    def no_network(url: str) -> tuple[str, str]:
        raise http.HttpError(f"GET {url} failed: no network in --fake")

    desk.get_page = no_network
    desk.get_slow_page = no_network  # FETCH-21: /jd <company link> reads it (not in --fake)
    desk.get_json_page = no_network
    desk.get_feed = no_network
    desk.get_api = lambda url, params: no_network(url)

    def no_file(url: str) -> tuple[str, str, bytes]:
        raise http.HttpError(f"GET {url} failed: no network in --fake")

    desk.get_file = no_file
    desk.out_dir = ROOT_DIR / "out" / "fake"  # never your real out/ie_permits file
    desk.repo_permits_dir = ROOT_DIR / "out" / "fake"  # nor the repo copy in config/
    desk.table_query = lambda source: {"results": []}  # no Notion in --fake
    desk.skills_added = []  # type: ignore[attr-defined]
    desk.add_skill = lambda name, level, note: desk.skills_added.append(  # type: ignore[attr-defined]
        (name, level, note))
    desk.connections = connections.FakeConnections()
    from jobengine.notion_repo import FakeCompanyAdder

    desk.companies = FakeCompanyAdder()
    desk.mails = []  # type: ignore[attr-defined]  # (subject, text) of each mail to you
    from jobengine.notion_repo import FakeTable
    from jobengine.track.problem_rows import FakeProblemTable

    desk.answer_bank, desk.autoapply_issues = FakeTable(), FakeProblemTable()
    from jobengine.notion_repo import FakeAuditTable

    desk.audit_table = FakeAuditTable()
    desk.run_log_table = FakeTable()
    desk.error_log_table = FakeTable()
    desk.screen_check_table = FakeTable()
    desk.pings = []  # type: ignore[attr-defined]  # heartbeat pings: True ok, False fail
    desk.heartbeat = lambda ok: desk.pings.append(ok) or True  # type: ignore[attr-defined]
    desk.owner_mail = lambda subject, text: desk.mails.append(  # type: ignore[attr-defined]
        (subject, text))
    return desk


def real_desk(s: Settings) -> Desk | None:
    """Notion-backed desk, or None when NOTION_TOKEN is missing."""
    from jobengine.bot_state import bot_state_for
    from jobengine.notion_repo import NotionClient
    from jobengine.screen.runner import real_deps

    if not s.notion_token:
        log.warning("NOTION_TOKEN missing: /pending, /jd and /screen are not available")
        return None
    client = NotionClient(s.notion_token, s)
    state: BotState | None = bot_state_for(s, client)
    if state is None:
        log.warning("bot_state not writable here: /jd pastes are kept in memory only")
        state = FakeBotState()
    try:
        resume = resume_builder.real_deps(s)
    except Exception as exc:  # the bot still screens without the resume builder
        log.warning("resume builder not available: %s", exc)
        resume = None
    try:
        contacts = contact_finder.real_deps(s, state)
    except Exception as exc:  # the bot still works without the contact finder
        log.warning("contact finder not available: %s", exc)
        contacts = None
    try:
        mail = mail_drafter.real_deps(s)
    except Exception as exc:  # the bot still works without Gmail drafts
        log.warning("gmail drafts not available: %s", exc)
        mail = None
    try:
        track = track_runner.real_deps(s, state)
    except Exception as exc:  # the bot still works without tracking
        log.warning("tracking not available: %s", exc)
        track = None
    try:
        strategy = strategy_runner.real_deps(s, state)
    except Exception as exc:  # the bot still works without /update
        log.warning("strategy update not available: %s", exc)
        strategy = None
    from jobengine.llm import set_balancer, set_cost_guard, set_cost_sink
    from jobengine.track import balancer, cost_guard, costs

    set_cost_sink(costs.sink(state, date.today))  # the month's Claude cost (digest)
    set_cost_guard(cost_guard.guard(state, date.today))  # Config ai.monthly_cap (I6)
    set_balancer(balancer.Balancer(state, date.today))  # the Google credit first (3 Nov)
    # 8 Nov (Phase 22 Q-16): the real clock is read as an aware time in your zone. A naive
    # datetime.now() is the machine's clock, UTC in Docker and on Cloud Run, and was taken
    # for India time: the daily check came 5 h 30 late and /today dated itself in UTC.
    zone = tracking_zone(s)
    desk = Desk(s, real_deps(s), state, resume=resume, contacts=contacts, mail=mail,
                track=track, strategy=strategy, track_now=lambda: datetime.now(zone))
    # What the bot did today, by your clock (tracking.utc_offset), for the daily report.
    day_ledger.bind(state, lambda: desk.tracking_now().date(), desk.tracking_now)
    from jobengine.llm import set_credit_state

    set_credit_state(state)  # P21: a "credit balance is too low" refusal shows in /health
    from jobengine.notion_repo import skill_writer

    desk.add_skill = skill_writer(client, s)
    desk.connections = connections.store_for(s, client)
    from jobengine.notion_repo import company_adder

    desk.companies = company_adder(s, client)
    from jobengine.notion_repo import autoapply_tables

    desk.answer_bank, desk.autoapply_issues = autoapply_tables(s, client)
    form_rules_id = s.notion_read.get("form_rules")
    if form_rules_id:  # FORM-RULES: read for each dry run, so a row you change counts at once
        from jobengine.notion_repo import page_values

        desk.form_rules_rows = lambda: [page_values(p) for p in client.query(form_rules_id)]
    from jobengine.notion_repo import audit_table
    from jobengine.track import issue_log

    desk.audit_table = audit_table(s, client)
    from jobengine.notion_repo import bills_table, jd_research_table

    desk.research_table = jd_research_table(s, client)
    desk.bills_table = bills_table(s, client)
    desk.find_forms = lambda rows, platform, progress: _real_find_forms(
        s, desk, client, rows, platform, progress)
    from jobengine.notion_repo import run_log_table
    from jobengine.track import run_log

    desk.run_log_table = run_log_table(s, client)
    run_log.install()  # the warnings and errors of each scheduled run (18 Nov)
    from jobengine.notion_repo import scorecard_table
    from jobengine.track import scorecard

    scorecard.bind(scorecard_table(s, client), state, desk.tracking_now)  # S1, 23 Nov
    from jobengine.notion_repo import error_log_table
    from jobengine.track import error_log

    desk.error_log_table = error_log_table(s, client)
    error_log.bind(desk.error_log_table, desk.tracking_now)
    error_log.install()  # the problems of the day, written at the end of each run (18 Nov)
    from jobengine.notion_repo import screen_check_table

    desk.screen_check_table = screen_check_table(s, client)  # S3, 23 Nov
    from jobengine.sweep import boards
    from jobengine.sweep import runner as sweep_runner

    desk.look_up = lambda progress: sweep_runner.look_up_waiting(
        s, sweep_runner.real_deps(s), state, date.today(), progress)
    desk.board_reader = lambda today, folder: boards.read_all(s, today, folder)
    from jobengine.sweep import sponsors

    def board_get(url: str, params: Any) -> Any:
        return http.get_json(url, params=params or None, s=s)

    def board_post(url: str, body: Any) -> Any:
        return http.post_json(url, json=body, s=s)

    def board_page(url: str) -> tuple[str, str]:
        return http.get_page(url, s=s, accept_feed=True)

    desk.sponsor_reader = lambda candidate, today, fits: sponsors.check(
        s, candidate, board_get, board_post, board_page, today, fits)
    issue_log.install()  # the warnings and errors of the week, for the weekly audit
    return desk
