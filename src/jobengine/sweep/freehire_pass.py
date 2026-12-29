"""FETCH-30 part A (24 Dec, first live test): freehire.me is asked for every waiting job
first, before the slow company look-up.

The copy check of FETCH-27 was the last step of the look-up (job_links.copy_of), which
handles about 9 jobs in its 150 seconds, so 71 waiting jobs never reached it. Now, after the
new jobs are saved and before the look-up:

- every job of the last DAYS days that is still Unscreened and open, has a company, a role
  and one of your countries, and no full description yet, newest first;
- also the rows the look-up never takes or leaves early (Adzuna and NoFluffJobs rows, rows
  for which no browser page was left);
- one request each, at most MAX_REQUESTS a /fetch and MAX_SECONDS, with freehire.me's limits
  (below 50 a minute, stop on 429; sweep/freehire.py);
- a job asked without a result is not asked again for ASK_AGAIN_DAYS days, but once more
  when the matching rules changed (RULES);
- a row that holds the company's own job number ("ats:" in Posting IDs) is never filled from
  a copy (copy_boards.own_job_number): its job system is read by the look-up.

A hit counts only by the rules of copy_boards.freehire_fits (same company and title, the
row's country and city, open, a source that is not a blocked board). The row's URL is not
changed: the look-up still runs later and finds the company's link for applying.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from jobengine.notion_repo import select_filter

log = logging.getLogger("jobengine.sweep")

KEY = "freehire_pass"  # bot_state: {"asked": {"<page id>": "2026-12-24"}, "rules": 2}
# FETCH-36 D (28 Dec, EDSN): raise this when the rules of copy_boards.freehire_fits or the
# company names they compare change: every waiting job is then asked once more. The EDSN fix
# was live, but its job had been asked an hour before and would have waited 2 days.
# 3: FETCH-39, "... Warsaw" in Warszawa. 4: FETCH-41 A, a posting without a place (SoftwareOne).
RULES = 4
DAYS = 14
MAX_REQUESTS = 80
MAX_SECONDS = 120.0
ASK_AGAIN_DAYS = 2
MAX_BODY_READS = 200
OPEN_STATUSES = ("New", "Screened", "Approved")


@dataclass
class Result:
    asked: int = 0
    filled: list[str] = field(default_factory=list)  # "Company, Role (freehire.me (Workday))"
    page_ids: list[str] = field(default_factory=list)
    stopped: str = ""


def _day(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def candidates(rows: list[tuple[str, dict[str, Any]]], today: date,
               asked: dict[str, str]) -> list[tuple[str, dict[str, Any]]]:
    """The waiting rows to ask about, newest first."""
    from jobengine.sweep import copy_boards, freehire

    first = today - timedelta(days=DAYS - 1)
    again = (today - timedelta(days=ASK_AGAIN_DAYS - 1)).isoformat()
    out = []
    for page_id, values in rows:
        day = _day(values.get("First seen")) or _day(values.get("Swept date"))
        if day is None or day < first:
            continue
        if values.get("Status") not in OPEN_STATUSES:
            continue
        if not values.get("Company") or not values.get("Role"):
            continue
        if values.get("Country") not in freehire.COUNTRY_CODES:
            continue
        if copy_boards.own_job_number(values.get("Posting IDs")):
            continue
        if str(asked.get(page_id) or "") >= again:
            continue
        out.append((page_id, values, day))
    out.sort(key=lambda item: item[2], reverse=True)
    return [(page_id, values) for page_id, values, _day_ in out]


def run(s: Any, repo: Any, state: Any, today: date, full_min: int,
        blocked: tuple[str, ...], clock: Callable[[], float] = time.monotonic,
        progress: Callable[[str], None] | None = None) -> Result:
    """Ask freehire.me for the waiting jobs; write the copies found to their pages."""
    from jobengine.screen.runner import description, says_more
    from jobengine.sweep import copy_boards, freehire
    from jobengine.sweep.crossmatch import plain_title

    result = Result()
    if not freehire.enabled(s) or "freehire.me" not in copy_boards.allowed(s):
        return result
    saved = (state.get(KEY) if state is not None else None) or {}
    keep = (today - timedelta(days=DAYS)).isoformat()
    asked = {k: v for k, v in (saved.get("asked") or {}).items() if str(v) > keep}
    if asked and saved.get("rules") != RULES:
        log.info("freehire pass: new rules, %d jobs are asked once more", len(asked))
        asked = {}
    rows = repo.query_rows(select_filter("Screen verdict", "Unscreened"))
    todo = candidates(rows, today, asked)
    deadline = clock() + MAX_SECONDS
    reads = 0
    if todo and progress is not None:
        progress(f"Asking freehire.me for the jobs that wait for a description ({len(todo)})...")
    for page_id, values in todo:
        if result.asked >= MAX_REQUESTS or reads >= MAX_BODY_READS or clock() > deadline:
            break
        reads += 1
        try:
            body = repo.read_body(page_id)
            if description(body, full_min)[1] == "full":
                continue
        except Exception as exc:  # the page could not be read: the next /fetch tries again
            log.info("freehire pass: page %s not read: %s", page_id, exc)
            continue
        company, role = str(values["Company"]), plain_title(str(values["Role"]))
        result.asked += 1
        found = copy_boards.freehire_copy(s, company, role, values.get("City"),
                                          values.get("Country"), full_min, blocked,
                                          values.get("First seen"), today)
        if freehire.CLIENT.stopped:
            result.stopped = freehire.CLIENT.stopped
            break
        if found is None or not says_more(body, found.text):  # SCREEN-20: the same intro
            asked[page_id] = today.isoformat()
            continue
        try:
            repo.append_body(page_id, copy_boards.blocks(found))
        except Exception as exc:  # Notion did not take it: asked again next time
            log.warning("freehire pass: copy for %s not written: %s", page_id, exc)
            continue
        asked.pop(page_id, None)
        result.page_ids.append(page_id)
        result.filled.append(f"{company}, {role} ({found.board})")
        log.info("%s, %s: description from freehire.me before the look-up: %s", company, role,
                 found.url)
    if state is not None:
        state.set(KEY, {"asked": asked, "rules": RULES})
    return result
