"""The work list of the jobs without a description (FETCH-43, 29 Dec, your request).

Until now the reason a job waits for /jd was only in Telegram and on the Run Log page. At the end
of each /fetch every waiting job is put in the table "JD research: why the description was not
found", one row for each problem (track/problem_rows.py): four PGGM jobs without a careers page
are one row with Jobs affected 4.

- The problem is the root cause at the place where it is fixed: the company, or the job site when
  the site is the cause (IrishJobs links that open a search page). "Not clear yet" is by company.
- The root cause is one of the column's own options, chosen from what the look-up recorded. When
  that is not sure: "Not clear yet".
- "What the bot wrote" holds the facts: the reason, the pages read with their answers, and what
  was not tried.
- A job that got its description is marked as solved; when every job of a row is, Research is Done.
  A job that expired or was skipped only leaves the count of the next runs: its problem is not
  solved.

FETCH-45 C (30 Dec, your rule "no duplicates"): a job is on one open row only. Before a row is
added, the job is looked for on the open rows of its company and its job site, also those a person
made. "Not clear yet" joins the company's open row; a clearer cause replaces it; a cause that a
person wrote stays. A job found on two open rows leaves the weaker one.

DEV and prod share the table; the PC bot does not write it. DEV adds no rows (FETCH-45 D, settings
sweep.jd_research_new_rows): it only joins rows that are there. A failure never stops a /fetch.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from jobengine.screen.models import JobRow
from jobengine.sweep.normalize import dedupe_company
from jobengine.track import problem_rows

log = logging.getLogger("jobengine.sweep")

KEY = "jd_research"  # bot_state, see problem_rows.Rows
STATUS, TO_DO, DONE = "Research", "To do", "Done"
RESEARCHER = "Bot"
MAX_JOBS = 300  # waiting jobs handled in one run, newest first
MAX_PAGES = 120  # job pages read for an older reason in one run

BLOCKED = "Site blocks or did not answer the bot"
NOT_FOUND = "Careers page not found or wrong"
NOT_FOLLOWED = "Careers page found but its job list not followed"
BROWSER = "Needs a browser (JavaScript list)"
CLOSED = "Closed or not found any more"
BOARD_ONLY = "Only on job boards the bot may not open"
WRONG_NAME = "Wrong company name in the row"
UNCLEAR = "Not clear yet"

NOT_REACHED = ("not looked up on the company's site yet: the time, the searches or the browser "
               "pages of this run ran out before this job")
NO_REASON = "no full description on its page, and no look-up of the company's site is recorded"
ONLY_INTRO = "only an introduction: the text on its page names no requirement"
_HTTP = re.compile(r"HTTP \d{3}|no answer", re.I)


@dataclass(frozen=True)
class Cause:
    root: str
    site: str = ""  # the job site, when it is the cause; "" when the company is


def cause_of(row: JobRow, reason: str) -> Cause:
    """The root cause of one waiting job, from the look-up's own words."""
    from jobengine.sweep.job_links import NOT_COMPANIES
    from jobengine.sweep.normalize import canon
    from jobengine.sweep.sources.gmail_alerts import SEARCH_PAGES

    site = str(row.board or "")
    if site in SEARCH_PAGES and _search_page(row.url):
        return Cause(BOARD_ONLY, site)
    if canon(row.company) in NOT_COMPANIES:
        return Cause(WRONG_NAME)
    why = reason.lower()
    if "did not answer the bot" in why:
        return Cause(BLOCKED)
    if "its page could not be read" in why:
        return Cause(BLOCKED if _HTTP.search(reason) else
                     BROWSER if "no job text" in why else UNCLEAR)
    if "needs the browser" in why:
        return Cause(BROWSER)
    if "no careers page found" in why or "does not list all its jobs" in why:
        return Cause(NOT_FOUND)
    if "did not answer or listed no jobs" in why:
        pages = reason.partition("Pages read:")[2]
        return Cause(BLOCKED if _HTTP.search(pages) else NOT_FOLLOWED)
    if "own job list" in why and "not on" in why:
        return Cause(CLOSED)
    return Cause(UNCLEAR)


def _search_page(url: str | None) -> bool:
    """The link opens the job site's search, not a job (irishjobs.ie/jobs/devops?sort=2)."""
    return bool(re.search(r"/jobs/[^/?]+/?(?:\?.*)?$", str(url or "")))


def clean_link(url: str | None) -> str:
    """LinkedIn as /jobs/view/<id>/, Adzuna without its tracking part; others as they are."""
    from jobengine.screen.jd_capture import linkedin_posting_id

    link = str(url or "")
    posting = linkedin_posting_id(link)
    parts = urlsplit(link)
    host = (parts.hostname or "").lower()
    if posting:
        return urlunsplit((parts.scheme, parts.netloc,
                           f"/jobs/view/{posting.split(':', 1)[1]}/", "", ""))
    if "linkedin." in host or "adzuna." in host:
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    return link


def job_ref(row: JobRow) -> problem_rows.JobRef:
    where = row.city or row.country or ""
    return problem_rows.JobRef(row.page_id, " ".join(
        f"{row.company}, {row.role}{f' ({where})' if where else ''}".split()))


def problem_of(row: JobRow, reason: str) -> problem_rows.Problem:
    cause = cause_of(row, reason)
    place = f"site:{cause.site.casefold()}" if cause.site else dedupe_company(row.company)

    def same(values: Mapping[str, Any]) -> bool:
        if values.get("Root cause") != cause.root:
            return False
        company = str(values.get("Company") or "")
        return (company.casefold() == cause.site.casefold() if cause.site
                else dedupe_company(company) == place)

    where = ", ".join(p for p in (row.city, row.country) if p)
    new: dict[str, Any] = {
        "Job": (f"{cause.site}: the link opens a search page" if cause.site
                else f"{row.company}, {row.role}"),
        "Company": cause.site or row.company, "Role": row.role, "Place": where,
        "Board": row.board or "", "Saved link": clean_link(row.url) or None,
        "Job row": problem_rows.page_link(row.page_id),
        "Found by /fetch": row.first_seen or row.swept_date,
        "What the bot wrote": reason, "Root cause": cause.root, "Researcher": RESEARCHER}
    return problem_rows.Problem(f"{cause.root}|{place}", same, new)


def _place(row: JobRow, values: Mapping[str, Any]) -> str:
    """The company or job site a saved row is about, as in a problem's key."""
    company = str(values.get("Company") or "")
    if row.board and company.casefold() == str(row.board).casefold():
        return f"site:{company.casefold()}"
    return dedupe_company(company)


def _on_rows(rows: problem_rows.Rows, row: JobRow, job: problem_rows.JobRef) -> list[str]:
    """The open rows that have this job, among those of its company and its job site."""
    name = dedupe_company(row.company)
    near = rows.open_rows(lambda v: _place(row, v) in (
        name, f"site:{str(row.board or '').casefold()}"))
    known = {r for r in (rows.jobs.get(problem_rows.bare(row.page_id)) or {}).values()}
    if len(near) == 1 and near[0] in known:
        return near  # nothing to read: the bot put it there
    return [r for r in near if rows.holds(r, job)]


def _settle(rows: problem_rows.Rows, row: JobRow, job: problem_rows.JobRef,
            problem: problem_rows.Problem, reason: str, on: list[str]) -> None:
    """The job keeps one of the open rows it is on."""
    new = str(problem.new["Root cause"])

    def cause(r: str) -> str:
        return str(rows.values[r][1].get("Root cause") or "") or UNCLEAR

    def by_bot(r: str) -> bool:
        return rows.values[r][1].get("Researcher") == RESEARCHER

    keep = min(on, key=lambda r: (cause(r) == UNCLEAR, by_bot(r), cause(r) != new))
    for other in on:
        if other != keep:
            rows.leave(other, job)
    columns: dict[str, Any] = {}
    if new not in (UNCLEAR, cause(keep)) and (cause(keep) == UNCLEAR or by_bot(keep)):
        there = [r for r in rows.open_rows(problem.same) if r != keep]
        if there or not (cause(keep) == UNCLEAR or rows.alone(keep, job)):
            rows.leave(keep, job)  # its own cause has a row, or the others here keep theirs
            rows.add(problem, job)
            return
        columns = {"Root cause": new, "What the bot wrote": reason}
    root = columns.get("Root cause") or cause(keep)
    rows.values[keep][1].update(columns)
    rows.stay(keep, f"{root}|{_place(row, rows.values[keep][1])}", job, columns)


def note_on_page(blocks: Iterable[str]) -> str:
    """The newest "Company site check (date): ..." of a job's page, "" when it has none."""
    from jobengine.screen.runner import only_introduction
    from jobengine.sweep.job_links import NOTE

    blocks = list(blocks)
    if only_introduction(blocks):  # SCREEN-20
        return ONLY_INTRO
    notes = [text for text in blocks if text.startswith(NOTE)]
    return notes[-1] if notes else ""


def source_of(blocks: Iterable[str]) -> str:
    """"copy on freehire.me (Workday)": where a job's description came from."""
    from jobengine.sweep.crossmatch import DESCRIPTION_HEADER

    heads = [t for t in blocks if t.startswith(DESCRIPTION_HEADER)]
    text = heads[-1].removeprefix(DESCRIPTION_HEADER).strip(" :") if heads else ""
    text = re.sub(r"\(?https?://\S+", "", text).split("(direct link", 1)[0]
    return text.replace(", for reading only", "").rstrip(" (,").strip()[:80]


def _found(values: Mapping[str, Any], lines: list[problem_rows.Line]) -> dict[str, Any]:
    """The columns of a row whose jobs are all solved: which source gave the text, unless you
    wrote something there. A row whose jobs all moved to a clearer cause gets nothing."""
    hows = list(dict.fromkeys(line.how for line in lines if line.how))
    if values.get("What I found") or not hows:
        return {}
    return {"What I found": f"Solved: the text came from {'; '.join(hows)}"[:1500]}


def sync(table: Any, repo: Any, state: Any, env: str, today: date, full_min: int,
         reasons: Mapping[str, str], unreached: Iterable[str] = (),
         only: set[str] | None = None, new_rows: bool = True) -> problem_rows.Outcome | None:
    """Bring the table up to date. `reasons`: page id -> what this run's look-up found out.
    `only`: just these jobs and nothing solved (after a /screen). None: nothing to do."""
    from jobengine.screen.runner import description, job_row, waiting_for_jd

    if table is None or repo is None:
        return None
    waiting = waiting_for_jd(repo, state)
    waiting.sort(key=lambda r: r.first_seen or r.swept_date or date.min, reverse=True)
    if only is not None:
        waiting = [r for r in waiting if r.page_id in only]
        if not waiting:
            return None
    rows = problem_rows.Rows(
        table, state, KEY, env, today, STATUS, TO_DO, DONE,
        on_close=_found, new_rows=new_rows)
    out_of_time = set(unreached)
    reads = 0
    todo: list[tuple[JobRow, str, problem_rows.Problem]] = []
    for row in waiting[:MAX_JOBS]:
        reason = reasons.get(row.page_id, "")
        job = job_ref(row)
        known = rows.saved_keys(row.page_id)
        unclear = {k for k in known if k.startswith(f"{UNCLEAR}|")}
        on = _on_rows(rows, row, job)
        if not reason and known and not unclear and len(on) < 2:
            for key in known:  # nothing new about it: the same problem
                rows.add(problem_rows.Problem(key, lambda values: False,
                                              problem_of(row, "").new), job_ref(row))
            continue
        if not reason and reads < MAX_PAGES:
            reads += 1
            try:  # an earlier run's note says why
                reason = note_on_page(repo.read_body(row.page_id))
            except Exception as exc:  # Notion did not answer: it stays unclear
                log.info("page of %s not read for the work list: %s", row.page_id, exc)
        if not reason:
            reason = NOT_REACHED if row.page_id in out_of_time else NO_REASON
        todo.append((row, reason, problem_of(row, reason)))
    # The clear ones first: a job that is not clear yet joins its company's row.
    for row, reason, problem in sorted(todo, key=lambda t: t[2].new["Root cause"] == UNCLEAR):
        job = job_ref(row)
        on = _on_rows(rows, row, job)
        if not on and problem.new["Root cause"] == UNCLEAR:
            name = dedupe_company(row.company)
            on = rows.open_rows(lambda v, name=name: dedupe_company(
                str(v.get("Company") or "")) == name)[:1]
            new = next((p for key, (p, _jobs) in rows.creates.items()
                        if key.endswith(f"|{name}")), None)
            if not on and new is not None:
                problem = new
        if on:
            _settle(rows, row, job, problem, reason, on)
            continue
        for key in rows.saved_keys(row.page_id) - {problem.key}:  # one row for each job
            rows.drop(row.page_id, key)
        rows.add(problem, job)
    if only is None:
        here = {problem_rows.bare(r.page_id) for r in waiting}
        for page_id in [p for p in rows.jobs if p not in here]:
            values = repo.get_values(page_id)
            blocks = repo.read_body(page_id) if values else []
            solved = bool(values) and description(blocks, full_min)[1] == "full"
            for key in list(rows.keys(page_id)):
                if solved:
                    rows.solve(page_id, key, source_of(blocks) or "its page")
                elif not values or job_row(page_id, values).status not in ("New", "Approved"):
                    rows.jobs[page_id].pop(key, None)  # gone: the problem itself stays open
    return rows.save()


def note_run(run: Callable[[], problem_rows.Outcome | None]) -> str:
    """One line for the /fetch report ("" when the table is not written here)."""
    try:
        out = run()
    except Exception:  # never fail a /fetch over its work list
        log.exception("the JD research table was not updated")
        return "The JD research table could not be updated this time (the Error Log says why)."
    if out is None or not (out.rows or out.closed or out.failed):
        return ""
    text = (f"JD research table: {len(out.rows)} open problem(s), {out.new} new, "
            f"{out.closed} solved")
    return text + (f", {out.failed} not written (tried again next time)." if out.failed else ".")
