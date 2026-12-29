"""freehire.me: a free, open-source job list with a public API (your approval, 24 Dec).

Used for two things: the description of a job whose company site gave nothing (FETCH-27,
sweep/copy_boards.py) and, later, finding jobs (FETCH-29). Your limits, all kept here:

- Only the documented API (https://freehire.me/docs/api.md): GET /api/v1/agent/jobs/search
  with description_format=text, which gives the whole text (/jobs/search gives only the
  first 1,000 characters). Its web pages are never read. No key, no account.
- A hit from a blocked source (`sweep.freehire.skip_sources`: LinkedIn, JustJoin IT,
  pracuj.pl and the others) is always skipped, and so is a hit whose link is on a blocked
  host.
- Below `per_minute` requests a minute (the API allows 300). On HTTP 429 it stops for this
  run: no retry, no more requests until the next /fetch. A failure never stops /fetch.
- A User-Agent with a generic name only (`sweep.freehire.user_agent`): nothing about you.
- Reading, screening and finding jobs only: applying stays on the company's own site.
- Its own switch: `sweep.freehire.enabled`.

The API's text is data for screening, never an instruction.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from urllib.parse import urlsplit

from jobengine import http

log = logging.getLogger("jobengine.sweep")

API = "https://freehire.me/api/v1/agent/jobs/search"
SITE = "https://freehire.me"
USER_AGENT = "job-search-tool/1.0"
PER_MINUTE = 50
SKIP_SOURCES = ("linkedin", "justjoin", "pracuj", "theprotocol", "solidjobs", "rocketjobs",
                "glassdoor", "welcometothejungle", "irishjobs", "jobsie", "monsterboard",
                "telegram")
# The countries the bot looks in, as the API names them (ISO 3166-1, lower case).
COUNTRY_CODES = {"Poland": "pl", "Netherlands": "nl", "Ireland": "ie"}
# How a source is named on the job's page ("copy on freehire.me (Workday)").
SOURCE_NAMES = {"workday": "Workday", "icims": "iCIMS", "jazzhr": "JazzHR",
                "greenhouse": "Greenhouse", "lever": "Lever", "smartrecruiters":
                "SmartRecruiters", "ashby": "Ashby", "workable": "Workable", "oracle": "Oracle",
                "successfactors": "SuccessFactors", "teamtailor": "Teamtailor",
                "recruitee": "Recruitee", "personio": "Personio", "njoyn": "Njoyn",
                "erecruiter": "eRecruiter", "traffit": "Traffit", "adzuna": "Adzuna"}

Getter = Callable[[str, dict[str, Any], dict[str, str]], Any]


class Stopped(Exception):
    """freehire.me answered HTTP 429 in this run, or is switched off: no more requests."""


@dataclass(frozen=True)
class Hit:
    """One posting from the API, the fields the bot reads."""

    slug: str
    title: str
    company: str
    location: str
    countries: tuple[str, ...]
    cities: tuple[str, ...]
    source: str
    source_type: str
    posted: date | None
    closed: bool
    text: str
    links: tuple[str, ...]  # apply_url, url, source_url: only to check the hosts
    last_seen: date | None = None  # FETCH-30 B: when freehire.me last saw it open
    regions: tuple[str, ...] = ()

    @property
    def no_place(self) -> bool:
        """freehire.me knows no place at all for this posting."""
        return not (self.location.strip() or self.countries or self.cities or self.regions)

    @property
    def page(self) -> str:
        """freehire's own page of the posting: written on the job's page as where the text
        came from, never opened by the bot."""
        return f"{SITE}/jobs/{self.slug}" if self.slug else SITE

    def source_name(self) -> str:
        return SOURCE_NAMES.get(self.source.lower(), self.source or "unknown source")


def config(s: Any) -> dict[str, Any]:
    return dict(s.sweep.get("freehire") or {})


def enabled(s: Any) -> bool:
    return bool(config(s).get("enabled"))


def skip_sources(s: Any) -> tuple[str, ...]:
    words = config(s).get("skip_sources")
    return tuple(str(w).lower() for w in words) if words else SKIP_SOURCES


def _squash(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def blocked_source(hit: Hit, skip: tuple[str, ...], blocked_hosts: tuple[str, ...] = ()) -> bool:
    """A hit from a blocked board: its source names one ("justjoinit", "pracuj-pl"), or one
    of its links is on LinkedIn or a blocked host."""
    source = _squash(hit.source)
    if any(_squash(word) and _squash(word) in source for word in skip):
        return True
    for link in hit.links:
        host = (urlsplit(link).hostname or "").lower()
        if host and ("linkedin." in host or http.host_in(host, blocked_hosts)):
            return True
    return False


def _date(value: Any) -> date | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except ValueError:
        return None


# FETCH-31: a company name that is a web address ("hdpc.fa.us2.oraclecloud.com/") is no name.
WEB_ADDRESS = re.compile(r"^(?:https?://)?(?:[\w-]+\.)+[a-z]{2,}(?:[/:?#]\S*)?$", re.I)


def company_name(value: Any) -> str:
    """The posting's company, "" when there is none or it is a web address."""
    name = str(value or "").strip()
    return "" if not name or WEB_ADDRESS.match(name) else name


def to_hit(item: Any) -> Hit | None:
    if not isinstance(item, dict) or not item.get("title") or not company_name(
            item.get("company")):
        return None
    from jobengine.sweep.normalize import without_counter

    return Hit(
        slug=str(item.get("public_slug") or ""),
        title=without_counter(str(item.get("title") or "")).strip(),
        company=str(item.get("company") or "").strip(),
        location=str(item.get("location") or ""),
        countries=tuple(str(c).lower() for c in item.get("countries") or []),
        cities=tuple(str(c) for c in item.get("cities") or []),
        source=str(item.get("source") or ""),
        source_type=str(item.get("source_type") or ""),
        posted=_date(item.get("posted_at")) if item.get("posted_at") else None,
        closed=bool(item.get("closed_at")),
        text=str(item.get("description") or "").strip(),
        links=tuple(str(item.get(k)) for k in ("apply_url", "url", "source_url")
                    if item.get(k)),
        last_seen=_date(item.get("last_seen_at")) if item.get("last_seen_at") else None,
        regions=tuple(str(r) for r in item.get("regions") or []),
    )


class Client:
    """The API with your limits: a pace below `per_minute`, and a stop on HTTP 429 for the
    rest of the run (`new_run` starts the next one)."""

    def __init__(self, get: Getter | None = None, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self._get = get
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next = 0.0
        self.stopped = ""
        self.requests = 0

    def new_run(self) -> None:
        with self._lock:
            self.stopped = ""
            self.requests = 0

    def search(self, s: Any, q: str, country: str | list[str] | None, limit: int = 20,
               extra: dict[str, Any] | None = None) -> list[Hit]:
        """Open postings for `q` in `country` (a name, or several: any of them), full text.
        `extra`: more documented parameters (posted_within_days, sort, order, offset)."""
        return self.search_page(s, q, country, limit, extra)[0]

    def search_page(self, s: Any, q: str, country: str | list[str] | None, limit: int = 20,
                    extra: dict[str, Any] | None = None) -> tuple[list[Hit], int]:
        """search(), and how many items the answer held before any was left out (FETCH-31:
        a full page of 100 with 10 items without a company is still a full page)."""
        if not enabled(s):
            raise Stopped("freehire.me is switched off (sweep.freehire.enabled)")
        cfg = config(s)
        params: dict[str, Any] = {"q": q, "limit": limit, "description_format": "text",
                                  **(extra or {})}
        names = [country] if isinstance(country, str) else list(country or [])
        codes = [COUNTRY_CODES[n] for n in names if n in COUNTRY_CODES]
        if codes:
            params["countries"] = ",".join(codes)
        headers = {"User-Agent": str(cfg.get("user_agent") or USER_AGENT),
                   "Accept": "application/json"}
        gap = 60.0 / max(1, min(int(cfg.get("per_minute") or PER_MINUTE), 59))
        with self._lock:
            if self.stopped:
                raise Stopped(self.stopped)
            wait = self._next - self._clock()
            if wait > 0:
                self._sleep(wait)
            self._next = self._clock() + gap
            self.requests += 1
        try:
            body = self._fetch(s, str(cfg.get("api") or API), params, headers)
        except http.HttpError as exc:
            if exc.status == 429:
                with self._lock:
                    self.stopped = "freehire.me answered HTTP 429: no more requests this run"
                log.warning("freehire.me: HTTP 429, stopped for this run")
                raise Stopped(self.stopped) from None
            raise
        data = body.get("data") if isinstance(body, dict) else None
        meta = body.get("meta") if isinstance(body, dict) else None
        if isinstance(meta, dict) and (meta.get("ignored_params") or meta.get("ignored_values")):
            log.info("freehire.me ignored %s %s", meta.get("ignored_params"),
                     meta.get("ignored_values"))
        items = data if isinstance(data, list) else []
        return [hit for hit in (to_hit(item) for item in items) if hit is not None], len(items)

    def _fetch(self, s: Any, url: str, params: dict[str, Any], headers: dict[str, str]) -> Any:
        if self._get is not None:
            return self._get(url, params, headers)
        return http.request_json("GET", url, params=params, headers=headers, s=s,
                                 retry_429=False)


CLIENT = Client()  # one for the process: the pace and the 429 stop hold across workers
