"""freehire.me as a job source (FETCH-29, your approval of 24 Dec): new jobs arrive with their
whole description, so they never wait for /jd.

The API client and your limits are in sweep/freehire.py (shared with FETCH-27): only the
documented API, never its pages; no key, no account; a generic User-Agent; below
`per_minute` requests a minute; on HTTP 429 no more requests this /fetch; its own switch
`sweep.freehire.enabled`. Here:

- One request per search term (`sweep.freehire.search_terms`) for all your countries at
  once (countries=pl,nl,ie), the jobs posted in the last `posted_within_days`, newest first,
  100 a page, the next page only when the answer was full, before any job was left out
  (`max_pages`, 4; FETCH-31).
- Left out: a job from a blocked source (`skip_sources`: LinkedIn, JustJoin IT, pracuj.pl and
  the others) or with a link on a blocked host, a closed one, one without a company name.
  The usual /fetch rules then apply as for every source: titles, countries, no remote,
  language, doubles (a job already saved from a LinkedIn alert gets this description and no
  second row).
- The row's Board is "Other"; its page says "found on freehire.me (Lever)". Its URL is the
  freehire page of the job, which the bot never opens: the company's own page is looked up
  for applying as for every board, and nothing is ever applied through freehire.me.
- A failure never stops /fetch: the summary says what happened.
"""

from __future__ import annotations

import logging
from typing import Any

from jobengine import http
from jobengine.settings import Settings
from jobengine.sweep import freehire
from jobengine.sweep.fulltext import blocked_hosts
from jobengine.sweep.models import RawPosting, SourceResult

log = logging.getLogger("jobengine.sweep")

SOURCE = "freehire"
BOARD = "Other"
LABEL = "freehire.me"
SEARCH_TERMS = ("devops engineer", "site reliability engineer", "platform engineer",
                "cloud engineer", "kubernetes engineer", "infrastructure engineer",
                "devsecops engineer")
PAGE_SIZE = 100
MAX_PAGES = 4  # FETCH-31: pages 2 to 4 held 507 more postings on 24 Dec
POSTED_WITHIN_DAYS = 3
COUNTRY_NAMES = {code: name for name, code in freehire.COUNTRY_CODES.items()}


def to_posting(hit: freehire.Hit) -> RawPosting | None:
    """A posting as /fetch reads it, None without a title or a company name."""
    if not hit.title or not hit.company.strip():
        return None
    countries = [COUNTRY_NAMES[c] for c in hit.countries if c in COUNTRY_NAMES]
    place = hit.location.strip()
    if countries and not any(c.lower() in place.lower() for c in countries):
        place = ", ".join(p for p in (place, countries[0]) if p)
    return RawPosting(
        source=SOURCE,
        board=BOARD,
        title=hit.title,
        company=hit.company.strip(),
        location_text=place,
        url=hit.page,
        posting_id=hit.slug,
        posted_date=hit.posted,
        description=hit.text or None,
        description_origin=f"found on {LABEL} ({hit.source_name()})",
    )


def fetch(s: Settings, client: freehire.Client | None = None) -> SourceResult:
    """freehire.me's jobs for the search terms in your countries, full text."""
    result = SourceResult(name=SOURCE)
    if not freehire.enabled(s):
        result.skipped_reason = "freehire.me skipped: switched off (sweep.freehire.enabled)"
        return result
    client = client or freehire.CLIENT
    cfg = freehire.config(s)
    terms = [str(t) for t in cfg.get("search_terms") or SEARCH_TERMS]
    pages = max(1, int(cfg.get("max_pages") or MAX_PAGES))
    extra: dict[str, Any] = {
        "posted_within_days": int(cfg.get("posted_within_days") or POSTED_WITHIN_DAYS),
        "sort": "posted_at", "order": "desc"}
    skip, blocked = freehire.skip_sources(s), blocked_hosts(s)
    countries = list(freehire.COUNTRY_CODES)
    seen: set[str] = set()
    left_out = read = 0
    for term in terms:
        for page in range(pages):
            try:
                hits, count = client.search_page(s, term, countries, PAGE_SIZE,
                                                 {**extra, "offset": page * PAGE_SIZE})
            except freehire.Stopped as exc:
                result.notes.append(f"freehire.me: {exc}; the next /fetch asks again "
                                    f"({read} page(s) read before)")
                return result
            except http.HttpError as exc:
                result.notes.append(f"freehire.me: {term} not read (HTTP {exc.status or '?'})")
                break
            read += 1
            for hit in hits:
                if hit.slug in seen:
                    continue
                seen.add(hit.slug)
                if hit.closed or freehire.blocked_source(hit, skip, blocked):
                    left_out += 1
                    continue
                posting = to_posting(hit)
                if posting is None:
                    left_out += 1
                    continue
                result.postings.append(posting)
            if count < PAGE_SIZE:  # FETCH-31: the answer's own size, before any left out
                break
    log.info("freehire.me: %d postings, %d left out (blocked source, closed or no company)",
             len(result.postings), left_out)
    result.notes.append(f"freehire.me: {read} page(s) read for {len(terms)} search terms, "
                        f"{len(result.postings)} postings, {left_out} left out (blocked "
                        "source, closed or no company)")
    if not result.postings:
        result.notes.append("freehire.me: no new jobs for your search terms")
    return result
