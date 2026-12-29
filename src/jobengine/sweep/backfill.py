"""Descriptions for saved jobs that still wait for one (8 Oct).

Until PR #97 a job below the sweep's reading rounds was saved without its page being read:
the Pracuj.pl alert jobs of 6 and 7 Oct have no description and /screen leaves them
"waiting for JD". After each sweep, up to sweep.fulltext.backfill_pages Unscreened rows with
an empty page body get their job page read (same rules as fulltext: public https only,
never LinkedIn) and the description written to the page, so the next /screen can screen
them. A page that gives nothing leaves the row as it was.

Phase 6 (8 Oct): Pracuj.pl answers HTTP 403 to the bot, and every /fetch opened the same
blocked pages again. Now a row whose page gave nothing is noted (screen/waiting.py): it is
listed in /jd and not read again for waiting.RETRY_DAYS days; a row on a blocked site
(sweep.fulltext.blocked_hosts) is noted without being opened and never retried.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date
from typing import Any
from urllib.parse import urlsplit

from jobengine import http
from jobengine.notion_repo import JobsRepo, select_filter
from jobengine.screen import waiting
from jobengine.sweep import fulltext
from jobengine.sweep.dedupe import description_blocks
from jobengine.sweep.models import Job

log = logging.getLogger("jobengine.sweep")

DEFAULT_PAGES = 20
# Rows looked at per sweep (each costs one Notion call to see whether it has a body).
CHECKS_PER_PAGE = 5


def _job(values: dict[str, Any]) -> Job:
    return Job(source="saved", board=values.get("Board") or "", company=values.get("Company")
               or "", role=values.get("Role") or "", city=values.get("City"),
               country=values.get("Country") or "", url=values.get("URL") or "",
               posted_date=None, salary=None, seniority="Unknown", years_required=None,
               dedupe_key="", posting_ref="", description=None, description_is_snippet=True)


def readable(values: dict[str, Any]) -> bool:
    url = (values.get("URL") or "").strip().lower()
    return url.startswith("https://") and "linkedin" not in url and \
        "linkedin" not in (values.get("Board") or "").lower()


def fill_waiting(
    repo: JobsRepo,
    page: fulltext.PageGetter,
    with_body: set[str],
    max_pages: int = DEFAULT_PAGES,
    progress: Callable[[str], None] | None = None,
    state: Any = None,
    today: date | None = None,
    blocked: tuple[str, ...] = (),
    full_min: int = 600,
) -> list[str]:
    """Write a description to saved Unscreened rows that have none. Returns the labels
    ("Company, Role") of the rows filled. With `state` and `today`, rows whose page gave
    nothing are noted for /jd and left alone for a while; a noted row stops waiting only
    when its page now holds a full description (`full_min` characters, not a snippet)."""
    from jobengine.screen.runner import says_more

    filled: list[str] = []
    if max_pages <= 0:
        return filled
    if today is not None:
        from jobengine.sweep.job_links import LOOKUP_VERSION

        again = waiting.due_after_new_lookup(state, today, LOOKUP_VERSION)
        if again:
            log.info("saved jobs: look-up version %s, %d waiting rows tried in the last %d "
                     "days are read again", LOOKUP_VERSION, again, waiting.RETRY_DAYS)
    known = waiting.noted(state)
    recent = waiting.recently_tried(state, today) if today is not None else set()
    failed: list[str] = []
    tried = checked = 0
    rows = repo.query_rows(select_filter("Screen verdict", "Unscreened"))
    # FETCH-22 A (24 Dec): the newest jobs first, so a saved link of this week is read before
    # the old pile uses up the checks of the pass.
    rows.sort(key=lambda r: str(r[1].get("First seen") or r[1].get("Swept date") or ""),
              reverse=True)
    for page_id, values in rows:
        if tried >= max_pages or checked >= max_pages * CHECKS_PER_PAGE:
            break
        if page_id in with_body or not readable(values) or page_id in recent:
            continue
        host = (urlsplit(values.get("URL") or "").hostname or "").lower()
        on_blocked = bool(blocked) and http.host_in(host, blocked)
        if on_blocked and page_id in known:
            continue  # waits for /jd; the site will not answer next time either
        checked += 1
        # FETCH-18 step 1.2 (23 Dec, T-Mobile's NoFluffJobs link, 3,299 characters on its
        # page): a row with only a snippet or a "Company site check" note has a body too, and
        # was never read. Only a full newest description (SCREEN-09's mark) is done.
        if _full_now(repo, page_id, full_min):
            continue
        label = f"{values.get('Company')}, {values.get('Role')}"
        if on_blocked:
            failed.append(page_id)
            continue
        tried += 1
        if progress is not None:
            progress(f"Descriptions for saved jobs: reading {values.get('Company')}")
        try:
            full = fulltext.read(_job(values), page)
        except Exception as exc:  # one page never stops the sweep
            log.info("saved job page not read for %s: %s", label, exc)
            full = None
        if full is None or not full.description or full.description_is_snippet \
                or not says_more(repo.read_body(page_id), full.description):
            failed.append(page_id)
            continue
        repo.append_body(page_id, description_blocks(full))
        with_body.add(page_id)
        filled.append(label)
        log.info("saved job %s: description added (%d characters)", label,
                 len(full.description))
    if today is not None and state is not None:
        if failed:
            # Only the pages read in this pass: /screen counts every job waiting for /jd.
            log.info("%d saved jobs read in this pass still have no description (all jobs "
                     "waiting: /jd)", len(failed))
            waiting.note(state, failed, today, tried=True)
        waiting.forget(state, [pid for pid in with_body
                               if pid in known and _full_now(repo, pid, full_min)])
    return filled


# SCREEN-09 (15 Dec, 05:03 IST, also 14 Dec): after each /fetch /status said "7 to screen";
# /screen screened 1 and the other 6 waited for /jd again. This /fetch had written a short
# piece of their advert (a snippet), and every row with any new text stopped waiting. A row
# now stops waiting only when the newest description on its page is a full one, as screening
# reads it (sweep/crossmatch._has_full).
def _full_now(repo: JobsRepo, page_id: str, full_min: int) -> bool:
    from jobengine.sweep.crossmatch import _has_full

    try:
        return _has_full(repo.read_body(page_id), full_min)
    except Exception:  # Notion did not answer: it keeps waiting, /screen sees it again
        log.info("page of %s not read: it keeps waiting for /jd", page_id)
        return False
