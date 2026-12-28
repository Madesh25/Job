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
- A short teaser is not a job (FETCH-33 B, 28 Dec): freehire.me also lists WhatJobs, which
  often shows one job twice, the full advert and a rewritten teaser of 400 to 500 characters
  with another title ("... | Flexible Hours"). A posting shorter than
  screening.full_min_chars is never saved. The full advert of the same company, country and
  job is looked for in what was read, else with one more request for that company
  (`max_teaser_requests` in all) and saved as it is, with its own title. Without one the
  teaser is left out and named in /fetchreport.
"""

from __future__ import annotations

import logging
from typing import Any

from jobengine import http
from jobengine.settings import Settings
from jobengine.sweep import freehire
from jobengine.sweep.fulltext import blocked_hosts
from jobengine.sweep.models import RawPosting, SourceResult, Teaser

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
MAX_TEASER_REQUESTS = 40  # one for each company, under a minute at 50 a minute
ANSWER_SIZE = 50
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


def _same_advert(teaser: freehire.Hit, hit: freehire.Hit) -> bool:
    """`hit` is the full advert of the teaser's job: the same company and country, the same
    level words and the same main title words (at most two more)."""
    from jobengine.sweep.job_links import loose_title, same_title
    from jobengine.sweep.normalize import dedupe_company

    company = dedupe_company(teaser.company)
    return (bool(company) and dedupe_company(hit.company) == company
            and bool(set(teaser.countries) & set(hit.countries))
            and (loose_title(hit.title, teaser.title) or same_title(hit.title, teaser.title)))


def _in_scope(posting: RawPosting, s: Settings) -> bool:
    """The usual title and place rules would keep it: only then it is worth a request."""
    from jobengine.sweep.normalize import Rules, Skipped, normalize

    return not isinstance(normalize(posting, Rules.from_config(s.sweep),
                                    tuple(freehire.COUNTRY_CODES)), Skipped)


def _full_adverts(s: Settings, client: freehire.Client, teasers: list[freehire.Hit],
                  full: list[freehire.Hit], usable: Any, result: SourceResult) -> None:
    """The teasers' full adverts: found among `full`, or with one request each, which are
    then added to the postings. Every teaser is named in the result."""
    full_min = int(s.screening.get("full_min_chars", 600))
    left = int(freehire.config(s).get("max_teaser_requests", MAX_TEASER_REQUESTS))
    known = {hit.slug for hit in full}
    more: list[freehire.Hit] = []  # full adverts of the companies asked for so far
    asked: set[str] = set()
    not_asked = 0
    for teaser in teasers:
        label = f"{teaser.title} | {teaser.company} | {teaser.location or '(no place)'}"
        found = any(_same_advert(teaser, hit) for hit in full)
        company = teaser.company.casefold()
        if not found and company not in asked:  # an answer holds the company's other jobs too
            if left > 0:
                asked.add(company)
                left -= 1
                try:
                    # "DevOps Engineer | Flexible Hours": the tail is the teaser's own
                    hits = client.search(
                        s, f"{teaser.company} {teaser.title.split(' | ')[0].strip()}",
                        [COUNTRY_NAMES[c] for c in teaser.countries if c in COUNTRY_NAMES],
                        ANSWER_SIZE)
                    more += [h for h in hits if usable(h) and len(h.text) >= full_min]
                except freehire.Stopped as exc:
                    log.info("full adverts not looked for: %s", exc)
                    left = 0
                except http.HttpError as exc:
                    log.info("full advert of %s not looked for: %s", label, exc)
            else:
                not_asked += 1
        if not found:
            fits = [h for h in more if _same_advert(teaser, h)]
            best = max(fits, key=lambda h: len(h.text)) if fits else None
            posting = to_posting(best) if best is not None else None
            if best is not None and posting is not None:
                if best.slug not in known:
                    known.add(best.slug)
                    result.postings.append(posting)
                full.append(best)
                found = True
        result.teasers.append(Teaser(label, found))
    if teasers:
        result.notes.append(
            f"freehire.me: {len(teasers)} short teasers not saved, the full advert found for "
            f"{sum(t.full_found for t in result.teasers)}"
            + (f", {not_asked} not looked for (max_teaser_requests)" if not_asked else ""))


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
    full_min = int(s.screening.get("full_min_chars", 600))
    full: list[freehire.Hit] = []
    teasers: list[freehire.Hit] = []

    def usable(hit: freehire.Hit) -> bool:
        return not hit.closed and not freehire.blocked_source(hit, skip, blocked)

    for term in terms:
        for page in range(pages):
            try:
                hits, count = client.search_page(s, term, countries, PAGE_SIZE,
                                                 {**extra, "offset": page * PAGE_SIZE})
            except freehire.Stopped as exc:
                result.notes.append(f"freehire.me: {exc}; the next /fetch asks again "
                                    f"({read} page(s) read before)")
                _full_adverts(s, client, teasers, full, usable, result)
                return result
            except http.HttpError as exc:
                result.notes.append(f"freehire.me: {term} not read (HTTP {exc.status or '?'})")
                break
            read += 1
            for hit in hits:
                if hit.slug in seen:
                    continue
                seen.add(hit.slug)
                posting = to_posting(hit) if usable(hit) else None
                if posting is None:
                    left_out += 1
                    continue
                if len(hit.text) < full_min and _in_scope(posting, s):
                    teasers.append(hit)  # FETCH-33 B: never a job by itself
                    continue
                full.append(hit)
                result.postings.append(posting)
            if count < PAGE_SIZE:  # FETCH-31: the answer's own size, before any left out
                break
    _full_adverts(s, client, teasers, full, usable, result)
    log.info("freehire.me: %d postings, %d left out (blocked source, closed or no company)",
             len(result.postings), left_out)
    result.notes.append(f"freehire.me: {read} page(s) read for {len(terms)} search terms, "
                        f"{len(result.postings)} postings, {left_out} left out (blocked "
                        "source, closed or no company)")
    if not result.postings:
        result.notes.append("freehire.me: no new jobs for your search terms")
    return result
