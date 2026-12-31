"""Runs one sweep (spec section 2): gate, load, collect, normalise, dedupe and write."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

from jobengine import http
from jobengine.config_store import ConfigStore
from jobengine.notion_repo import (
    JobsRepo,
    NotionClient,
    NotionReader,
    jd_research_table,
    jobs_repo_for,
    select_filter,
)
from jobengine.parallel import run_all
from jobengine.reference import Reference
from jobengine.safety import notion_write_target
from jobengine.screen.visa import AGENCY, AGENCY_IE, agency_by_name, agency_flag
from jobengine.settings import Settings
from jobengine.sweep import (
    auto_boards,
    backfill,
    best,
    company_details,
    crossmatch,
    discover,
    fakes,
    filter_watch,
    fit,
    form_employers,
    freehire,
    fulltext,
    inbox_tidy,
    jd_research,
    job_links,
    reopen,
    tidy_bodies,
    tidy_links,
)
from jobengine.sweep.dedupe import IndexRow, create_plan, description_blocks, update_plan
from jobengine.sweep.gate import strategy_gate
from jobengine.sweep.models import (
    ALREADY,
    KEPT_BUCKETS,
    MERGED,
    SAVED,
    SKIP_WORDS,
    TEASER,
    TEASER_FOUND,
    Job,
    Skipped,
    SourceResult,
    SweepSummary,
    TargetCompany,
)
from jobengine.sweep.normalize import (
    Rules,
    dedupe_key,
    index_key,
    key_parts,
    near_company,
    normalize,
    one_of_the_titles,
    parse_active_countries,
    place,
    place_allowed,
    remote_only,
    same_job_titles,
    senior_in_text,
    title_scope,
    variant_key,
)
from jobengine.sweep.rank import Ranker
from jobengine.sweep.sources import adzuna, ats, gmail_alerts, iamexpat, jooble, nofluffjobs
from jobengine.sweep.sources import freehire as freehire_source
from jobengine.track import day_ledger, expired_check, run_log

log = logging.getLogger("jobengine.sweep")

SOURCES = ("gmail", "adzuna", "jooble", "nofluffjobs", "iamexpat", "freehire", "ats")
# A source still running after this is left out of the /fetch (sweep.source_minutes): one
# slow source no longer holds up the others (30 Oct: /fetch hung until /end).
DEFAULT_SOURCE_MINUTES = 10
Prefilter = Callable[[str, str], bool]
Progress = Callable[[str], None]

# Plain names for the Telegram messages.
SOURCE_LABELS = {"gmail": "Email alerts", "adzuna": "Adzuna", "jooble": "Jooble",
                 "nofluffjobs": "NoFluffJobs", "iamexpat": "IamExpat", "freehire": "freehire.me",
                 "ats": "Company career sites"}
PROGRESS_EVERY = 25
OPTIONAL_SOURCES = ("jooble",)  # works only with a key you may choose not to have
# bot_state key read by /sources and /health (Module 07).
LAST_SUMMARY = "sweep.last_summary"
LAST_REPORT = "sweep.last_report"  # the loss report of the last sweep, for /fetchreport
TOO_OLD = "posted too long ago"
OTHER_CITY = "same job in another city"
DAILY_LIMIT = "over the daily limit (weaker match)"
NOT_WRITTEN = "Notion refused the row"
# bot_state key for the daily new-job limit: {"date": "2026-09-27", "count": 12}.
DAY_KEY = "sweep.day"
DEFAULT_DAILY_NEW_LIMIT = 30


class SweepError(Exception):
    """The sweep cannot run at all (for example NOTION_TOKEN is missing)."""


@dataclass
class SweepDeps:
    """Everything a sweep reads from or writes to. Real and fake versions below."""

    config: Callable[[], ConfigStore]
    companies: Callable[[], list[TargetCompany]]
    repo: JobsRepo | None  # None means no write target: DRY RUN, nothing is written
    gmail: Callable[[], SourceResult]
    adzuna: Callable[[], SourceResult]
    # (companies, keep, bot_state) -> postings; bot_state caches the detected boards.
    ats: Callable[..., SourceResult]
    # Skills Inventory, Term Map and Target Companies for the free match score.
    reference: Callable[[], Reference] | None = None
    # Reads one job page for its full description (url -> (final url, html)).
    page: fulltext.PageGetter | None = None
    jooble: Callable[[], SourceResult] = lambda: SourceResult(name="jooble")
    nofluffjobs: Callable[[], SourceResult] = lambda: SourceResult(name="nofluffjobs")
    iamexpat: Callable[[], SourceResult] = lambda: SourceResult(name="iamexpat")
    freehire: Callable[[], SourceResult] = lambda: SourceResult(name="freehire")
    # (repo, config, state, today, boards, with_body, progress, companies) ->
    # job_links.Result: the alert rows' own links on the company's site (28 Oct). None: not
    # looked up. `companies`: Target Companies, whose Careers URL is used first (30 Oct).
    links: Callable[..., Any] | None = None
    # (config, state, today, progress) -> company_details.Result: the empty columns of the
    # Target Companies rows the bot added (5 Nov). None: not filled.
    details: Callable[..., Any] | None = None
    # Opens a job link for the closed-job check of each /fetch (10 Nov). None: no check.
    closed_page: fulltext.PageGetter | None = None
    # P19: SmartRecruiters jobs are checked through its postings API (its pages answer 400)
    closed_json: Callable[[str], Any] | None = None
    # FETCH-43: the table "JD research" (the work list). None: not written here.
    research: Callable[[], Any] | None = None
    # FETCH-44: (bot_state, keep, today) -> labels: the job lists of suggested companies on a
    # form system the autopilot can fill. None: not looked for.
    employers: Callable[..., list[str]] | None = None


def fake_deps(s: Settings, repo: JobsRepo | None = None) -> SweepDeps:
    """Fixtures for every source and an in-memory Job Opportunities. No network.
    `repo` lets the fake bot share one in-memory Job Opportunities with screening."""
    get = fakes.FixtureHttp(s)
    if repo is None and notion_write_target("job_opportunities", s):
        repo = fakes.jobs_repo()
    if repo is None:
        log.warning("DRY RUN: would write to job_opportunities")
    return SweepDeps(
        config=fakes.config,
        companies=fakes.target_companies,
        repo=repo,
        gmail=lambda: gmail_alerts.fetch(s, load_messages=fakes.gmail_messages),
        adzuna=lambda: adzuna.fetch(s, get=get),
        ats=lambda companies, keep, state=None: ats.fetch(
            s, companies, keep, get=get, post=get.post, page=get.page, state=state,
            today=fakes.FAKE_TODAY),
        reference=Reference.fake,
        page=get.page,
        # Jooble has its own tests; the fake sweep keeps its counts without it.
        jooble=lambda: SourceResult(name="jooble"),
    )


def real_deps(s: Settings) -> SweepDeps:
    """Notion, Gmail, Adzuna and ATS feeds for real. Needs NOTION_TOKEN."""
    if not s.notion_token:
        raise SweepError("sweep cannot run: NOTION_TOKEN missing")
    client = NotionClient(s.notion_token, s)
    reader = NotionReader(client, s)
    return SweepDeps(
        config=lambda: ConfigStore.load(client, s),
        companies=reader.target_companies,
        repo=jobs_repo_for(s, client),
        gmail=lambda: gmail_alerts.fetch(s),
        adzuna=lambda: adzuna.fetch(s),
        ats=lambda companies, keep, state=None: ats.fetch(s, companies, keep, state=state),
        reference=lambda: Reference.load(client, s),
        # JSON only for the job systems' own calls: Oracle, Eightfold (fulltext.wants_json).
        page=fulltext.page_getter(s),
        jooble=lambda: jooble.fetch(s),
        nofluffjobs=lambda: nofluffjobs.fetch(s),
        iamexpat=lambda: iamexpat.fetch(s),
        freehire=lambda: freehire_source.fetch(s),
        links=lambda *args: _find_links(s, *args),
        details=lambda *args: _fill_details(s, client, *args),
        closed_page=lambda url: http.get_page(url, s=s, blocked=fulltext.blocked_hosts(s)),
        closed_json=lambda url: http.get_json(url, s=s),
        research=lambda: jd_research_table(s, client),
        employers=lambda state, keep, today: form_employers.look(job_links.Deps(
            s=s, repo=None, page=fulltext.page_getter(s),  # type: ignore[arg-type]
            get=lambda url, params: http.get_json(url, params=params or None, s=s),
            feed=lambda url: http.get_page(url, s=s, accept_feed=True,
                                           blocked=fulltext.blocked_hosts(s)),
            state=state, today=today), keep),
    )


def _fill_details(s: Settings, client: NotionClient, config: ConfigStore, state: Any,
                  today: date, progress: Progress) -> Any:
    """The empty columns of the Target Companies rows the bot added, filled by one AI web
    search each (sweep/company_details.py)."""
    from jobengine.ind_register import load_register
    from jobengine.llm import make_llm
    from jobengine.notion_repo import company_adder
    from jobengine.safety import llm_allowed
    from jobengine.sweep import company_details

    adder = company_adder(s, client)
    if adder is None:
        return company_details.Result()
    register = None
    url = config.get("ind_register.url")
    if url:
        try:
            register = load_register(str(url), lambda u: http.get_text(u, s=s))
            register.add_aliases(config.get("ind_register.aliases"))
        except (http.HttpError, ValueError) as exc:
            log.info("IND register not read for the company details: %s", exc)
    deps = job_links.Deps(
        s=s, repo=None,  # type: ignore[arg-type]  # Target Companies only, no job rows
        page=fulltext.page_getter(s),
        get=lambda u, params: http.get_json(u, params=params or None, s=s),
        post=lambda u, body: http.post_json(u, json=body, s=s),
        llm=make_llm(s, config) if llm_allowed(s) else None, state=state, today=today)
    companies = Reference.load(client, s).companies
    return company_details.fill(deps, companies, adder.fill, register,
                                company_details.max_per_run(s), progress)


def _link_boards(s: Settings) -> tuple[str, ...]:
    """The boards whose rows are looked up on the company's own site."""
    boards = crossmatch.waiting_boards(
        (s.sweep.get("gmail") or {}).get("sender_boards") or {},
        fulltext.blocked_hosts(s)) + crossmatch.SNIPPET_BOARDS
    if freehire.enabled(s):  # FETCH-29: its rows link to freehire, never applied there
        boards += (freehire_source.BOARD,)
    return boards


@dataclass
class LookUp:
    """One more round of the company look-up (FETCH-42 B)."""

    looked_up: int = 0
    found: list[str] = field(default_factory=list)
    left: int = 0  # jobs of this round its time, searches or browser pages did not reach
    more: bool = False  # another round has something to do


def look_up_waiting(s: Settings, deps: SweepDeps, state: Any, today: date,
                    progress: Progress | None = None) -> LookUp:
    """FETCH-42 B (29 Dec): the jobs that wait for their company's page are looked up without
    a new job search. On a day with 113 new jobs the /fetch reached 8 of 65. Each job once:
    job_links remembers the ones it looked up. The jobs that got their description are listed
    for the next /screen, and the 7-day rate counts them."""
    out = LookUp()
    say = progress or (lambda text: None)
    if deps.repo is None or deps.links is None or not job_links.enabled(s):
        return out
    config = deps.config()
    with_body: set[str] = set()
    found = deps.links(deps.repo, config, state, today, _link_boards(s), with_body, say,
                       deps.companies(), None)
    out.found, out.left = list(found.labels), int(getattr(found, "again", 0))
    out.looked_up = max(0, found.tried - out.left)
    full_rows = found.tried >= int(job_links.settings(s).get(
        "max_rows", job_links.DEFAULT_MAX_ROWS))
    # A round that reached nothing would end the same way again.
    out.more = out.looked_up > 0 and (out.left > 0 or full_rows)
    if state is not None:
        full_min = fulltext.Config.from_settings(s).full_min
        try:
            _find_described(deps.repo, state, with_body, today, full_min)
            _description_rate(SweepSummary(), deps.repo, state, today, full_min)
        except Exception:  # never lose the look-up over the counters
            log.exception("the jobs of the look-up not counted")
    return out


def _find_links(s: Settings, repo: JobsRepo, config: ConfigStore, state: Any, today: date,
                boards: tuple[str, ...], with_body: set[str], progress: Progress,
                companies: list[TargetCompany], first: set[str] | None = None) -> Any:
    """The direct job links pass with the real network and AI (sweep/job_links.py). Careers
    pages built by JavaScript are opened in a browser when Playwright is installed."""
    from jobengine.llm import make_llm
    from jobengine.safety import llm_allowed
    from jobengine.sweep import render

    cfg = job_links.settings(s)
    browser = None
    if cfg.get("browser", True) and render.available():
        browser = render.Renderer(s, int(cfg.get("max_rendered", render.DEFAULT_MAX_PAGES)),
                                  int(cfg.get("browsers", render.DEFAULT_BROWSERS)))
    else:
        log.info("direct job links: no browser (Playwright not installed), careers pages "
                 "built by JavaScript are not read")
    try:
        return job_links.run(
            job_links.Deps(
                s=s, repo=repo,
                page=fulltext.page_getter(s),  # FETCH-19 A: Oracle and Eightfold answer JSON
                feed=lambda url: http.get_page(url, s=s, accept_feed=True,
                                               blocked=fulltext.blocked_hosts(s)),
                get=lambda url, params: http.get_json(url, params=params or None, s=s),
                post=lambda url, body: http.post_json(url, json=body, s=s),
                llm=make_llm(s, config) if llm_allowed(s) else None, state=state, today=today,
                careers=job_links.careers_of(companies), render=browser, config=config,
                targets=companies),
            boards, with_body, progress, first)
    finally:
        if browser is not None:
            browser.close()


# New jobs whose page is read at the end of /fetch (FETCH-18 step 3). FETCH-43 (29 Dec): 80 left
# 33 of 113 new jobs out of the rate; this is only a guard against a table gone wrong.
NEW_READS = 400


def _new_descriptions(summary: SweepSummary, repo: Any, new_rows: dict[str, str],
                      why: dict[str, str], full_min: int) -> None:
    """FETCH-18 step 3 (23 Dec): how many of this /fetch's new jobs have a full description,
    and the reason for each one without (the direct job link search's, else "no full
    description on its page"). One page read per new job, at most NEW_READS."""
    from jobengine.sweep.crossmatch import _has_full

    for page_id, label in list(new_rows.items())[:NEW_READS]:
        try:
            full = _has_full(repo.read_body(page_id), full_min)
        except Exception:  # Notion did not answer: not counted either way
            log.info("new job page of %s not read", label)
            continue
        summary.new_checked += 1
        if full:
            summary.new_full += 1
        else:
            reason = why.get(page_id) or why.get(page_id.replace("-", "")) or (
                "no full description on its page")
            summary.new_without.append(f"{label}: {reason}")
            summary.new_without_ids.append(page_id)


def _screen_again(repo: Any, state: Any, page_ids: list[str], today: date,
                  full_min: int) -> None:
    """FETCH-40 B: a job that came back without a verdict and with its full description goes to
    the next /screen, whatever the day it was found, and is not expired as too old again."""
    from jobengine.screen import waiting
    from jobengine.screen.runner import description

    full = []
    for page_id in page_ids:
        try:
            values = repo.get_values(page_id) or {}
            if values.get("Screen verdict") in (None, "", "Unscreened") and description(
                    repo.read_body(page_id), full_min)[1] == "full":
                full.append(page_id)
        except Exception as exc:  # Notion did not answer: the clean-up reads the page itself
            log.info("page of the reopened job %s not read: %s", page_id, exc)
    waiting.mark_described(state, full, today)


def _find_described(repo: Any, state: Any, with_body: set[str], today: date,
                    full_min: int) -> int:
    """FETCH-28: the jobs that seem to wait for /jd although their page holds the full text
    (screen/waiting.py): from now on /screen takes them and /jd does not list them."""
    from jobengine.screen import waiting
    from jobengine.screen.runner import description, job_row, waits_for_jd

    rows = [job_row(pid, v) for pid, v in
            repo.query_rows(select_filter("Screen verdict", "Unscreened"))]
    noted = waiting.noted(state)
    rows.sort(key=lambda r: r.first_seen or r.swept_date or date.min, reverse=True)
    found = waiting.find_described(
        state, [r.page_id for r in rows if waits_for_jd(r, noted)],
        {r.page_id for r in rows}, with_body, today,
        lambda pid: description(repo.read_body(pid), full_min)[1] == "full")
    if found:
        log.info("%d jobs with a full description do not wait for /jd any more", found)
    return found


GONE_STATUSES = ("Declined", "Expired")  # you said not interested, or it is too old


def _description_rate(summary: SweepSummary, repo: Any, state: Any, today: date,
                      full_min: int) -> None:
    """FETCH-26 A: the jobs of the last 7 days still without a description are read again,
    this /fetch's new jobs are added, and the 7-day rate goes in the summary."""
    from jobengine.sweep import jd_rate
    from jobengine.sweep.crossmatch import _has_full

    def has_full(page_id: str) -> bool | None:
        values = repo.get_values(page_id)
        if not values:
            return None
        if _has_full(repo.read_body(page_id), full_min):
            return True
        if values.get("Status") in GONE_STATUSES or values.get("Screen verdict") == "Skip":
            return None
        return False

    def new_rows(day: str) -> list[str]:
        return [pid for pid, _ in repo.query_rows(
            {"property": "First seen", "date": {"equals": day}})]

    counted: set[str] = set()
    try:
        counted = jd_rate.recount(state, today, new_rows, has_full)
        if counted:
            log.info("description rate: %s counted again from their jobs",
                     ", ".join(sorted(counted)))
    except Exception:  # Notion did not answer: counted again at the next /fetch
        log.exception("the saved days were not counted again")
    jd_rate.recheck(state, today, has_full)
    if today.isoformat() not in counted:  # else this run's new jobs are in the count already
        jd_rate.record(state, today, summary.new_full, summary.new_without_ids)
    summary.rate_full, summary.rate_total = jd_rate.counts(state, today)


# Sources whose rows may hold only a snippet or nothing (FETCH-22 A): an email alert, an Adzuna
# or a Jooble advert. A row with any other source's posting was written with its full text.
SNIPPET_SOURCES = (gmail_alerts.SOURCE, adzuna.SOURCE, jooble.SOURCE)


def longest_text(jobs: list[Job], full_min: int) -> Job:
    """FETCH-33 C (28 Dec, Txo PL): the posting whose description goes on the page when
    several postings of one /fetch are one job. The first one named the row, and its teaser of
    452 characters was saved while another had 3,299. A full text beats a snippet or a
    teaser, then the longest wins; the first one stays when they are equal."""
    def rank(job: Job) -> tuple[bool, bool, int]:
        size = len(job.description or "")
        return (size >= full_min and not job.description_is_snippet,
                bool(size) and not job.description_is_snippet, size)

    return max(jobs, key=rank)


def _may_lack_body(row: IndexRow, full: bool = False) -> bool:
    """For a snippet, only a row seen so far through email alerts can lack a body; for a
    full description, any row seen only through alerts and snippet boards (FETCH-22 A)."""
    sources = SNIPPET_SOURCES if full else (gmail_alerts.SOURCE,)
    return all(ref.split(":", 1)[0] in sources for ref in row.posting_ids)


def _lacks(repo: Any, page_id: str, job: Job, full_min: int) -> bool:
    """The row's page needs this posting's description: an empty page, or (for a full
    description) a page whose newest description is not a full one."""
    from jobengine.screen.runner import says_more
    from jobengine.sweep.crossmatch import _has_full

    if job.description_is_snippet or len(job.description or "") < full_min:
        return not repo.has_body(page_id)
    try:
        body = repo.read_body(page_id)
        return not _has_full(body, full_min) and says_more(body, job.description)
    except Exception:  # Notion did not answer: the next sweep tries again
        log.info("page of %s not read: its description is added next time", page_id)
        return False


def _label(job: Job) -> str:
    return f"{job.company}, {job.role} ({job.city or job.country})"


def _used_today(state: Any, today: date) -> int:
    value = state.get(DAY_KEY) if state is not None else None
    if not value or value.get("date") != today.isoformat():
        return 0
    return int(value.get("count") or 0)


def _ranker(deps: SweepDeps) -> Ranker | None:
    if deps.reference is None:
        return None
    try:
        return Ranker(deps.reference())
    except http.HttpError as exc:
        log.warning("match ranking unavailable (%s): newest jobs first", exc)
        return None


def _title_words(job: Job) -> int:
    return len(key_parts(job.dedupe_key)[1].split())


def _sort(groups: list[list[Job]], ranker: Ranker | None, today: date) -> list[list[Job]]:
    def key(jobs: list[Job]) -> tuple[int, date]:
        job = jobs[0]
        return (ranker.score(job, today) if ranker else 0, job.posted_date or date.min)

    return sorted(groups, key=key, reverse=True)


def _rank(deps: SweepDeps, groups: list[list[Job]], today: date) -> list[list[Job]]:
    """New jobs best match first (then newest). Without reference data, newest first."""
    return _sort(groups, _ranker(deps) if groups else None, today)


DEFAULT_MAX_YEARS = 4
DEFAULT_MAX_POSTED_AGE = 1
DEFAULT_MIN_SKILL_MATCH = 0.7
DEFAULT_MIN_SKILL_TERMS = 4


def max_years(s: Settings) -> int:
    """The most years of experience a job may ask for (screening.max_years_required)."""
    return int(s.screening.get("max_years_required", DEFAULT_MAX_YEARS))


def too_senior(job: Job, limit: int) -> bool:
    """More years than you have; without years stated, a Senior title or a description
    that calls the role senior ("a hands-on senior engineering role")."""
    if job.years_required is not None:
        return job.years_required > limit
    return job.seniority in ("Senior", "Lead") or senior_in_text(job.description)


def max_posted_age(s: Settings) -> int | None:
    """sweep.max_posted_age_days: how many days old a new job's posting may be (0 is today
    only, 1 is today and yesterday). None when the setting is empty: any age."""
    value = s.sweep.get("max_posted_age_days", DEFAULT_MAX_POSTED_AGE)
    return None if value is None else max(0, int(value))


DEFAULT_ATS_MAX_POSTED_AGE = 20


def ats_max_posted_age(s: Settings) -> int:
    """sweep.ats.max_posted_age_days: company career sites list only jobs that are still open,
    so their new jobs may be this many days old (your decision of 5 Oct: 20)."""
    value = (s.sweep.get("ats") or {}).get("max_posted_age_days", DEFAULT_ATS_MAX_POSTED_AGE)
    return max(0, int(value))


def age_limit(source: str, max_age: int | None, ats_age: int) -> int | None:
    """The age limit for one source: company career sites get the longer of the two."""
    if max_age is None or source != ats.SOURCE:
        return max_age
    return max(max_age, ats_age)


def too_old(job: Job, today: date, max_age: int | None) -> bool:
    """True for a posting older than max_age days. A job without a posted date is kept."""
    if max_age is None or job.posted_date is None:
        return False
    return (today - job.posted_date).days > max_age


@dataclass(frozen=True)
class FitRules:
    """The free checks of not_a_fit(), read once per sweep."""

    max_years: int
    ranker: Ranker | None = None
    min_match: float = DEFAULT_MIN_SKILL_MATCH
    min_terms: int = DEFAULT_MIN_SKILL_TERMS
    remote_ok: bool = True  # sweep.remote_jobs

    @classmethod
    def from_settings(cls, s: Settings, ranker: Ranker | None) -> FitRules:
        return cls(max_years=max_years(s), ranker=ranker,
                   min_match=float(s.sweep.get("min_skill_match", DEFAULT_MIN_SKILL_MATCH)),
                   min_terms=int(s.sweep.get("min_skill_terms", DEFAULT_MIN_SKILL_TERMS)),
                   remote_ok=bool(s.sweep.get("remote_jobs", True)))


LOW_MATCH = "Low skill match"


def skill_share(job: Job, rules: FitRules) -> float | None:
    """The share of the tools the job names that you have, or None when it names fewer than
    sweep.min_skill_terms tools (too little to judge)."""
    if rules.ranker is None:
        return None
    have, missing = rules.ranker.match(job)
    named = len(have) + len(missing)
    return len(have) / named if named >= rules.min_terms else None


def not_a_fit(job: Job, rules: FitRules) -> str | None:
    """Why the job cannot be taken, found for free, or None: "too senior", a sweep/fit.py
    label ("German required", "B2B only", "No visa sponsorship"), or "Low skill match"."""
    if too_senior(job, rules.max_years):
        return "too senior"
    reason = fit.cannot_take(job.country, job.description, job.salary, job.role,
                             rules.remote_ok)
    if reason:
        return reason
    share = skill_share(job, rules)
    if share is not None and share < rules.min_match:
        return LOW_MATCH
    return None


def _count(summary: SweepSummary, reason: str, jobs: list[Job] | None = None) -> None:
    """Count every posting, like the per-source lines (a job seen on two sites counts twice;
    on 1 Oct the totals were one lower than /fetchreport)."""
    for job in jobs or []:
        summary.loss.add(job.source, reason, _label(job))
    n = len(jobs) if jobs else 1
    if reason == "too senior":
        summary.too_senior += n
    elif reason == fit.B2B_ONLY:
        summary.b2b_only += n
    elif reason in (fit.NO_SPONSORSHIP, fit.RESIDENTS):
        summary.no_sponsorship += n
    elif reason == fit.GRADUATES:
        summary.for_graduates += n
    elif reason == fit.FULLY_REMOTE:
        summary.fully_remote += n
    elif reason == LOW_MATCH:
        summary.low_match += n
        for job in jobs or []:
            summary.watch.add("low", job.role, "", f"{job.company} ({job.city or job.country})")
    else:
        summary.needs_language += n


def _job_key(dedupe_key: str) -> str:
    """company|title without the city: the same job offered in several cities. FETCH-45 E (30
    Dec, prod: "Recruitment Loop" in Poland, "RecruitmentLoop" in Krakow): the company without
    spaces, as when two keys are compared (FETCH-20)."""
    company, title, _place = key_parts(dedupe_key)
    return f"{company}|{title}"


def _one_per_job(
    ranked: list[list[Job]], index: dict[str, IndexRow],
    on_drop: Callable[[list[Job]], None] | None = None,
) -> tuple[list[list[Job]], int]:
    """Drop new jobs that are the same company and title as a row already in Notion or a
    better ranked one in this sweep (one posting listed in 8 cities is one job)."""
    seen = {_job_key(key) for key in index}
    out, dropped = [], 0
    for jobs in ranked:
        key = _job_key(jobs[0].dedupe_key)
        if key in seen:
            dropped += len(jobs)  # postings, like the per-source lines
            if on_drop is not None:
                on_drop(jobs)
            continue
        seen.add(key)
        out.append(jobs)
    return out, dropped


def _pick(
    s: Settings,
    deps: SweepDeps,
    ranked: list[list[Job]],
    room: int,
    ranker: Ranker | None,
    today: date,
    summary: SweepSummary,
    say: Progress,
) -> list[list[Job]]:
    """The new jobs you can take, best first; the first `room` are saved.

    Dropped for free (not_a_fit): jobs asking for more than screening.max_years_required
    years (or Senior titles without years in your range), jobs that need a language other
    than English, B2B-only jobs in Poland, jobs that state no visa sponsorship or relocation,
    and jobs where fewer than sweep.min_skill_match of the tools they name are yours. These
    checks run before the daily limit is filled, so the saved jobs are ones screening will
    not skip for these reasons.

    The years, languages and contracts are often only in the full description, so the job
    pages are read in rounds from the top of the list: after each round the jobs that do not
    fit drop out and the next ones are read, until `room + lookahead` fitting jobs are found
    or sweep.fulltext.max_pages pages were read. Then the fitting jobs are ranked again (a
    full description often names skills the snippet left out).
    """
    rules = FitRules.from_settings(s, ranker)
    fits: list[list[Job]] = []
    pending: list[list[Job]] = []
    for jobs in ranked:  # known from the snippet already: free
        reason = not_a_fit(jobs[0], rules)
        if reason:
            _count(summary, reason, jobs)
        else:
            pending.append(jobs)
    cfg = fulltext.Config.from_settings(s)
    if not cfg.enabled or deps.page is None or room <= 0 or not pending:
        return pending
    want = room + int((s.sweep.get("fulltext") or {}).get("lookahead", 15))
    budget, i = cfg.max_pages, 0
    looked: set[int] = set()  # groups whose page was tried above
    while i < len(pending) and len(fits) < want and budget > 0:
        chunk = pending[i:i + want - len(fits)]
        i += len(chunk)
        outcome = fulltext.fill(chunk, replace(cfg, max_pages=budget), deps.page, progress=say)
        looked |= outcome.opened
        budget -= outcome.tried
        summary.full_tried += outcome.tried
        summary.full_read += outcome.read
        for jobs in chunk:
            reason = not_a_fit(jobs[0], rules)
            if reason:
                _count(summary, reason, jobs)
            else:
                fits.append(jobs)
    result = _sort(fits, ranker, today) + pending[i:]
    result = _read_saved(s, deps, cfg, rules, result, room, looked, summary, say)
    if summary.full_tried:
        summary.notes.append(
            f"Full descriptions: read {summary.full_read} of {summary.full_tried} job pages "
            f"(the others kept the short text from their source)."
        )
    return result


def _read_saved(s: Settings, deps: SweepDeps, cfg: fulltext.Config, rules: FitRules,
                result: list[list[Job]], room: int, looked: set[int], summary: SweepSummary,
                say: Progress) -> list[list[Job]]:
    """The jobs about to be saved whose page was never read get it read now (at most
    sweep.fulltext.saved_max_pages), then are checked again. Before 7 Oct a job below the
    rounds above was saved with no description at all: every Pracuj.pl alert job (the email
    gives no text, so they ranked low) waited for a JD and was never screened."""
    unread = [jobs for jobs in result[:room]
              if id(jobs) not in looked and fulltext.needs_text(jobs[0], cfg)]
    most = int((s.sweep.get("fulltext") or {}).get("saved_max_pages", 30))
    if not unread or most <= 0 or deps.page is None:
        return result
    outcome = fulltext.fill(unread, replace(cfg, max_pages=most), deps.page, progress=say)
    summary.full_tried += outcome.tried
    summary.full_read += outcome.read
    dropped: set[int] = set()
    for jobs in unread:
        reason = not_a_fit(jobs[0], rules)
        if reason:
            _count(summary, reason, jobs)
            dropped.add(id(jobs))
    return [jobs for jobs in result if id(jobs) not in dropped]


def _real_ref(ref: str) -> bool:
    """A posting reference that names one posting: "source:id" with a real id (a source
    without an id gives "jooble:" or "jooble:None", the same for every job)."""
    _source, _, posting = ref.partition(":")
    return posting.strip().lower() not in ("", "none", "null")


def run_sweep(
    s: Settings,
    deps: SweepDeps,
    today: date,
    sources: Iterable[str] = SOURCES,
    progress: Progress | None = None,
    state: Any = None,
) -> SweepSummary:
    """Run one sweep. `progress` receives short plain-language status lines (for Telegram).
    With `state` (bot_state), the counts are stored for /sources."""

    def say(text: str) -> None:
        if progress is not None:
            try:
                progress(text)
            except Exception:  # progress must never break the sweep
                log.exception("progress callback failed")

    sources = [name for name in SOURCES if name in set(sources)]
    if deps.page is not None:  # a site that refuses the bot is asked once a sweep (8 Oct)
        deps = replace(deps, page=fulltext.SiteGuard(deps.page, fulltext.blocked_hosts(s)))
    config = deps.config()
    blocked = strategy_gate(config, today, state, s)
    if blocked:
        return SweepSummary(blocked=blocked)

    http.new_run()  # FETCH-40 A: a Workable refusal of the last /fetch is over
    rules = Rules.from_config(s.sweep)
    active = parse_active_countries(config.get("countries.active"))

    summary = SweepSummary(countries=list(active), labels=dict(SOURCE_LABELS))

    def keep(title: str, location: str) -> bool:
        country, city = place(location, rules)
        if not rules.remote_jobs and remote_only(location, title, city):
            return False
        if not place_allowed(country, city, active, rules):
            return False
        why = title_scope(title, rules)
        if why:  # a company board's title the filter left out, for the weekly audit
            summary.watch.title_drop(why, title, f"company board ({location or 'no place'})")
        return why is None

    def may_take(raw: Any) -> bool:
        """The place of a posting the title filter dropped is one you take (or unknown)."""
        country, city = place(raw.location_text, rules, raw.location_area)
        if country is None:
            return True
        if not rules.remote_jobs and remote_only(raw.location_text, raw.title, city):
            return False
        return place_allowed(country, city, active, rules)

    loss = summary.loss
    repo = deps.repo
    if repo is None:
        summary.notes.append("DRY RUN: would write to job_opportunities (no rows written)")
        summary.not_checked.append("Notion: no write target here, nothing was saved")
    say("Checking what is already in your Notion...")
    log.info("loading Job Opportunities index...")
    index: dict[str, IndexRow] = (
        {index_key(row.dedupe_key, row.company): row for row in repo.load_index()} if repo else {}
    )
    log.info("index: %d existing rows", len(index))
    if repo:  # FETCH-40 B: "https://a or https://b" in a URL field
        try:
            reopen.one_link(index.values(), repo, deps.page, lambda url: expired_check.openable(
                url, fulltext.blocked_hosts(s)))
        except Exception:  # never fail a sweep over a link
            log.exception("rows with several links not repaired")
    by_you = reopen.expired_by_you(state) if repo else set()
    # 13 Nov (fetch idea 6): the same job under a title with or without "Engineer" is the
    # same row (only when that variant names one row: two rows stay two).
    by_variant: dict[str, IndexRow | None] = {}
    for key, row in index.items():
        variant = variant_key(key)
        by_variant[variant] = None if variant in by_variant else row
    # FETCH-15: the same job under a shorter or longer title (normalize.same_job_titles), at
    # one company and place, when that names exactly one row.
    by_place: dict[tuple[str, str], list[tuple[str, IndexRow]]] = {}
    for key, row in index.items():
        firm, title, where = key_parts(key)
        by_place.setdefault((firm, where), []).append((title, row))

    def candidate_key(key: str) -> str:
        """FETCH-15 retest (21 Dec, ITDS Krakow): two new jobs of one /fetch under a shorter
        and a longer title (Adzuna, JustJoin IT) are one job: the same group."""
        own = variant_key(key)
        if own in candidates:
            return own
        firm, title, where = key_parts(key)
        for other, group in candidates.items():
            firm2, title2, where2 = key_parts(group[0].dedupe_key)
            if (firm2, where2) == (firm, where) and same_job_titles(title2, title):
                return other
        return own

    def same_titled(key: str) -> IndexRow | None:
        firm, title, where = key_parts(key)
        hits = {id(row): row for other, row in by_place.get((firm, where), [])
                if same_job_titles(other, title)}
        return next(iter(hits.values())) if len(hits) == 1 else None

    def passed_on(job: Job) -> IndexRow | None:
        """FETCH-50: the employer's own row of a job that a job site passed on under a longer
        title, when exactly one row fits."""
        if not job.via:
            return None
        firm, _title, where = key_parts(job.dedupe_key)
        hits = {id(row): row for other, row in by_place.get((firm, where), [])
                if one_of_the_titles(job.role, other)}
        return next(iter(hits.values())) if len(hits) == 1 else None

    by_where: dict[str, list[tuple[str, set[str], IndexRow]]] = {}

    def same_job_named_apart(job: Job) -> IndexRow | None:
        """FETCH-23 C (24 Dec): the row of the same job under a near spelling of the company
        ("Groupe SII" and "Sii", "Rado Bank" for "Rabobank") or with the same words of the
        title in another order or with other signs ("Platform & DevOps Engineer" and "DevOps
        / Platform Engineer"; Schubergphilis, PGGM, Limina), in the same place. Only when
        exactly one row fits. A title with other words ("- AWS", "- Azure") stays its own."""
        _firm_, title, where = key_parts(job.dedupe_key)
        want = set(title.split())  # the Dedupe key's title words, as the other rules
        if len(want) < 2:
            return None
        if not by_where:  # built once: each row's place and title words
            for (firm, place_), rows in by_place.items():
                for other, row in rows:
                    by_where.setdefault(place_, []).append(
                        (row.company or firm, set(other.split()), row))
        hits = {id(row): row for name, words, row in by_where.get(where, [])
                if words == want and near_company(name, job.company)}
        return next(iter(hits.values())) if len(hits) == 1 else None

    # 16 Nov: Motorola renamed a job on its job board ("Junior" added); the new title made a
    # new Dedupe key and a second row, although the old row named the same posting. A posting
    # already on a row is that row (the first row that names it).
    by_posting: dict[str, IndexRow] = {}
    for row in index.values():
        for ref in row.posting_ids:
            if _real_ref(ref):
                by_posting.setdefault(ref, row)
    companies = deps.companies() if "ats" in sources else []
    # 13 Nov: the job boards learned from earlier job links are read with Target Companies.
    learned = (auto_boards.companies(state, companies, discover.skipped(state))
               if "ats" in sources and auto_boards.enabled(s) else [])
    summary.learned_boards = len(learned)

    def collect(name: str) -> SourceResult:
        try:
            if name == "ats":
                return deps.ats(companies + learned, keep, state)
            return getattr(deps, name)()
        except http.HttpError as exc:
            return SourceResult(name=name, skipped_reason=f"{name} failed: {exc}")

    # The sources are independent: they are searched at the same time.
    labels = [SOURCE_LABELS[name] for name in sources]
    say(f"Searching {', '.join(labels)}...")

    def source_done(finished: int, total: int) -> None:
        if finished < total:
            say(f"Searching: {finished} of {total} sources done")

    def waiting(names: list[str], seconds: float) -> None:
        still = ", ".join(SOURCE_LABELS[name] for name in names)
        log.info("still waiting for: %s (%d min)", still, seconds // 60)
        say(f"Searching: waiting for {still} ({int(seconds // 60)} min)")

    minutes = float(s.sweep.get("source_minutes", DEFAULT_SOURCE_MINUTES))

    def late(name: str) -> SourceResult:
        log.warning("%s took longer than %g min: left out of this /fetch", name, minutes)
        return SourceResult(name=name, skipped_reason=(
            f"{SOURCE_LABELS[name]} took longer than {minutes:g} min: left out of this "
            "/fetch (the next /fetch reads it again)"))

    workers = max(1, int(s.sweep.get("workers", 8)))
    results: list[SourceResult] = run_all(collect, sources, workers, source_done,
                                          limit=minutes * 60, late=late, waiting=waiting)
    for name, result in zip(sources, results, strict=True):
        summary.sources[name] = len(result.postings)
        log.info("%s: %d postings collected", name, len(result.postings))
        if result.emails is not None:
            summary.alert_emails = result.emails
            log.info("%s: %d alert emails read", name, result.emails)
        summary.not_supported += len(result.not_supported)
        summary.blocked_sites.extend(result.blocked)
        summary.no_board_sites.extend(result.no_board)
        if result.busy:  # FETCH-40 A: busy is not blocked, the next /fetch reads them
            summary.not_checked.append(
                f"Job boards that were busy (HTTP 429), read at the next /fetch: "
                f"{', '.join(result.busy)}")
        summary.not_checked.extend(result.problems)
        if result.read_line:
            summary.adzuna_line = result.read_line
            loss.notes.append(result.read_line)
        if result.workday_line:
            summary.workday_line = result.workday_line
        # Companies, not rows: Infosys, Infosys (IE) and Infosys (NL) count once (43 rows
        # were shown as 43 companies on 6 Oct).
        summary.own_site_count += len({ats.canon_name(n) for n in result.own_site})
        if result.skipped_reason:
            # LOG-21 G: a source you never set up or switched off is no problem to look at
            quiet = (name in OPTIONAL_SOURCES and "missing" in result.skipped_reason
                     or "disabled in" in result.skipped_reason
                     or "switched off" in result.skipped_reason)
            log.log(logging.INFO if quiet else logging.WARNING, "%s", result.skipped_reason)
            summary.notes.append(result.skipped_reason)
            problem = ("not set up yet" if "missing" in result.skipped_reason
                       else "too slow this time" if "took longer" in result.skipped_reason
                       # F26-04: the reason, not only "failed" (B-01: the m02 token)
                       else "failed: a Gmail token needs a fix (/gmailtoken)"
                       if "/gmailtoken" in result.skipped_reason
                       else "failed this time")
            summary.not_checked.append(f"{SOURCE_LABELS[name]}: {problem}")
        summary.notes.extend(result.notes)
        for teaser in result.teasers:  # FETCH-33 B: named in /fetchreport, never saved
            loss.add(result.name, TEASER_FOUND if teaser.full_found else TEASER, teaser.label)
            summary.teasers += 0 if teaser.full_found else 1

    total = sum(len(result.postings) for result in results)
    log.info("normalising and writing %d postings...", total)
    say(f"Found {total} jobs. Saving to your Notion...")
    done = 0
    touched: dict[str, tuple[str, str]] = {}  # dedupe key -> (label, ghost risk)
    with_body: set[str] = set()
    reopened: list[str] = []  # Expired rows that came back (FETCH-40 B)
    on_board: set[str] = set()  # rows a company's own board listed in this /fetch
    with_full: set[str] = set()  # rows whose page has a full text, or was checked for one
    dry_ids = 0
    new_rows: dict[str, str] = {}  # FETCH-18 step 3: page id -> label of each new job

    full_min = fulltext.Config.from_settings(s).full_min

    def update_existing(row: IndexRow, job: Job) -> None:
        plan_update = update_plan(row, job, today)
        flag = agency_flag(job.country)
        if not set(row.visa_flags) & {flag, AGENCY_IE, AGENCY} and agency_by_name(
                row.company or job.company, config):
            # Saved before /fetch marked agencies (Verks Recruitment, 1 Oct): mark it now,
            # keeping the flags it has.
            plan_update.props["Visa flags"] = [*row.visa_flags, flag]
            plan_update.row.visa_flags = plan_update.props["Visa flags"]
        if job.source == reopen.COMPANY_BOARD:
            on_board.add(row.page_id)
        back = (reopen.props(row, job, by_you, today)
                if repo and row.page_id not in reopened else {})
        if back:  # FETCH-40 B: Expired, and open on the company's own board
            old_url = row.url
            plan_update.props.update(back)
            plan_update.row.status, plan_update.row.url = back["Status"], back["URL"]
            plan_update.row.skip_reason = plan_update.row.expires = None
            plan_update.moved_link = old_url if old_url and old_url != job.url else None
            summary.reopened.append(_label(job))
            reopened.append(row.page_id)
        if repo:
            repo.update(row.page_id, plan_update.props)
            if plan_update.moved_link:  # a better link replaced it: keep the old one too
                repo.append_body(row.page_id, [
                    f"Also posted at: {link}" for link in
                    reopen.links_in(plan_update.moved_link) or [plan_update.moved_link]])
            full = (bool(job.description) and not job.description_is_snippet
                    and len(job.description or "") >= full_min)
            if job.description and (row.page_id not in with_body or (
                    # FETCH-33 C (28 Dec, Txo PL): a full text after a teaser of the same
                    # /fetch is written too; screening reads the newest one.
                    full and row.page_id not in with_full)):
                # Only rows seen so far through email alerts or snippet boards can lack a
                # description: every other source writes one when it creates the row.
                # Checking just those rows halves the Notion requests on a daily re-sweep.
                # FETCH-22 A (24 Dec, Devire, Sii, Reply): a NoFluffJobs copy with the full
                # text was dropped because the row's page already held a snippet or a
                # "Company site check" note. A full text is kept whenever the page has no
                # full description yet; a snippet only on an empty page, as before.
                if _may_lack_body(row, full) and _lacks(repo, row.page_id, job, full_min):
                    repo.append_body(row.page_id, description_blocks(job))
                with_body.add(row.page_id)
                if full:
                    with_full.add(row.page_id)
        index[job.dedupe_key] = plan_update.row
        if plan_update.repost:
            summary.reposts += 1
        else:
            summary.updated += 1
        place = row.city or job.city or job.country
        label = f"{row.company or job.company}, {row.role or job.role} ({place})"
        touched[job.dedupe_key] = (label, plan_update.props["Ghost job risk"])

    def create_new(job: Job, group: list[Job]) -> None:
        nonlocal dry_ids
        text_from = longest_text(group, full_min)  # FETCH-33 C: the merged postings' best text
        if text_from is not job:
            job = replace(job, description=text_from.description,
                          description_is_snippet=text_from.description_is_snippet,
                          description_origin=text_from.description_origin,
                          years_required=text_from.years_required,
                          experience=text_from.experience)
        plan = create_plan(job, today)
        if agency_by_name(job.company, config):  # kept and marked: no cold mails (30 Sep)
            plan["Visa flags"] = [agency_flag(job.country)]
        blocks = description_blocks(replace(job, source=text_from.source))
        if repo:
            page_id = repo.create(plan, blocks)
        else:
            dry_ids += 1
            page_id = f"dry-run-{dry_ids}"
        if blocks:
            with_body.add(page_id)
            with_full.add(page_id)  # the longest text of its postings is on the page
        index[job.dedupe_key] = IndexRow(
            page_id=page_id, dedupe_key=job.dedupe_key, posting_ids=[job.posting_ref],
            times_seen=1, first_seen=today, posted_date=job.posted_date, url=job.url,
            salary=job.salary, years_required=job.years_required,
            company=job.company, role=job.role, city=job.city,
        )
        summary.new += 1
        summary.new_by_country[job.country] = summary.new_by_country.get(job.country, 0) + 1
        if repo:
            new_rows[page_id] = _label(job)
        touched[job.dedupe_key] = (_label(job), plan["Ghost job risk"])

    # Pass 1: rows already in Notion are updated; new jobs wait to be ranked.
    candidates: dict[str, list[Job]] = {}  # dedupe key -> postings, first one creates
    seen: list[Job] = []  # every posting in scope, for the LinkedIn cross-match
    skipped_jobs: set[tuple[str, str]] = set()  # (company|title, reason) left out (LOG-10)
    max_age = max_posted_age(s)
    ats_age = ats_max_posted_age(s)
    summary.max_age_days = max_age
    summary.ats_age_days = ats_age if ats.SOURCE in sources else None
    for result in results:
        for raw in result.postings:
            done += 1
            if done % PROGRESS_EVERY == 0:
                log.info("... %d of %d postings processed", done, total)
                say(f"Saving to your Notion: {done} of {total} jobs checked")
            outcome = normalize(raw, rules, active)
            if isinstance(outcome, Skipped):
                why = outcome.reason.split(" (")[0]
                # LOG-10 (24 Nov): 19 Sii "Senior Technical Product Owner" postings in 19
                # cities were 19 "title not DevOps-type" and only 7 "same job in another
                # city". A job left out for a reason is counted once; its other cities are
                # "same job in another city", like the saved jobs' other cities.
                job = (_job_key(dedupe_key(raw.company, raw.title, None, "")), why)
                if job in skipped_jobs:
                    summary.other_cities += 1
                    loss.add(raw.source, OTHER_CITY, f"{raw.title} | {raw.company} | "
                                                     f"{raw.location_text or '(no place)'}")
                    continue
                skipped_jobs.add(job)
                summary.skipped += 1
                summary.skipped_by[why] = summary.skipped_by.get(why, 0) + 1
                loss.add(raw.source, SKIP_WORDS.get(why, why),
                         f"{raw.title} | {raw.company} | {raw.location_text or '(no place)'}")
                if why.startswith("title") and may_take(raw):
                    summary.watch.title_drop(
                        outcome.reason, raw.title,
                        f"{raw.company} ({raw.location_text or 'no place'})")
                log.debug("skipped %s: %s", raw.title, outcome.reason)
                continue
            seen.append(outcome)
            row = (index.get(outcome.dedupe_key)
                   or (by_posting.get(outcome.posting_ref) if _real_ref(outcome.posting_ref)
                       else None)
                   or by_variant.get(variant_key(outcome.dedupe_key))
                   or same_titled(outcome.dedupe_key)
                   or same_job_named_apart(outcome) or passed_on(outcome))
            old = row is None and too_old(outcome, today,
                                          age_limit(outcome.source, max_age, ats_age))
            if outcome.source == gmail_alerts.SOURCE and row is None:
                # 13 Nov (fetch idea 3): which alert brings old jobs (set it to daily)
                counts = summary.alert_age.setdefault(outcome.board or "Alert", [0, 0])
                counts[0] += 1 if old else 0
                counts[1] += 1
            if old:
                summary.too_old += 1
                loss.add(outcome.source, TOO_OLD, _label(outcome))
            elif row is None:
                group = candidates.setdefault(candidate_key(outcome.dedupe_key), [])
                if group and _title_words(outcome) > _title_words(group[0]):
                    group.insert(0, outcome)  # the longer title is the row (FETCH-15)
                else:
                    group.append(outcome)
            else:
                try:
                    update_existing(row, outcome)
                    loss.add(outcome.source, ALREADY)
                except http.HttpError as exc:
                    log.warning("could not update %s: %s", _label(outcome), exc)
                    summary.not_written.append(_label(outcome))
                    loss.add(outcome.source, NOT_WRITTEN, _label(outcome))

    # Pass 2: keep the best new jobs up to what is left of today's limit (free, no LLM).
    if repo:
        reopen.note_listed(state, reopened, on_board, today)
    if repo and reopened:
        _screen_again(repo, state, reopened, today, full_min)
    limit = max(0, int(s.sweep.get("daily_new_limit", DEFAULT_DAILY_NEW_LIMIT)))
    used = _used_today(state, today)
    # 0: no daily limit, every new job that passes the rules is saved.
    room = max(0, limit - used) if limit else sum(len(jobs) for jobs in candidates.values())
    ranker = _ranker(deps) if candidates else None
    ranked = _sort(list(candidates.values()), ranker, today)
    ranked, other_cities = _one_per_job(
        ranked, index, lambda jobs: [loss.add(j.source, OTHER_CITY, _label(j)) for j in jobs])
    summary.other_cities += other_cities
    ranked = _pick(s, deps, ranked, room, ranker, today, summary, say)
    kept = ranked[:room]
    saved_scores: dict[str, int] = {}
    for jobs in kept:
        try:
            create_new(jobs[0], jobs)
            loss.add(jobs[0].source, SAVED)
            saved_scores[index[jobs[0].dedupe_key].page_id] = (
                ranker.score(jobs[0], today) if ranker else 0)
        except http.HttpError as exc:  # one refused row never stops the other jobs
            log.warning("could not save %s: %s", _label(jobs[0]), exc)
            summary.not_written.append(_label(jobs[0]))
            for job in jobs:
                loss.add(job.source, NOT_WRITTEN, _label(job))
            continue
        for extra in jobs[1:]:  # the same job twice in one sweep: a second posting ID
            try:
                update_existing(index.get(extra.dedupe_key) or index[jobs[0].dedupe_key], extra)
                loss.add(extra.source, MERGED)
            except http.HttpError as exc:
                log.warning("could not update %s: %s", _label(extra), exc)
                loss.add(extra.source, NOT_WRITTEN, _label(extra))
    summary.not_kept = len(ranked) - len(kept)
    for jobs in ranked[len(kept):]:
        for job in jobs:
            loss.add(job.source, DAILY_LIMIT, _label(job))
    if summary.not_kept:
        summary.notes.append(
            f"Kept the best {len(kept)} of {len(ranked)} new jobs (daily limit {limit}, "
            f"{used} already added today). {summary.not_kept} weaker matches were not saved."
        )
    if repo and state is not None and kept:
        try:
            state.set(DAY_KEY, {"date": today.isoformat(), "count": used + len(kept)})
            best.record(state, today, saved_scores)
        except Exception:  # never fail a sweep over the counter
            log.exception("could not store the daily new-job count or today's best jobs")

    # Clean inbox (C2, 26 Oct): alert mails with a job are archived and marked read, after
    # their jobs were saved. Off unless Config alerts.tidy is "true".
    found_mails = {name: mails for r in results for name, mails in r.alert_mails.items()}
    if found_mails and inbox_tidy.enabled(config):
        try:
            summary.tidy = inbox_tidy.tidy(
                dict(gmail_alerts.mailboxes(s)), found_mails,
                str((s.sweep.get("gmail") or {}).get("label") or "Job Alerts"))
        except Exception:  # never fail a sweep over the inbox
            log.exception("inbox tidy failed")

    # Company discovery and the "company site missed it" check (C1, 26 Oct).
    if (s.sweep.get("discover") or {}).get("enabled", True):
        try:
            read = [n for r in results for n in r.read]
            found = discover.find(seen, companies or deps.companies(), read, config,
                                  discover.skipped(state), today)
            summary.site_missed = found.missed[:discover.MAX_MISSED]
            job_links.note_incomplete(state, found.missed_companies, today)
            summary.new_companies = discover.record(state, found, today)
            if deps.employers is not None:  # FETCH-44
                say("Looking for companies with a form the autopilot can fill")
                # keep() also counts what it drops, for the weekly audit: not wanted here
                summary.form_employers = deps.employers(
                    state, lambda title, location: not title_scope(title, rules)
                    and place_allowed(*place(location, rules), active, rules), today)
        except Exception:  # never fail a sweep over the suggestions
            log.exception("company discovery failed")
    if auto_boards.enabled(s):
        try:
            summary.boards_learned = auto_boards.from_jobs(
                state, seen, companies or deps.companies(), config, discover.skipped(state),
                today, s)
        except Exception:  # never fail a sweep over the learned boards
            log.exception("learning job boards failed")

    # Pass 3: alert rows (LinkedIn, blocked boards) without a description, from the same
    # job on another site.
    if repo and (s.sweep.get("crossmatch") or {}).get("enabled", True):
        try:
            boards = crossmatch.waiting_boards(
                (s.sweep.get("gmail") or {}).get("sender_boards") or {},
                fulltext.blocked_hosts(s)) + crossmatch.SNIPPET_BOARDS
            filled = crossmatch.fill_linkedin(
                repo, seen, fulltext.Config.from_settings(s), deps.page, with_body,
                max_pages=int((s.sweep.get("crossmatch") or {}).get("max_pages", 10)),
                progress=say, boards=boards)
            summary.linkedin_filled = filled.labels
        except Exception:  # never fail a sweep over the cross-match
            log.exception("LinkedIn cross-match failed")

    # Pass 3a (FETCH-30 A, 24 Dec): freehire.me is asked for every waiting job first; the slow
    # look-up below reached only about 9 jobs in its time and the copy check was its last step.
    if repo and freehire.enabled(s):
        from jobengine.sweep import freehire_pass

        try:
            quick = freehire_pass.run(s, repo, state, today,
                                      fulltext.Config.from_settings(s).full_min,
                                      fulltext.blocked_hosts(s), progress=say)
            summary.freehire_asked = quick.asked
            summary.freehire_filled = quick.filled
            with_body.update(quick.page_ids)
            if quick.stopped:
                summary.notes.append(f"freehire.me: {quick.stopped}")
        except Exception:  # never fail a sweep over the quick pass
            log.exception("freehire.me quick pass failed")

    # Pass 3b: alert rows get their own link on the company's site (28 Oct), so screening has
    # the description and the autopilot can open the form.
    waiting_facts: dict[str, str] = {}  # FETCH-43: the pages read for it
    unreached: list[str] = []
    waiting_why: dict[str, str] = {}  # FETCH-18 step 3: page id -> why it has no description
    if repo and deps.links is not None and job_links.enabled(s):
        try:
            boards = _link_boards(s)
            found = deps.links(repo, config, state, today, boards, with_body, say,
                               companies or deps.companies(), set(new_rows))
            summary.direct_links = found.labels
            summary.direct_links_tried = found.tried
            summary.direct_links_again = getattr(found, "again", 0)
            summary.ghost_jobs = list(getattr(found, "ghosts", []))
            summary.same_link_jobs = list(getattr(found, "same", []))
            summary.no_company = list(getattr(found, "no_company", []))
            summary.reposted = list(getattr(found, "deleted", []))
            summary.boards_learned += [n for n in getattr(found, "boards_learned", [])
                                       if n not in summary.boards_learned]
            summary.not_on_site_yet = getattr(found, "not_yet", 0)
            summary.site_unchecked = getattr(found, "unchecked", 0)
            waiting_why = dict(getattr(found, "waiting", {}) or {})
            waiting_facts = dict(getattr(found, "facts", {}) or {})
            unreached = list(getattr(found, "unreached", []) or [])
        except Exception:  # never fail a sweep over the link search
            log.exception("direct job links failed")

    # Pass 3c (5 Nov): the companies the bot added to Target Companies get their empty
    # columns filled (Careers URL, Domain, Hub / City, Tier, IND sponsor).
    if deps.details is not None and company_details.enabled(s):
        try:
            summary.details_filled = list(deps.details(config, state, today, say).filled)
        except Exception:  # never fail a sweep over the company details
            log.exception("Target Companies details failed")

    # Pass 4: saved rows that still wait for a description get their page read (8 Oct).
    if repo and deps.page is not None:
        try:
            summary.backfilled = backfill.fill_waiting(
                repo, deps.page, with_body,
                max_pages=int((s.sweep.get("fulltext") or {}).get(
                    "backfill_pages", backfill.DEFAULT_PAGES)),
                progress=say, state=state, today=today,
                blocked=fulltext.blocked_hosts(s),
                full_min=fulltext.Config.from_settings(s).full_min)
        except Exception:  # never fail a sweep over the backfill
            log.exception("descriptions for saved jobs failed")

    # Pass 4b (10 Nov, your request): closed postings leave the list in every /fetch, not
    # only in the weekly check: HTTP 404 or 410, a closed-posting text, a past end date, and
    # LinkedIn jobs older than sweep.link_check.linkedin_days. No AI, plain page reads.
    link_cfg = expired_check.fetch_settings(s.sweep)
    if repo and deps.closed_page is not None and link_cfg.get("enabled", True):
        try:
            from jobengine.screen.runner import job_row

            say("Checking which listed jobs closed")
            open_rows = [job_row(pid, v) for pid, v in repo.query_rows(
                select_filter("Status", *expired_check.FETCH_STATUSES))]
            closed = expired_check.after_fetch(
                open_rows, deps.closed_page, today, state,
                {**link_cfg, "blocked_hosts": fulltext.blocked_hosts(s)}, repo.update,
                get_json=deps.closed_json)
            summary.closed_jobs = [f"{row.company}, {row.role}: {why}"
                                   for row, why in closed.closed]
            summary.closed_checked = closed.checked
        except Exception:  # never fail a sweep over the link check
            log.exception("closed job check failed")

    # Pass 4c (FETCH-07, 15 Dec): rows saved before FETCH-04 lose their mail tracking link
    # (IrishJobs), once; nothing is opened.
    if repo and not tidy_links.done(state):
        try:
            tidy_links.run(repo, state, rules, f"{today:%d %b}")
        except Exception:  # never fail a sweep over the clean-up
            log.exception("tidying old tracking links failed")

    # Pass 5 (DEV only, 2 Nov): old descriptions rewritten tidy, a batch per /fetch.
    if repo and tidy_bodies.enabled(s):
        try:
            tidied = tidy_bodies.run(s, repo, state, progress=say)
            summary.tidied = (tidied.checked, tidied.rewritten, tidied.left)
        except Exception:  # never fail a sweep over the clean-up
            log.exception("tidying old descriptions failed")

    if repo and new_rows:  # FETCH-18 step 3: full description for X of Y new jobs, and why not
        _new_descriptions(summary, repo, new_rows, waiting_why,
                          fulltext.Config.from_settings(s).full_min)
    if repo and state is not None:  # FETCH-26 A: the 7-day rate against the 90% line
        try:
            _description_rate(summary, repo, state, today,
                              fulltext.Config.from_settings(s).full_min)
        except Exception:  # never fail a sweep over the count
            log.exception("description rate not counted")
        try:
            _find_described(repo, state, with_body, today,
                            fulltext.Config.from_settings(s).full_min)
        except Exception:  # never fail a sweep over this list
            log.exception("jobs with a full description not listed")
    if repo and deps.research is not None:  # FETCH-43: every waiting job on the work list
        say("Writing the jobs without a description to the work list")
        summary.research_line = jd_research.note_run(lambda: jd_research.sync(
            deps.research(), repo, state, s.app_env, today,
            fulltext.Config.from_settings(s).full_min,
            {pid: f"{why}. {waiting_facts.get(pid, '')}".strip()
             for pid, why in waiting_why.items()}, unreached,
            new_rows=bool(s.sweep.get("jd_research_new_rows", True))))
    high = sorted(label for label, risk in touched.values() if risk == "High")
    summary.high_ghost = len(high)
    summary.high_ghost_jobs = high
    # LOG-09: the Run Log's "Sites blocked" is the number this report lists under "Blocked us".
    run_log.set_sites_blocked(len(summary.blocked_sites))
    if state is not None:
        try:
            state.set(LAST_SUMMARY, {"at": today.isoformat(), "new": summary.new,
                                     "updated": summary.updated,
                                     "sources": dict(summary.sources),
                                     "blocked_sites": summary.blocked_sites,
                                     "no_board_sites": summary.no_board_sites})
        except Exception:  # never fail a sweep over the /sources counters
            log.exception("could not store the sweep summary")
        try:
            state.set(LAST_REPORT, loss.to_state(today.isoformat()))
        except Exception:  # never fail a sweep over the loss report
            log.exception("could not store the loss report")
        try:
            filter_watch.save(state, today, summary.watch, loss.by_source, summary.labels,
                              KEPT_BUCKETS, SAVED)
        except Exception:  # never fail a sweep over the weekly filter review
            log.exception("could not store the week's dropped titles")
    day_ledger.add_sweep(summary.sources, summary.new, summary.updated)
    return summary
