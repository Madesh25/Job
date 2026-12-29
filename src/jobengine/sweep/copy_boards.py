"""FETCH-18 step 2 (your decision, 23 Dec): a copy of the job on another public job board, for
reading only.

The rule of 2 Nov ("only the company's own site counts") stays for applying and for ghost
jobs; for reading the description it now has one exception:

- When: only after the company's own site gave nothing for the job (job_links step 1).
- Where: only the boards on the allow list `sweep.job_links.copy_boards`, each with the date
  its terms and robots.txt were checked. It starts with NoFluffJobs, which /fetch reads
  already. A board is never added here without that check.
- Never: LinkedIn, JustJoin IT and every host in fulltext.blocked_hosts. No login, no captcha,
  no way around a block; the board's robots.txt is read and respected at each use.
- How: the board's own public search for the role, then the posting whose company, title
  and country are the row's (an exact title, as everywhere in job_links), an open posting
  with at least screening.full_min_chars characters.
- What is saved: the text, under "Description source: copy on <board>, for reading only".
  The row's URL is never replaced by the copy's link, so auto-apply never opens it: applying
  stays on the company's own site.

FETCH-27 (your approval, 24 Dec): freehire.me, through its documented API only
(sweep/freehire.py), with its own switch `sweep.freehire.enabled`. A hit counts only when
the company and the title are the job's, the country fits and the city does not contradict
it, it is open, posted at most `max_age_days` before the job was found, and its source is
not a blocked board (`sweep.freehire.skip_sources`). A hit from the company's own job system
(source_type ats) comes first. Two different jobs that fit: none is taken, the job waits for
/jd. A wrong description is worse than none.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from urllib.parse import quote_plus, urlsplit

from jobengine import http

log = logging.getLogger("jobengine.sweep")

NEVER_BOARDS = frozenset({"linkedin", "justjoin it", "justjoin.it"})
NEVER_HOSTS = ("linkedin.", "justjoin.it")
COPY_HEADER = "copy on {board}, for reading only"

PageGetter = Callable[[str], tuple[str, str]]


@dataclass(frozen=True)
class Copy:
    board: str
    url: str
    text: str


def allowed(s: Any) -> list[str]:
    """The boards on the allow list, in order; never LinkedIn or JustJoin IT, and
    freehire.me only while its own switch is on."""
    from jobengine.sweep import freehire

    cfg = (s.sweep.get("job_links") or {}).get("copy_boards") or []
    names = []
    for item in cfg:
        name = str(item.get("board") if isinstance(item, dict) else item or "").strip()
        if name and name.lower() not in NEVER_BOARDS and name in READERS:
            if name == FREEHIRE and not freehire.enabled(s):
                continue
            names.append(name)
    return names


def _blocked(url: str, blocked: tuple[str, ...]) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(h in host for h in NEVER_HOSTS) or bool(blocked) and http.host_in(host, blocked)


def _nofluffjobs(s: Any, page: PageGetter, company: str, role: str, city: str | None,
                 country: str | None, full_min: int, blocked: tuple[str, ...],
                 seen: date | None = None) -> Copy | None:
    """NoFluffJobs lists jobs in Poland only: its public search for the role."""
    from urllib.robotparser import RobotFileParser

    from jobengine.sweep import job_links
    from jobengine.sweep.normalize import canon_company
    from jobengine.sweep.sources import nofluffjobs as nfj

    if country != "Poland":
        return None
    url = nfj.SEARCH_URL.format(q=quote_plus(role), page=1)
    try:
        _, robots_text = page(nfj.SITE + "/robots.txt")
        robots = RobotFileParser()
        robots.parse(robots_text.splitlines())
        if not robots.can_fetch(http.PAGE_USER_AGENT, url):
            log.info("copy on NoFluffJobs: robots.txt disallows the search")
            return None
    except http.HttpError:
        pass  # no robots.txt: nothing is disallowed
    try:
        _, text = page(url)
    except http.HttpError as exc:
        log.info("copy on NoFluffJobs not searched for %s: %s", company, exc)
        return None
    want = canon_company(company)
    for job in nfj.postings_from_page(text):
        posting = nfj.to_posting(job)
        if posting is None or canon_company(posting.company) != want:
            continue
        if not job_links.same_title(posting.title, role, city, country):
            continue
        if not job_links.in_place(posting.location_text, city, country):
            continue
        if _blocked(posting.url, blocked):
            continue
        try:
            _, html = page(posting.url)
        except http.HttpError as exc:
            log.info("copy on NoFluffJobs not read %s: %s", posting.url, exc)
            continue
        body = nfj.posting_text(html) or ""
        if len(body) >= full_min:
            return Copy("NoFluffJobs", posting.url, body)
    return None


FREEHIRE = "freehire.me"
MAX_AGE_DAYS = 60
# FETCH-41 A: the country filter alone leaves out every posting without a place. Documented
# (Filtering jobs): `regions=none` matches those, and regions and countries are one "or". The
# answer then holds more postings that are not the job, so 40 are asked for, in one request.
WITHOUT_PLACE = {"regions": "none"}
SEARCH_LIMIT = 40
SAME_TEXT_CHARS = 200  # two hits whose texts start alike are copies of one job


def _in_city(hit: Any, city: str | None) -> bool:
    """The hit's city does not contradict the row's: no city on either side, or the same."""
    from jobengine.sweep.normalize import canon_city

    if not city or not hit.cities:
        return True
    home = canon_city(city)
    return any(canon_city(c) == home for c in hit.cities)


# FETCH-41 A (28 Dec, SoftwareOne): a posting without any place in freehire.me's fields may
# name it in its own text: "Location: *Netherlands, Amsterdam* | Work Arrangement: ...". Only
# the part right after such a label counts, never a country named for a visa, a language or
# another office. A location line decides before an office line, and the first one alone.
_LABEL_END = r"\s*[*_]*\s*[:\-\u2013]\s*"
PLACE_LABELS = (
    re.compile(r"(?:(?:job|work|primary|office)\s+)?locations?" + _LABEL_END
               + r"|(?:locatie|standplaats|werklocatie|lokalizacja|miejsce pracy)" + _LABEL_END,
               re.I),
    re.compile(r"offices?" + _LABEL_END + r"|based in\b[\s:*_]*", re.I))
_PLACE_END = re.compile(r"[;.](?:\s|$)")
MAX_PLACE_CHARS = 100


def place_line(text: str) -> str:
    """The place a posting's text names on its own location line, "" when it has none."""
    parts = [part.strip(" \t*_#>\u2022-") for line in text.splitlines()
             for part in line.split("|")]
    for label in PLACE_LABELS:
        for part in parts:
            if found := label.match(part):
                value = _PLACE_END.split(part[found.end():])[0].strip(" *_")
                if value:
                    return value[:MAX_PLACE_CHARS]
    return ""


def _text_names_place(hit: Any, city: str | None, country: str) -> bool:
    """That line names the row's city in any spelling, or its country when it has no city."""
    from jobengine.sweep import job_links
    from jobengine.sweep.crossmatch import city_spellings
    from jobengine.sweep.normalize import canon

    place = canon(place_line(hit.text))
    if not place:
        return False
    if city:
        return any(f" {' '.join(words)} " in f" {place} " for words in city_spellings(city))
    return job_links.in_place(place, None, country)


def _in_country(hit: Any, country: str) -> bool:
    from jobengine.sweep import freehire, job_links

    if hit.countries:
        return freehire.COUNTRY_CODES[country] in hit.countries
    return bool(hit.location.strip()) and job_links.in_place(hit.location, None, country)


OWN_SYSTEMS = ("ats", "company")  # a hit from the company's own job system or site
SEEN_DAYS = 14  # FETCH-30 B: such a hit seen open this recently still counts, whatever its age


def _squash(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _in_location(hit: Any, city: str | None) -> bool:
    """The row's city is named in the hit's own location ("PL - GDANSK ...")."""
    from jobengine.sweep.normalize import canon, canon_city

    if not city:
        return False
    words = set(canon(hit.location).split()) | {canon_city(c) for c in hit.cities}
    return canon_city(city) in {canon_city(w) for w in words} or canon(city) in words


def same_company(hit: Any, company: str, role: str, city: str | None,
                 country: str | None) -> bool:
    """The hit's company is the row's. FETCH-30 C (24 Dec), names as job systems write them,
    only for a hit from the company's own job system (source_type ats): "inetum2" is Inetum
    and "Soprasteria1" Sopra Steria (digits at the end and spaces left out); "mobility" is
    Mobility Global only with the exact title and the row's city in the hit's location."""
    from jobengine.sweep import job_links
    from jobengine.sweep.normalize import dedupe_company

    want = dedupe_company(company)
    if dedupe_company(hit.company) == want:
        return True
    if hit.source_type != "ats" or not want:
        return False
    plain = _squash(re.sub(r"\d+$", "", hit.company.strip()))
    if plain and plain == _squash(want):
        return True
    first = want.split()[0]
    return (len(want.split()) > 1 and _squash(hit.company) == _squash(first)
            and len(first) > 2 and job_links.same_title(hit.title, role, city, country)
            and _in_location(hit, city))


def freehire_fits(s: Any, hit: Any, company: str, role: str, city: str | None, country: str,
                  full_min: int, blocked: tuple[str, ...], seen: date | None,
                  today: date | None = None) -> str:
    """Why the hit is not the job ("" when it is)."""
    from jobengine.sweep import freehire, job_links

    max_age = int(freehire.config(s).get("max_age_days") or MAX_AGE_DAYS)
    if freehire.blocked_source(hit, freehire.skip_sources(s), blocked):
        return f"copy from {hit.source or 'a blocked board'}"
    if hit.closed:
        return "closed"
    if not same_company(hit, company, role, city, country):
        return "another company"
    if not job_links.same_title(hit.title, role, city, country):
        return "another title"
    if hit.no_place:
        if not _text_names_place(hit, city, country):
            return "no place given, and its text does not name this job's"
    elif not _in_country(hit, country):
        return "another country"
    if not _in_city(hit, city):
        return "another city"
    if hit.posted and (seen or date.today()).toordinal() - hit.posted.toordinal() > max_age:
        # FETCH-30 B: still open is what counts. A hit from the company's own job system or
        # site that freehire.me saw open in the last SEEN_DAYS days is taken whatever its
        # posting date; a copy from another board keeps the 60 days.
        recent = hit.last_seen is not None and (
            (today or date.today()).toordinal() - hit.last_seen.toordinal() <= SEEN_DAYS)
        if hit.source_type not in OWN_SYSTEMS or not recent:
            return "too old"
    if len(hit.text) < full_min:
        return "text too short"
    return ""


def freehire_copy(s: Any, company: str, role: str, city: str | None, country: str | None,
                  full_min: int, blocked: tuple[str, ...], seen: Any = None,
                  today: date | None = None) -> Copy | None:
    """The freehire.me copy of one job, or None (FETCH-30: the quick pass before the
    look-up). No page is ever read: the API only."""
    return _freehire(s, None, company, role, city, country, full_min, blocked, _day(seen),
                     today)


def _freehire(s: Any, page: PageGetter | None, company: str, role: str, city: str | None,
              country: str | None, full_min: int, blocked: tuple[str, ...],
              seen: date | None = None, today: date | None = None) -> Copy | None:
    """freehire.me's API for the company and role in the row's country (one request)."""
    from jobengine.sweep import freehire

    if country not in freehire.COUNTRY_CODES:  # not sure where the job is: never filled
        return None
    try:
        hits = freehire.CLIENT.search(s, f"{company} {role}", country, SEARCH_LIMIT,
                                      WITHOUT_PLACE)
    except freehire.Stopped as exc:
        log.info("copy on freehire.me not searched for %s: %s", company, exc)
        return None
    fits = []
    for hit in hits:
        why = freehire_fits(s, hit, company, role, city, country, full_min, blocked, seen,
                            today)
        if why:
            if hit.title and why not in ("another company", "another title"):
                log.info("freehire.me hit %s, %s left out: %s", hit.company, hit.title, why)
            continue
        fits.append(hit)
    ats = [h for h in fits if h.source_type == "ats"]
    best = ats or fits
    texts = {re.sub(r"\W+", "", h.text.lower())[:SAME_TEXT_CHARS] for h in best}
    if len(texts) > 1:
        log.info("freehire.me: %d different jobs fit %s, %s: none taken, it waits for /jd",
                 len(texts), company, role)
        return None
    if not best:
        return None
    hit = best[0]
    return Copy(f"{FREEHIRE} ({hit.source_name()})", hit.page, hit.text)


READERS: dict[str, Callable[..., Copy | None]] = {"NoFluffJobs": _nofluffjobs,
                                                  FREEHIRE: _freehire}


def _day(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def own_job_number(posting_ids: Any) -> bool:
    """FETCH-30 A.4: the row holds the company's own job number (an "ats:" posting id): it
    is read from that job system, never from a copy (Swisscom's "DevOps Fullstack Engineer"
    is a Trust and Identity job; freehire.me had an older Swisscom job with the same title
    from another team)."""
    return any(part.strip().startswith("ats:") for part in str(posting_ids or "").split(","))


def find(s: Any, page: PageGetter, company: str, role: str, city: str | None,
         country: str | None, full_min: int, blocked: tuple[str, ...] = (),
         seen: Any = None, posting_ids: Any = None) -> Copy | None:
    """The first copy of the job on an allowed board, or None. `seen`: the day the job was
    found (First seen), for the age check. A row with its own job number gets no copy."""
    if own_job_number(posting_ids):
        return None
    for board in allowed(s):
        try:
            found = READERS[board](s, page, company, role, city, country, full_min, blocked,
                                   _day(seen))
        except Exception as exc:  # a board never stops the lookup
            log.info("copy on %s not read for %s: %s", board, company, exc)
            continue
        if found is not None:
            return found
    return None


def blocks(copy: Copy) -> list[str]:
    """The description as screening reads it: the header, then the text."""
    from jobengine import textblocks
    from jobengine.sweep.crossmatch import DESCRIPTION_HEADER
    from jobengine.sweep.dedupe import DESCRIPTION_BLOCK_CHARS, DESCRIPTION_MAX_BLOCKS

    head = f"{DESCRIPTION_HEADER} {COPY_HEADER.format(board=copy.board)} ({copy.url})"
    return [head, *textblocks.chunks(textblocks.tidy(copy.text), DESCRIPTION_BLOCK_CHARS,
                                     DESCRIPTION_MAX_BLOCKS - 1)]
