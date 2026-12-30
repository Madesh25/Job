"""ATS job feeds for Target Companies (spec section 3.3).

Supported: Greenhouse, Lever, SmartRecruiters, Workday, Ashby, Avature and Amazon
(amazon.jobs). The board
is found from the careers URL; when that is the company's own site, the careers page is read
once a week (http.get_page) and the ATS it links to is used (cached in bot_state
"ats.detected"). Companies whose board still cannot be found are only counted. Each feed is
filtered by title and location before any per-posting detail call.
"""

from __future__ import annotations

import html
import json
import logging
import re
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree

from bs4 import BeautifulSoup

from jobengine import http, textblocks
from jobengine.parallel import Budget, run_all
from jobengine.settings import Settings
from jobengine.sweep.models import RawPosting, SourceResult, TargetCompany
from jobengine.sweep.normalize import without_region

log = logging.getLogger("jobengine.sweep")

SOURCE = "ats"
BOARD = "Company site"
SR_PAGE_SIZE = 100
SR_MAX_PAGES = 10
WD_PAGE_SIZE = 20
# A SuccessFactors job feed gives its newest 20 jobs unless asked for more (`rows`); 20
# newest jobs worldwide held 1 or 2 in our countries (HCLTech, Wipro, Volvo on 10 Oct).
SF_ROWS = 200
# EY's feed with 200 jobs and their descriptions was larger than a page may be (11 Oct): it is
# asked again for fewer.
SF_ROWS_SMALL = 50
SUPPORTED = ("greenhouse", "lever", "smartrecruiters", "workday", "amazon", "avature", "ashby",
             "eightfold",
             "successfactors", "phenom", "oracle", "workable", "recruitee", "personio",
             "teamtailor", "traffit")
# Searches for boards that are too big to read whole (Workday, Amazon).
DEFAULT_SEARCH_TERMS = ("devops", "site reliability", "sre", "platform engineer",
                        "cloud engineer", "kubernetes", "infrastructure engineer", "devsecops")
# bot_state key: company name -> the board found on its careers page, and when.
DETECT_KEY = "ats.detected"
LATER = "later"  # LOG-08: a Workday site left for a later /fetch
DEFAULT_DETECT_EVERY_DAYS = 7
DEFAULT_MAX_DETECT_PER_RUN = 25

GREENHOUSE_URL = re.compile(r"(?:job-)?boards(\.eu)?\.greenhouse\.io/([\w-]+)", re.I)
# One API host for every board, EU-hosted ones (job-boards.eu.greenhouse.io) too: the host
# boards-api.eu.greenhouse.io tried on 10 Oct does not exist (no connection on 11 Oct).
GREENHOUSE_API = "https://boards-api.greenhouse.io/v1/boards/{token}/jobs"
LEVER_URL = re.compile(r"jobs(\.eu)?\.lever\.co/([\w-]+)", re.I)
SMARTRECRUITERS_URL = re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([\w-]+)", re.I)
WORKDAY_URL = re.compile(
    r"([\w-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[a-z]{2}/)?([\w-]+)", re.I
)
AMAZON_URL = re.compile(r"(?:www\.)?amazon\.jobs\b", re.I)
ASHBY_URL = re.compile(r"jobs\.ashbyhq\.com/([\w.-]+)", re.I)
# SAP SuccessFactors career sites publish a job feed, for example
# https://careers.capgemini.com/services/rss/job/?locale=en_US&keywords=(devops)
SUCCESSFACTORS_URL = re.compile(r"^(https://[^/\s]+)/services/rss/job/?(?:\?(.*))?$", re.I)
# Phenom career sites: https://careers.allianz.com/global/en/search-results?keywords=devops
PHENOM_URL = re.compile(r"^(https://[^/\s]+/(?:global|[a-z]{2})/[a-z]{2})/search-results\b", re.I)
# Oracle Cloud HCM: https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001,
# also on a company's own domain (Dell: enterpriseplatform.dell.com/.../sites/careers). The
# host must still be allowed (safety.allowed_hosts or allowed_host_suffixes) to be read.
ORACLE_URL = re.compile(
    r"^https://([\w.-]+)/hcmUI/CandidateExperience/[a-z]{2}(?:-[A-Z]{2})?/sites/([\w-]+)",
    re.I)
# Avature career sites list jobs on a server-rendered SearchJobs page, for example
# https://apply.deloittece.com/en_US/careers/SearchJobs/?523=[5515]
# 23 Oct: job systems of many Dutch and Polish mid-size companies.
WORKABLE_URL = re.compile(r"apply\.workable\.com/([\w-]+)", re.I)
WORKABLE_HOST = re.compile(r"//([\w-]+)\.workable\.com", re.I)  # older <account>.workable.com
RECRUITEE_URL = re.compile(r"//([\w-]+)\.recruitee\.com", re.I)
PERSONIO_URL = re.compile(r"//([\w-]+)\.jobs\.personio\.(de|com)", re.I)
TEAMTAILOR_URL = re.compile(r"//([\w-]+)\.teamtailor\.com", re.I)
# FETCH-25 (24 Dec): the same two systems on a company's own domain (Knauf IT:
# careerit.knauf.com, Swisscom Rotterdam: rotterdam.swisscom.com). Their address says nothing,
# so the page does: the site's own code from Teamtailor, or Recruitee's files together with
# its /o/<job> links. Then the same public feed is read on that domain.
TEAMTAILOR_SITE = re.compile(r"teamtailor-cdn\.com/assets/careersite", re.I)
RECRUITEE_SITE = re.compile(r"careers\.recruiteecdn\.com/|//careers-analytics\.recruitee\.com",
                            re.I)
RECRUITEE_JOB = re.compile(r"[\"'](?:https?://[^/\"']+)?/o/[\w-]+", re.I)
RECRUITEE_OFFERS = "/api/offers/"
# FETCH-25 (24 Dec: Nexio, Pekao CoNext, Square One): Traffit, a Polish job system. A careers
# page links to <company>.traffit.com/public/an/<id>; the public list is Traffit's documented
# API for career pages (no key; knowledge.traffit.com "Public & integration API in Traffit").
TRAFFIT_URL = re.compile(r"//(?!cdn\d*\.)([\w-]+)\.traffit\.com/(?:public/|career)", re.I)
TRAFFIT_API = "https://{token}.traffit.com/public/job_posts/published"
# Eightfold career sites (Microsoft, Ericsson): <host>/careers?domain=<company domain>, or a job
# at <host>/careers/job/<id>?domain=...; Microsoft's own host needs no domain in the link.
EIGHTFOLD_URL = re.compile(
    r"^https://([^/\s?#]+)/careers(?:/job/\d+)?/?\?(?:[^#\s]*&)?domain=([\w.-]+)", re.I)
MICROSOFT_EIGHTFOLD = re.compile(r"^https://apply\.careers\.microsoft\.com\b", re.I)
AVATURE_URL = re.compile(r"^https://[^/\s]+/[a-z]{2}_[A-Z]{2}/[\w-]+/SearchJobs\b", re.I)
PAGE_URL = re.compile(r"(?:https?:)?//[^\s\"'<>\\]+", re.I)
# Path parts that are never a board token.
NOT_TOKENS = {"static", "js", "css", "assets", "embed", "wday", "api", "v1", "images"}
# Subdomains that are no company (www.workable.com, app.recruitee.com, 23 Oct).
# careers-analytics.recruitee.com is Recruitee's own statistics server, named in the page code of
# every Recruitee site (FETCH-46 B, 30 Dec: it was read as the job board of Isispace).
NOT_ACCOUNTS = NOT_TOKENS | {"j", "www", "app", "apply", "help", "support", "career", "careers",
                             "careers-analytics"}

# SmartRecruiters reports ISO country codes; the feed states the country explicitly.
SR_COUNTRIES = {"pl": "Poland", "nl": "Netherlands", "ie": "Ireland"}

Getter = Callable[[str, Mapping[str, Any]], Any]
Poster = Callable[[str, Any], Any]  # url, JSON body -> JSON answer
PageGetter = Callable[[str], tuple[str, str]]  # url -> (final url, html)
Prefilter = Callable[[str, str], bool]


@dataclass(frozen=True)
class Board:
    ats: str  # greenhouse, lever, smartrecruiters, workday, ashby, avature, successfactors,
    # phenom, oracle, amazon, workable, recruitee, personio, teamtailor or traffit
    token: str  # Workday: the tenant
    eu: bool = False
    host: str = ""  # Workday: <tenant>.wd3.myworkdayjobs.com; Oracle and Eightfold: the
    # site; Teamtailor and Recruitee: the company's own domain, when it uses one
    site: str = ""  # Workday only: the career site name in the URL

    def as_dict(self) -> dict[str, Any]:
        return {"ats": self.ats, "token": self.token, "eu": self.eu, "host": self.host,
                "site": self.site}

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> Board:
        return cls(ats=str(value["ats"]).lower(), token=str(value.get("token") or ""),
                   eu=bool(value.get("eu", False)), host=str(value.get("host") or ""),
                   site=str(value.get("site") or ""))


def board_from_url(url: str) -> Board | None:
    """The ATS board a URL points to, or None."""
    if match := GREENHOUSE_URL.search(url):
        token = match.group(2)
        if token.lower() == "embed":  # boards.greenhouse.io/embed/job_board?for=<token>
            token = (parse_qs(urlsplit(url).query).get("for") or [""])[0]
        if not token or token in NOT_TOKENS:
            return None
        return Board("greenhouse", token, eu=bool(match.group(1)))
    if match := LEVER_URL.search(url):
        if match.group(2).lower() in NOT_TOKENS:
            return None
        return Board("lever", match.group(2), eu=bool(match.group(1)))
    if match := SMARTRECRUITERS_URL.search(url):
        token = match.group(1)
        return None if token.lower() in NOT_TOKENS else Board("smartrecruiters", token)
    if match := WORKDAY_URL.search(url):
        tenant, shard, site = match.groups()
        if site.lower() in NOT_TOKENS:
            return None
        return Board("workday", tenant.lower(), host=f"{tenant}.{shard}.myworkdayjobs.com".lower(),
                     site=site)
    if match := ASHBY_URL.search(url):
        token = match.group(1)
        return None if token.lower() in NOT_TOKENS else Board("ashby", token)
    if match := SUCCESSFACTORS_URL.search(url):
        locale = (parse_qs(match.group(2) or "").get("locale") or ["en_US"])[0]
        return Board("successfactors", match.group(1), site=locale)
    if match := PHENOM_URL.search(url):
        return Board("phenom", match.group(1))
    if match := ORACLE_URL.search(url):
        return Board("oracle", match.group(2), host=match.group(1).lower())
    if match := WORKABLE_URL.search(url) or WORKABLE_HOST.search(url):
        token = match.group(1)
        return None if token.lower() in NOT_ACCOUNTS else Board("workable", token)
    if match := RECRUITEE_URL.search(url):
        token = match.group(1)
        return None if token.lower() in NOT_ACCOUNTS else Board("recruitee", token)
    if match := PERSONIO_URL.search(url):
        token = match.group(1)
        return None if token.lower() in NOT_ACCOUNTS else Board("personio", token,
                                                              site=match.group(2).lower())
    if match := TEAMTAILOR_URL.search(url):
        token = match.group(1)
        return None if token.lower() in NOT_ACCOUNTS else Board("teamtailor", token)
    if match := TRAFFIT_URL.search(url):
        token = match.group(1).lower()
        return None if token in NOT_ACCOUNTS else Board("traffit", token)
    if match := EIGHTFOLD_URL.search(url):
        return Board("eightfold", match.group(2).lower(), host=match.group(1).lower())
    if MICROSOFT_EIGHTFOLD.search(url):
        return Board("eightfold", "microsoft.com", host="apply.careers.microsoft.com")
    if AMAZON_URL.search(url):
        return Board("amazon", "amazon")
    if AVATURE_URL.search(url):
        return Board("avature", url)  # the search page itself, with its filters
    return None


def detect_board(company: TargetCompany, overrides: Mapping[str, Any]) -> Board | None:
    override = overrides.get(company.name) or overrides.get(without_region(company.name).strip())
    if override:
        return Board.from_dict(override)
    return board_from_url(company.careers_url or "")


def own_domain_board(final_url: str, page: str) -> Board | None:
    """A Teamtailor or Recruitee career site on the company's own domain, or None."""
    parts = urlsplit(final_url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host:
        return None
    if TEAMTAILOR_SITE.search(page or ""):
        return Board("teamtailor", host, host=host)
    if RECRUITEE_SITE.search(page or "") and RECRUITEE_JOB.search(page):
        return Board("recruitee", host, host=host)
    return None


def board_in_page(final_url: str, page: str) -> Board | None:
    """The ATS a careers page redirects to or links to most often, or None."""
    board = board_from_url(final_url) or own_domain_board(final_url, page)
    if board is not None:
        return board
    found = Counter(
        board for url in PAGE_URL.findall(html.unescape(page))
        if (board := board_from_url(url)) is not None
    )
    return found.most_common(1)[0][0] if found else None


def html_to_text(value: str | None, escaped: bool = False) -> str | None:
    if not value:
        return None
    if escaped:
        value = html.unescape(value)
    # Lines as the page shows them: no break inside a sentence at <span> or <b> (2 Nov).
    return textblocks.text_of(value) or None


def _iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


# ---------------------------------------------------------------- Greenhouse


def greenhouse(company: TargetCompany, board: Board, get: Getter, keep: Prefilter):
    data = get(GREENHOUSE_API.format(token=board.token), {"content": "true"})
    postings, dropped = [], 0
    for job in data.get("jobs") or []:
        title = job.get("title") or ""
        location = (job.get("location") or {}).get("name") or ""
        if not keep(title, location):
            dropped += 1
            continue
        postings.append(
            RawPosting(
                source=SOURCE,
                board=BOARD,
                title=title,
                company=company.name,
                location_text=location,
                url=job.get("absolute_url") or "",
                posting_id=str(job.get("id")),
                # first_published only. updated_at changes on every edit and is never used.
                posted_date=_iso_date(job.get("first_published")),
                description=html_to_text(job.get("content"), escaped=True),
            )
        )
    return postings, dropped, 0


# ---------------------------------------------------------------- Lever


def _lever_salary(salary: Mapping[str, Any] | None) -> str | None:
    if not salary or salary.get("min") is None:
        return None
    low, high = salary.get("min"), salary.get("max")
    amount = f"{low} - {high}" if high is not None and high != low else f"{low}"
    interval = str(salary.get("interval") or "").replace("-", " ").strip()
    currency = salary.get("currency") or ""
    parts = " ".join(p for p in (amount, currency, interval) if p)
    return f"{parts} (Lever)"


def _lever_description(job: Mapping[str, Any]) -> str | None:
    parts = [job.get("descriptionPlain") or ""]
    for item in job.get("lists") or []:
        parts.append(item.get("text") or "")
        parts.append(html_to_text(item.get("content")) or "")
    parts.append(job.get("additionalPlain") or "")
    text = "\n".join(p.strip() for p in parts if p and p.strip())
    return text or None


def lever(company: TargetCompany, board: Board, get: Getter, keep: Prefilter):
    host = "api.eu.lever.co" if board.eu else "api.lever.co"
    data = get(f"https://{host}/v0/postings/{board.token}", {"mode": "json"})
    postings, dropped = [], 0
    for job in data or []:
        title = job.get("text") or ""
        categories = job.get("categories") or {}
        location = categories.get("location") or ", ".join(categories.get("allLocations") or [])
        if job.get("workplaceType") == "remote":
            location = f"{location} (Remote)".strip()
        if not keep(title, location):
            dropped += 1
            continue
        created = job.get("createdAt")
        posted = (
            datetime.fromtimestamp(created / 1000, tz=UTC).date()
            if isinstance(created, int | float) else None
        )
        postings.append(
            RawPosting(
                source=SOURCE,
                board=BOARD,
                title=title,
                company=company.name,
                location_text=location,
                url=job.get("hostedUrl") or job.get("applyUrl") or "",
                posting_id=str(job.get("id")),
                posted_date=posted,
                salary_text=_lever_salary(job.get("salaryRange")),
                description=_lever_description(job),
            )
        )
    return postings, dropped, 0


# ---------------------------------------------------------------- SmartRecruiters


def _sr_location(location: Mapping[str, Any]) -> str:
    parts = [location.get("city"), location.get("region")]
    code = str(location.get("country") or "").lower()
    parts.append(SR_COUNTRIES.get(code, code.upper() or None))
    text = ", ".join(p for p in parts if p)
    if location.get("remote"):
        text = f"{text} (Remote)".strip()
    return text


def _sr_description(detail: Mapping[str, Any]) -> str | None:
    sections = ((detail.get("jobAd") or {}).get("sections")) or {}
    parts = []
    for name in ("companyDescription", "jobDescription", "qualifications",
                 "additionalInformation"):
        section = sections.get(name) or {}
        text = html_to_text(section.get("text"))
        if text:
            parts.append(f"{section.get('title') or name}\n{text}")
    return "\n\n".join(parts) or None


def smartrecruiters(
    company: TargetCompany, board: Board, get: Getter, keep: Prefilter,
    detail_budget: int | Budget,
):
    budget = detail_budget if isinstance(detail_budget, Budget) else Budget(detail_budget)
    base = f"https://api.smartrecruiters.com/v1/companies/{board.token}/postings"
    kept, dropped = [], 0
    offset = 0
    for _ in range(SR_MAX_PAGES):
        data = get(base, {"limit": SR_PAGE_SIZE, "offset": offset})
        content = data.get("content") or []
        for job in content:
            title = job.get("name") or ""
            location = _sr_location(job.get("location") or {})
            if keep(title, location):
                kept.append((job, location))
            else:
                dropped += 1
        offset += len(content)
        if not content or offset >= int(data.get("totalFound") or 0):
            break

    postings, detail_calls = [], 0
    for job, location in kept:
        detail: Mapping[str, Any] = {}
        if budget.take():
            detail_calls += 1
            detail = get(f"{base}/{job['id']}", {}) or {}
        url = detail.get("postingUrl") or f"https://jobs.smartrecruiters.com/{board.token}/{job['id']}"
        postings.append(
            RawPosting(
                source=SOURCE,
                board=BOARD,
                title=job.get("name") or "",
                company=company.name,
                location_text=location,
                url=url,
                posting_id=str(job.get("id")),
                posted_date=_iso_date(job.get("releasedDate")),
                description=_sr_description(detail) if detail else None,
            )
        )
    return postings, dropped, detail_calls


# ---------------------------------------------------------------- Workday

MANY_LOCATIONS = re.compile(r"^\s*\d+\s+locations?\s*$", re.I)
WD_POSTED = re.compile(r"posted\s+(today|yesterday|(\d+)\s+days?\s+ago)", re.I)
# Titles are checked alone (for "3 Locations") against every country the sweep knows.
ANY_COUNTRY = ("Poland", "Netherlands", "Ireland")


def workday_posted(text: str | None, today: date) -> date | None:
    """"Posted Today" / "Posted Yesterday" / "Posted 3 Days Ago"; "30+ Days Ago" is None."""
    match = WD_POSTED.search(text or "")
    if not match or "+" in (text or ""):
        return None
    word = match.group(1).lower()
    days = 0 if word == "today" else 1 if word == "yesterday" else int(match.group(2))
    return today - timedelta(days=days)


def _title_ok(keep: Prefilter, title: str) -> bool:
    return any(keep(title, country) for country in ANY_COUNTRY)


def _wd_location(info: Mapping[str, Any]) -> str:
    """The primary location and its country (other locations would confuse the country)."""
    text = info.get("location") or ""
    country = (info.get("country") or {}).get("descriptor")
    if country and country.lower() not in text.lower():
        text = f"{text}, {country}" if text else country
    return text


# Hub cities named in Workday location filters when a site has no country filter.
HUB_CITIES = ("warsaw", "warszawa", "krakow", "kraków", "wroclaw", "wrocław", "gdansk",
              "gdańsk", "poznan", "poznań", "lodz", "łódź", "katowice", "amsterdam",
              "rotterdam", "utrecht", "eindhoven", "the hague", "den haag", "dublin", "cork",
              "galway", "limerick")


def _facet_values(facets: Any, wanted: Callable[[str, str], bool]) -> dict[str, list[str]]:
    """{facet parameter: [value ids]} of the facet values `wanted(parameter, name)` keeps
    (a facet may sit inside a group)."""
    found: dict[str, list[str]] = {}
    for facet in facets or []:
        if not isinstance(facet, Mapping):
            continue
        param = str(facet.get("facetParameter") or "")
        values = facet.get("values") or []
        ids = [str(v.get("id")) for v in values if isinstance(v, Mapping) and v.get("id")
               and not v.get("facetParameter")
               and wanted(param, str(v.get("descriptor") or "").strip())]
        if ids:
            found.setdefault(param, []).extend(ids)
        for param_inner, inner in _facet_values(
                [v for v in values if isinstance(v, Mapping) and v.get("facetParameter")],
                wanted).items():
            found.setdefault(param_inner, []).extend(inner)
    return found


def _is_our_country(name: str) -> bool:
    """"Poland", "The Netherlands", "Netherlands (the)", "IRELAND"."""
    low = re.sub(r"\(the\)|^the\s+", "", name.casefold()).strip()
    return low in {c.casefold() for c in ANY_COUNTRY}


def _country_facets(facets: Any) -> dict[str, list[str]]:
    """The Workday filter for Poland, the Netherlands and Ireland: the country facet when
    the site has one (by its name, or by its values: Red Hat names its filters a, b, c), else
    the location facet values in those countries' hub cities (Accenture, HPE and Shell had no
    country facet on 5 Oct)."""
    countries = _facet_values(
        facets, lambda p, name: "country" in p.lower() and _is_our_country(name))
    if countries:
        return countries
    named = _facet_values(facets, lambda p, name: _is_our_country(name))
    if named:  # one filter only: two would both have to match (Workday ANDs them)
        best = max(named, key=lambda param: len(named[param]))
        return {best: named[best]}

    def in_hub(param: str, name: str) -> bool:
        low = name.lower()
        return "location" in param.lower() and (
            any(c.lower() in low for c in ANY_COUNTRY) or any(c in low for c in HUB_CITIES))

    return _facet_values(facets, in_hub)


WORKDAY_KEY = "workday.turns"
WORKDAY_FORGET_DAYS = 30


def workday_key(board: Board) -> str:
    return f"{board.token}|{board.host}|{board.site}".lower()


class WorkdayTurns:
    """LOG-08 (24 Nov): Workday refused this PC (HTTP 429) on every /fetch, 27 to 32 sites a
    day: about 35 sites, 9 searches each, 2 requests a second, and Workday counts all its
    sites as one visitor. Now each /fetch reads only `workday_sites_per_run` sites, the ones
    read longest ago, each at most once in `workday_read_every_hours` (their jobs are saved
    for 20 days, so a site read every day or two loses none); and a refusal is kept in
    bot_state, so the next /fetch, even after a restart, leaves Workday alone until the
    rest time (http.SLOW_CLOSE) is over instead of being refused again."""

    def __init__(self, cfg: Mapping[str, Any], state: Any, now: datetime,
                 where: str = "this PC", off: bool = False) -> None:
        self.state = state
        self.now = now
        self.where = where  # P15 / F25-15 (4 Dec): "Cloud Run" when the bot runs there
        self.off = off  # P23 (Y-10): Workday is not asked from here at all
        self.per_run = max(1, int(cfg.get("workday_sites_per_run", 10)))
        self.every = timedelta(hours=float(cfg.get("workday_read_every_hours", 20)))
        saved: Mapping[str, Any] = {}
        if state is not None:
            try:
                saved = state.get(WORKDAY_KEY) or {}
            except Exception:  # never fail a sweep over this
                log.exception("could not read %s", WORKDAY_KEY)
        self.read: dict[str, str] = dict(saved.get("read") or {})
        self.refused_until = _stamp(saved.get("refused_until"))
        self.total = self.now_read = self.recent = self.waiting = 0

    def last(self, key: str) -> datetime | None:
        return _stamp(self.read.get(key))

    def resting(self) -> datetime | None:
        """Until when an earlier refusal leaves Workday alone, or None."""
        if self.refused_until is not None and self.refused_until > self.now:
            return self.refused_until
        return None

    def pick(self, keys: list[str]) -> set[str]:
        """The sites this /fetch reads: none while resting, else the ones read longest ago
        (never read first) and not read in the last `every` hours, up to `per_run`."""
        self.total = len(keys)
        if self.off:
            return set()
        until = self.resting()
        if until is not None:
            http.pause_workday((until - self.now).total_seconds())
            self.waiting = len(keys)
            return set()
        due = []
        for key in keys:
            last = self.last(key)
            if last is not None and self.now - last < self.every:
                self.recent += 1
            else:
                due.append(key)
        oldest = datetime.min.replace(tzinfo=UTC)
        due.sort(key=lambda key: self.last(key) or oldest)  # stable: Target Companies order
        return set(due[:self.per_run])

    def done(self, key: str) -> None:
        self.now_read += 1
        self.read[key] = self.now.isoformat()

    def line(self) -> str:
        """The one /fetch line about Workday (empty when no company uses it)."""
        if not self.total:
            return ""
        if self.off:
            return (f"Workday: not read from {self.where} (Workday refuses its addresses); the "
                    f"jobs of its {self.total} sites come from your Gmail alerts and /jd")
        left = http.workday_pause_left()
        until = self.resting()
        if until is not None and not self.now_read:
            hours = max(1, round((until - self.now).total_seconds() / 3600))
            return (f"Workday: not asked (it refused {self.where} earlier; asked again in about "
                    f"{hours} h); its {self.total} sites wait")
        text = f"Workday: {self.now_read} of {self.total} sites read"
        if self.recent:
            text += f" ({self.recent} read earlier today)"
        if self.waiting:
            text += f"; {self.waiting} in the next runs"
        if left > 0:
            text += (f"; Workday refused {self.where}, asked again in about "
                     f"{max(1, round(left / 3600))} h")
        return text

    def save(self) -> None:
        left = http.workday_pause_left()
        if left > 0:
            self.refused_until = max(self.refused_until or self.now,
                                     self.now + timedelta(seconds=left))
            # One Error Log row a day (Site problem, rate limited) instead of one per site.
            log.info("Workday refused %s (HTTP 429): no Workday site is asked until %s",
                     self.where, self.refused_until.strftime("%d %b %H:%M UTC"))
        if self.state is None:
            return
        cutoff = self.now - timedelta(days=WORKDAY_FORGET_DAYS)
        read = {key: when for key, when in self.read.items()
                if (stamp := _stamp(when)) is not None and stamp > cutoff}
        value: dict[str, Any] = {"read": read}
        if self.refused_until is not None and self.refused_until > self.now:
            value["refused_until"] = self.refused_until.isoformat()
        try:
            self.state.set(WORKDAY_KEY, value)
        except Exception:  # never fail a sweep over this
            log.exception("could not store %s", WORKDAY_KEY)


def workday_here(s: Settings) -> bool:
    """P23 (F25-11, your choice Y-10 on 5 Dec): Workday answered HTTP 429 to the very first
    call of every site from Cloud Run (LSEG, Motorola, Accenture NL on 5 Dec): it refuses
    Cloud Run's addresses, so asking slower does not help. Off the PC, /fetch does not ask
    Workday at all (no 30-site wait, no 429 rows); those jobs come from Gmail alerts and /jd.
    sweep.ats.workday_on_cloud_run: true in the YAML tries it again."""
    if s.app_env == "local":
        return True
    return bool((s.sweep.get("ats") or {}).get("workday_on_cloud_run", False))


def _stamp(text: Any) -> datetime | None:
    if not text:
        return None
    try:
        when = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def workday(
    company: TargetCompany, board: Board, get: Getter, post: Poster, keep: Prefilter,
    detail_budget: int | Budget, today: date, terms: tuple[str, ...], max_pages: int,
):
    """Workday career site search (the JSON the site's own page uses). Detail calls give
    the full description, the start date and every location.

    Big sites list hundreds of matches from all over the world, so the first page of a
    search held no job in Poland, the Netherlands or Ireland (Accenture, HPE, Shell on
    5 Oct). The site's own country filter is therefore read from the first answer and every
    search is limited to those three countries when the site offers that filter."""
    budget = detail_budget if isinstance(detail_budget, Budget) else Budget(detail_budget)
    base = f"https://{board.host}/wday/cxs/{board.token}/{board.site}"
    listed: dict[str, Mapping[str, Any]] = {}
    failed: list[http.HttpError] = []
    countries: dict[str, list[str]] | None = None
    first: Mapping[str, Any] | None = None  # the unfiltered first answer, reused when no filter
    # The filters an answer offers list only the values of the jobs it found: Shell's devops
    # search named no Poland, so its other words were searched worldwide too (11 Oct). The
    # whole job list (no search word) names every country the site has jobs in.
    try:
        everything = post(f"{base}/jobs", {"appliedFacets": {}, "limit": WD_PAGE_SIZE,
                                           "offset": 0, "searchText": ""}) or {}
        countries = _country_facets(everything.get("facets")) or None
    except http.HttpError as exc:
        countries = None  # read from the first search word's answer below
        limited = exc.status == 429  # the site said "too many requests"
        if limited:
            log.info("workday site of %s is busy (HTTP 429): left for this /fetch",
                     company.name)
            failed.append(exc)
    else:
        limited = False
    for term in terms:
        if limited:
            break
        if countries is None:
            try:
                first = post(f"{base}/jobs", {"appliedFacets": {}, "limit": WD_PAGE_SIZE,
                                              "offset": 0, "searchText": term}) or {}
                countries = _country_facets(first.get("facets"))
            except http.HttpError:
                countries = {}  # the term's own search below reports the failure
        offset = 0
        for _ in range(max_pages):
            body = {"appliedFacets": countries or {}, "limit": WD_PAGE_SIZE, "offset": offset,
                    "searchText": term}
            try:
                if first is not None and not countries and offset == 0:
                    data, first = first, None  # the same search was just made
                else:
                    first = None
                    data = post(f"{base}/jobs", body) or {}
            except http.HttpError as exc:
                data = None
                if exc.status == 422 and countries:
                    # 16 Nov: NXP answered HTTP 422 to every word with its own country
                    # filter: once more without it, then every word searches without it.
                    try:
                        data = post(f"{base}/jobs", {**body, "appliedFacets": {}}) or {}
                    except http.HttpError:
                        data = None
                    if data is not None:
                        log.info("workday search for %s works without its country filter",
                                 company.name)
                        countries = {}
                if data is None:
                    # One search word the site refuses (Dell answered HTTP 422 on 1 Oct) must
                    # not lose the other words' jobs; only all words failing is an error.
                    log.info("workday search %r failed for %s: %s", term, company.name, exc)
                    failed.append(exc)
                    if exc.status == 429:
                        # 16 Nov: Accenture and Salesforce answered "too many requests" to
                        # every word, 22 seconds of retries each: the site is left alone
                        # for the rest of this /fetch.
                        limited = True
                    break
            items = data.get("jobPostings") or []
            for item in items:
                if item.get("externalPath"):
                    listed.setdefault(item["externalPath"], item)
            offset += len(items)
            if not items or offset >= int(data.get("total") or 0):
                break
    if failed and (len(failed) == len(terms) or (limited and not listed)):
        raise failed[-1]

    postings, dropped, calls = [], 0, 0
    for path, item in listed.items():
        title = item.get("title") or ""
        location = item.get("locationsText") or ""
        # "3 Locations", or no place at all (Accenture lists none): only the detail says where.
        many = not location.strip() or bool(MANY_LOCATIONS.match(location))
        if not (_title_ok(keep, title) if many else keep(title, location)):
            dropped += 1
            continue
        info: Mapping[str, Any] = {}
        if budget.take():
            calls += 1
            try:
                info = (get(f"{base}{path}", {}) or {}).get("jobPostingInfo") or {}
            except http.HttpError as exc:
                log.info("workday detail failed for %s: %s", company.name, exc)
        if info:
            location = _wd_location(info) or location
        if many and not (info and keep(title, location)):
            dropped += 1  # where it is stays unknown without the detail
            continue
        postings.append(
            RawPosting(
                source=SOURCE,
                board=BOARD,
                title=info.get("title") or title,
                company=company.name,
                location_text=location,
                url=info.get("externalUrl") or f"https://{board.host}/{board.site}{path}",
                posting_id=f"workday-{board.token}-{path.rsplit('/', 1)[-1]}",
                posted_date=_iso_date(info.get("startDate"))
                or workday_posted(item.get("postedOn"), today),
                description=html_to_text(info.get("jobDescription")),
            )
        )
    return postings, dropped, calls


# ---------------------------------------------------------------- Ashby

ASHBY_API = "https://api.ashbyhq.com/posting-api/job-board/{token}"


def _ashby_location(job: Mapping[str, Any]) -> str:
    places = [job.get("location") or ""]
    places += [(extra or {}).get("location") or "" for extra in job.get("secondaryLocations") or []]
    country = (((job.get("address") or {}).get("postalAddress") or {}).get("addressCountry")
               or "")
    text = " / ".join(dict.fromkeys(p for p in places if p))
    if country and country.lower() not in text.lower():
        text = f"{text}, {country}" if text else country
    if job.get("isRemote"):
        text = f"{text} (Remote)".strip()
    return text


def _ashby_salary(job: Mapping[str, Any]) -> str | None:
    summary = (job.get("compensation") or {}).get("compensationTierSummary")
    return f"{summary} (Ashby)" if summary else None


def ashby(company: TargetCompany, board: Board, get: Getter, keep: Prefilter):
    """Ashby's public job board API (the one the hosted board page reads)."""
    data = get(ASHBY_API.format(token=board.token), {"includeCompensation": "true"}) or {}
    postings, dropped = [], 0
    for job in data.get("jobs") or []:
        if job.get("isListed") is False:
            continue
        title = job.get("title") or ""
        location = _ashby_location(job)
        if not keep(title, location):
            dropped += 1
            continue
        postings.append(
            RawPosting(
                source=SOURCE,
                board=BOARD,
                title=title,
                company=company.name,
                location_text=location,
                url=job.get("jobUrl") or job.get("applyUrl") or "",
                posting_id=f"ashby-{board.token}-{job.get('id')}",
                posted_date=_iso_date(job.get("publishedAt")),
                salary_text=_ashby_salary(job),
                description=job.get("descriptionPlain") or html_to_text(job.get("descriptionHtml")),
            )
        )
    return postings, dropped, 0


# ---------------------------------------------------------------- Workable, Recruitee,
# Personio and Teamtailor (23 Oct). Their public career-site feeds; the field names are read
# defensively (the docs found were thin), so an unknown shape gives fewer fields, not an error.

WORKABLE_API = "https://apply.workable.com/api/v1/widget/accounts/{token}"
WORKABLE_HOST_NAME = "apply.workable.com"
WORKABLE_GUESSES = 2  # names of a company guessed on Workable
RECRUITEE_API = "https://{token}.recruitee.com/api/offers/"
PERSONIO_FEED = "https://{token}.jobs.personio.{tld}/xml?language=en"
TEAMTAILOR_FEED = "https://{token}.teamtailor.com/jobs.rss"


def _place(*parts: Any, remote: bool = False) -> str:
    text = ", ".join(dict.fromkeys(str(p).strip() for p in parts if p and str(p).strip()))
    return f"{text} (Remote)".strip() if remote else text


def _first(job: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        if job.get(name) not in (None, "", []):
            return job[name]
    return None


def _workable_location(job: Mapping[str, Any]) -> str:
    places = [_place(p.get("city"), p.get("region"), p.get("country"))
              for p in job.get("locations") or [] if isinstance(p, Mapping)]
    text = " / ".join(dict.fromkeys(p for p in places if p)) or _place(
        job.get("city"), job.get("state"), job.get("country"))
    return _place(text, remote=bool(job.get("telecommuting") or job.get("remote")))


def workable(company: TargetCompany, board: Board, get: Getter, keep: Prefilter):
    """Workable's public career widget (apply.workable.com/<account>)."""
    data = get(WORKABLE_API.format(token=board.token), {"details": "true"}) or {}
    postings, dropped = [], 0
    for job in data.get("jobs") or []:
        title = job.get("title") or ""
        location = _workable_location(job)
        if not keep(title, location):
            dropped += 1
            continue
        code = _first(job, "shortcode", "id") or ""
        url = _first(job, "url", "shortlink", "application_url") or (
            f"https://apply.workable.com/{board.token}/j/{code}/" if code else "")
        postings.append(RawPosting(
            source=SOURCE, board=BOARD, title=title, company=company.name,
            location_text=location, url=url, posting_id=f"workable-{board.token}-{code}",
            posted_date=_iso_date(_first(job, "published_on", "created_at", "published")),
            description=html_to_text(_first(job, "description", "full_description")),
        ))
    return postings, dropped, 0


def _own_domain_offers(board: Board, page: PageGetter) -> Mapping[str, Any]:
    _, text = page(f"https://{board.host}{RECRUITEE_OFFERS}")
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, Mapping) else {}


def recruitee(company: TargetCompany, board: Board, get: Getter, keep: Prefilter,
              page: PageGetter | None = None):
    """Recruitee's public careers site API (<company>.recruitee.com/api/offers/). On a
    company's own domain it is read with `page`, like the careers page itself."""
    if board.host:
        data = _own_domain_offers(board, page) if page is not None else {}
    else:
        data = get(RECRUITEE_API.format(token=board.token), {}) or {}
    postings, dropped = [], 0
    for job in data.get("offers") or []:
        if job.get("status") not in (None, "published"):
            continue
        title = job.get("title") or ""
        places = [_place(p.get("city"), p.get("country"))
                  for p in job.get("locations") or [] if isinstance(p, Mapping)]
        location = _place(" / ".join(dict.fromkeys(p for p in places if p)) or _place(
            _first(job, "location", "city"), job.get("country")),
            remote=bool(job.get("remote")) and not job.get("hybrid"))
        if not keep(title, location):
            dropped += 1
            continue
        body = "\n".join(filter(None, (html_to_text(job.get("description")),
                                       html_to_text(job.get("requirements")))))
        postings.append(RawPosting(
            source=SOURCE, board=BOARD, title=title, company=company.name,
            location_text=location,
            url=_first(job, "careers_url", "url") or "",
            posting_id=f"recruitee-{board.token}-{_first(job, 'id', 'slug')}",
            posted_date=_iso_date(_first(job, "published_at", "created_at")),
            description=body or None,
        ))
    return postings, dropped, 0


def _children(node: ElementTree.Element) -> dict[str, str]:
    """{tag without namespace: text} of a node's direct children."""
    return {child.tag.rsplit("}", 1)[-1]: (child.text or "").strip() for child in node}


def personio(company: TargetCompany, board: Board, page: PageGetter, keep: Prefilter):
    """Personio's public job feed (<company>.jobs.personio.de/xml)."""
    tld = board.site or "de"
    _, text = page(PERSONIO_FEED.format(token=board.token, tld=tld))
    try:
        root = ElementTree.fromstring(text.encode("utf-8") if isinstance(text, str) else text)
    except ElementTree.ParseError:
        return [], 0, 0
    postings, dropped = [], 0
    for position in root.iter("position"):
        fields = _children(position)
        offices = [fields.get("office")] + [(o.text or "").strip()
                                           for o in position.iter("additionalOffice")]
        title = fields.get("name") or ""
        location = " / ".join(dict.fromkeys(o for o in offices if o))
        if not keep(title, location):
            dropped += 1
            continue
        parts = []
        for section in position.iter("jobDescription"):
            section_fields = _children(section)
            parts += [section_fields.get("name") or "",
                      html_to_text(section_fields.get("value")) or ""]
        job_id = fields.get("id") or ""
        postings.append(RawPosting(
            source=SOURCE, board=BOARD, title=title, company=company.name,
            location_text=location,
            url=f"https://{board.token}.jobs.personio.{tld}/job/{job_id}" if job_id else "",
            posting_id=f"personio-{board.token}-{job_id}",
            posted_date=_iso_date(fields.get("createdAt")),
            description="\n".join(p for p in parts if p) or None,
        ))
    return postings, dropped, 0


def teamtailor(company: TargetCompany, board: Board, page: PageGetter, keep: Prefilter):
    """Teamtailor's public jobs feed (<company>.teamtailor.com/jobs.rss, first 100 jobs), or
    the same feed on the company's own domain."""
    _, text = page(f"https://{board.host}/jobs.rss" if board.host
                   else TEAMTAILOR_FEED.format(token=board.token))
    try:
        root = ElementTree.fromstring(text.encode("utf-8") if isinstance(text, str) else text)
    except ElementTree.ParseError:
        return [], 0, 0
    postings, dropped = [], 0
    for item in root.iter("item"):
        fields = _children(item)
        places = []
        for node in item.iter():
            if node.tag.rsplit("}", 1)[-1] == "location":
                loc = _children(node)
                places.append(_place(loc.get("city") or loc.get("name"), loc.get("country"))
                              or (node.text or "").strip())
        remote = (fields.get("remoteStatus") or "").lower() in ("fully", "remote", "temporary")
        title = fields.get("title") or ""
        location = _place(" / ".join(dict.fromkeys(p for p in places if p)), remote=remote)
        if not keep(title, location):
            dropped += 1
            continue
        link = fields.get("link") or ""
        try:
            posted = parsedate_to_datetime(fields.get("pubDate") or "").date()
        except (TypeError, ValueError):
            posted = None
        postings.append(RawPosting(
            source=SOURCE, board=BOARD, title=title, company=company.name,
            location_text=location, url=link,
            posting_id=f"teamtailor-{board.token}-" + (fields.get("guid") or link).rstrip("/")
            .rsplit("/", 1)[-1],
            posted_date=posted,
            description=html_to_text(fields.get("description")),
        ))
    return postings, dropped, 0


def _traffit_place(place: Mapping[str, Any]) -> str:
    """"Warszawa, Poland": the country by its code (the list writes "Polska")."""
    code = str(place.get("iso") or "").lower()
    return _place(place.get("locality"), SR_COUNTRIES.get(code) or place.get("country"))


def traffit(company: TargetCompany, board: Board, get: Getter, keep: Prefilter):
    """Traffit's public list of published adverts (the newest 100: http.API_HEADERS)."""
    data = get(TRAFFIT_API.format(token=board.token), {})
    postings, dropped = [], 0
    for job in data if isinstance(data, list) else []:
        advert = job.get("advert") if isinstance(job, Mapping) else None
        if not isinstance(advert, Mapping):
            continue
        title = " ".join(str(advert.get("name") or "").split())
        places = [_traffit_place(p) for p in advert.get("locations") or []
                  if isinstance(p, Mapping)]
        location = " / ".join(dict.fromkeys(p for p in places if p))
        url = str(job.get("url") or "")
        if not title or not url or not keep(title, location):
            dropped += 1
            continue
        parts = []
        for section in advert.get("values") or []:
            if not isinstance(section, Mapping) or section.get("field_id") == "geolocation":
                continue
            text = html_to_text(str(section.get("value") or ""))
            if text:
                parts += [str(section.get("name") or ""), text]
        postings.append(RawPosting(
            source=SOURCE, board=BOARD, title=title, company=company.name,
            location_text=location, url=url,
            posting_id=f"traffit-{board.token}-{job.get('id')}",
            posted_date=_iso_date(job.get("valid_start")),
            description="\n".join(p for p in parts if p) or None,
        ))
    return postings, dropped, 0


# ---------------------------------------------------------------- SuccessFactors

# ---------------------------------------------------------------- Eightfold (C4, 26 Oct)
# The career sites of Microsoft and Ericsson. Their search API is read the way the site's own
# page reads it; it could not be tried from Claude Code's machine, so the answer is read
# defensively (two known shapes) and `python -m jobengine.sweep --check-boards` shows whether
# it works. /fetch reads these boards only with sweep.ats.eightfold_in_fetch: true.

EIGHTFOLD_APIS = ("/api/apply/v2/jobs", "/api/pcsx/search")
EIGHTFOLD_PAGE = 50
EIGHTFOLD_COUNTRIES = ("Poland", "Netherlands", "Ireland")


def eightfold_link(board: Board) -> str:
    return f"https://{board.host}/careers?domain={board.token}"


def _eightfold_positions(data: Any) -> list[Mapping[str, Any]]:
    if not isinstance(data, Mapping):
        return []
    found = data.get("positions")
    if found is None and isinstance(data.get("data"), Mapping):
        found = data["data"].get("positions")
    return [p for p in found or [] if isinstance(p, Mapping)]


def _eightfold_date(value: Any) -> date | None:
    try:
        stamp = float(value)
    except (TypeError, ValueError):
        return _iso_date(value if isinstance(value, str) else None)
    if stamp > 10_000_000_000:  # milliseconds
        stamp /= 1000
    try:
        return datetime.fromtimestamp(stamp, tz=UTC).date()
    except (OverflowError, OSError, ValueError):
        return None


def _eightfold_location(job: Mapping[str, Any]) -> str:
    places = [p for p in job.get("locations") or [] if isinstance(p, str)]
    if not places and job.get("location"):
        places = [str(job["location"])]
    return " / ".join(dict.fromkeys(places))


def eightfold(company: TargetCompany, board: Board, get: Getter, keep: Prefilter,
              terms: tuple[str, ...]):
    """An Eightfold career site: each search word, filtered to your three countries."""
    origin = f"https://{board.host}"
    api = None
    postings: dict[str, RawPosting] = {}
    dropped = 0
    for term in terms:
        for country in EIGHTFOLD_COUNTRIES:
            params = {"domain": board.token, "query": term, "location": country,
                      "start": 0, "num": EIGHTFOLD_PAGE, "sort_by": "relevance"}
            if api is None:  # the first answer tells which API this site has
                for path in EIGHTFOLD_APIS:
                    try:
                        data = get(origin + path, params)
                    except http.HttpError as exc:
                        if exc.status not in (400, 404, 405):
                            raise
                        continue
                    if _eightfold_positions(data) or isinstance(data, Mapping):
                        api = path
                        break
                if api is None:
                    raise http.HttpError(f"GET {origin}{EIGHTFOLD_APIS[0]} failed: no job API "
                                         "found", status=404)
            else:
                data = get(origin + api, params)
            for job in _eightfold_positions(data):
                title = str(job.get("name") or job.get("title") or job.get("posting_name") or "")
                location = _eightfold_location(job)
                job_id = str(job.get("id") or job.get("display_job_id") or "")
                if not title or not job_id or f"eightfold-{job_id}" in postings:
                    continue
                if not keep(title, location):
                    dropped += 1
                    continue
                link = str(job.get("canonicalPositionUrl") or job.get("positionUrl") or "")
                url = urljoin(origin, link) if link else \
                    f"{origin}/careers/job/{job_id}?domain={board.token}"
                postings[f"eightfold-{job_id}"] = RawPosting(
                    source=SOURCE, board=BOARD, title=title, company=company.name,
                    location_text=location, url=url,
                    posting_id=f"eightfold-{board.token}-{job_id}",
                    posted_date=_eightfold_date(job.get("t_create") or job.get("postedTs")),
                    description=html_to_text(job.get("job_description")))
    return list(postings.values()), dropped, 0


SF_LOCATION = re.compile(r"\(([^()]*)\)\s*$")
SF_COUNTRY_CODES = {"PL": "Poland", "NL": "Netherlands", "IE": "Ireland"}


def _sf_location(text: str) -> str:
    """"Utrecht, NL, 3542 AB" -> "Utrecht, Netherlands" (the feed gives country codes)."""
    parts = [p.strip() for p in text.split(",") if p.strip()]
    out = []
    for part in parts:
        if re.fullmatch(r"[A-Z]{2}", part):
            out.append(SF_COUNTRY_CODES.get(part, part))
        elif not re.search(r"\d", part):
            out.append(part)
    return ", ".join(dict.fromkeys(out))


def feed_items(text: str) -> list[dict[str, str]]:
    """The <item>s of an RSS feed as {tag: text}; [] when it is not a readable feed."""
    try:
        root = ElementTree.fromstring(text.encode("utf-8") if isinstance(text, str) else text)
    except ElementTree.ParseError:
        return []
    items = []
    for item in root.iter("item"):
        items.append({child.tag: (child.text or "").strip() for child in item})
    return items


def _sf_date(text: str | None) -> date | None:
    try:
        return datetime.strptime((text or "").strip()[:16], "%a, %d %b %Y").date()
    except ValueError:
        return None


def successfactors(company: TargetCompany, board: Board, page: PageGetter, keep: Prefilter,
                   terms: tuple[str, ...]):
    """A SuccessFactors career site's job feed, one search per term (newest first). The
    title carries the place in brackets: "DevOps Engineer (Utrecht, NL, 3542 AB)"."""
    postings, dropped, seen = [], 0, set()
    for term in terms:
        text = ""
        for rows in (SF_ROWS, SF_ROWS_SMALL):
            query = urlencode({"locale": board.site or "en_US", "keywords": f"({term})",
                               "sortColumn": "referencedate", "sortDirection": "desc",
                               "rows": rows})
            try:
                _, text = page(f"{board.token}/services/rss/job/?{query}")
                break
            except http.HttpError as exc:
                if rows == SF_ROWS_SMALL or "larger than" not in str(exc):
                    raise
        for item in feed_items(text):
            link = item.get("link") or item.get("guid") or ""
            raw_title = " ".join((item.get("title") or "").split())
            if not link or not raw_title or link in seen:
                continue
            seen.add(link)
            place = SF_LOCATION.search(raw_title)
            title = SF_LOCATION.sub("", raw_title).strip() if place else raw_title
            location = _sf_location(place.group(1)) if place else ""
            if not keep(title, location):
                dropped += 1
                continue
            job_id = re.search(r"/(\d{5,})/?$", link)
            postings.append(RawPosting(
                source=SOURCE, board=BOARD, title=title, company=company.name,
                location_text=location, url=link,
                posting_id=f"sf-{job_id.group(1) if job_id else link}",
                posted_date=_sf_date(item.get("pubDate")),
                description=html_to_text(item.get("description")),
            ))
    return postings, dropped, 0


# ---------------------------------------------------------------- Phenom

PHENOM_DATA = '"eagerLoadRefineSearch":'
PHENOM_PAGE_SIZE = 10
# Up to 50 jobs a search word: two pages (20 worldwide) found none in Poland for Allianz
# (11 Oct). A short page ends the word's search early.
PHENOM_MAX_PAGES = 5


def phenom_jobs(text: str) -> list[Mapping[str, Any]]:
    """The jobs a Phenom search results page carries in its page data, or []."""
    start = text.find(PHENOM_DATA)
    if start < 0:
        return []
    try:
        data, _ = json.JSONDecoder().raw_decode(text, start + len(PHENOM_DATA))
    except ValueError:
        return []
    jobs = ((data or {}).get("data") or {}).get("jobs") if isinstance(data, dict) else None
    return [j for j in jobs or [] if isinstance(j, Mapping)]


def _phenom_slug(title: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-") or "job"


def phenom(company: TargetCompany, board: Board, page: PageGetter, keep: Prefilter,
           terms: tuple[str, ...]):
    """Jobs on a Phenom career site's search results pages (10 a page, up to five a term)."""
    postings, dropped, seen = [], 0, set()
    for term in terms:
        for n in range(PHENOM_MAX_PAGES):
            query = urlencode({"keywords": term, "from": n * PHENOM_PAGE_SIZE})
            _, text = page(f"{board.token}/search-results?{query}")
            jobs = phenom_jobs(text)
            for job in jobs:
                job_id = str(job.get("jobId") or job.get("reqId") or job.get("jobSeqNo") or "")
                title = str(job.get("title") or "")
                if not job_id or not title or job_id in seen:
                    continue
                seen.add(job_id)
                location = str(job.get("cityStateCountry") or job.get("location") or "")
                if job.get("country") and str(job["country"]) not in location:
                    location = f"{location}, {job['country']}" if location else str(job["country"])
                if not keep(title, location):
                    dropped += 1
                    continue
                postings.append(RawPosting(
                    source=SOURCE, board=BOARD, title=title, company=company.name,
                    location_text=location,
                    url=f"{board.token}/job/{job_id}/{_phenom_slug(title)}",
                    posting_id=f"phenom-{job.get('jobSeqNo') or job_id}",
                    posted_date=_iso_date(job.get("postedDate")),
                    description=job.get("descriptionTeaser") or None,
                ))
            if len(jobs) < PHENOM_PAGE_SIZE:
                break
    return postings, dropped, 0


# ---------------------------------------------------------------- Oracle Cloud HCM

ORACLE_PAGE_SIZE = 25
ORACLE_MAX_PLACES = 6  # cities searched one by one when a site names no country


def oracle(company: TargetCompany, board: Board, get: Getter, keep: Prefilter,
           terms: tuple[str, ...]):
    """Oracle Cloud HCM candidate site search (the public REST call its own page makes),
    newest first, one search per term."""
    api = f"https://{board.host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
    params = {"onlyData": "true", "expand": "requisitionList.secondaryLocations"}

    def search(term: str, location_id: str = "") -> Mapping[str, Any]:
        finder = (f'findReqs;siteNumber={board.token},facetsList=LOCATIONS,'
                  f'limit={ORACLE_PAGE_SIZE},keyword="{term}",sortBy=POSTING_DATES_DESC')
        if location_id:
            finder += f",selectedLocationsFacet={location_id}"
        return get(api, {**params, "finder": finder}) or {}

    postings, dropped, seen = [], 0, set()
    # Big sites list jobs from everywhere (JPMorgan: 1 of 128 in Poland, the Netherlands or
    # Ireland on 5 Oct), so each search is made once per country the site's own location
    # filter names; without that filter, once for all places.
    first = search(terms[0]) if terms else {}
    facets = [f for item in first.get("items") or [] for f in item.get("locationsFacet") or []
              if isinstance(f, Mapping) and f.get("Id")]
    country_ids = [str(f["Id"]) for f in facets if str(f.get("Name") or "").strip() in ANY_COUNTRY]
    if not country_ids:  # places named with their country ("Warsaw, Poland")
        country_ids = [str(f["Id"]) for f in facets
                       if any(str(f.get("Name") or "").strip().endswith(f", {c}")
                              for c in ANY_COUNTRY)][:ORACLE_MAX_PLACES]
    if not country_ids and terms:
        # The filter lists only the biggest places (JPMorgan: 40, all in the US on 5 Oct):
        # a search for the country's name brings that country into the list, with its id.
        for country in ANY_COUNTRY:
            answer = search(country)
            country_ids += [str(f["Id"]) for item in answer.get("items") or []
                            for f in item.get("locationsFacet") or []
                            if isinstance(f, Mapping) and f.get("Id")
                            and str(f.get("Name") or "").strip() == country]
    answers = ((search(term, cid) for term in terms for cid in country_ids) if country_ids
               else (first if n == 0 else search(term) for n, term in enumerate(terms)))
    for data in answers:
        for found in data.get("items") or []:
            for job in found.get("requisitionList") or []:
                job_id = str(job.get("Id") or "")
                title = str(job.get("Title") or "")
                if not job_id or not title or job_id in seen:
                    continue
                seen.add(job_id)
                places = [str(job.get("PrimaryLocation") or "")]
                places += [str(x.get("Name") or "") for x in job.get("secondaryLocations") or []
                           if isinstance(x, Mapping)]
                location = " / ".join(dict.fromkeys(p for p in places if p))
                if not keep(title, location):
                    dropped += 1
                    continue
                postings.append(RawPosting(
                    source=SOURCE, board=BOARD, title=title, company=company.name,
                    location_text=location,
                    url=(f"https://{board.host}/hcmUI/CandidateExperience/en/sites/"
                         f"{board.token}/job/{job_id}"),
                    posting_id=f"oracle-{board.host.split('.')[0]}-{job_id}",
                    posted_date=_iso_date(job.get("PostedDate")),
                    description=job.get("ShortDescriptionStr") or None,
                ))
    return postings, dropped, 0


# ---------------------------------------------------------------- Amazon

AMAZON_SEARCH_URL = "https://www.amazon.jobs/en/search.json"
AMAZON_COUNTRIES = {"IRL": "Ireland", "POL": "Poland", "NLD": "Netherlands"}
AMAZON_PAGE_SIZE = 100


def _amazon_date(value: str | None) -> date | None:
    try:
        return datetime.strptime((value or "").strip(), "%B %d, %Y").date()
    except ValueError:
        return None


def _amazon_description(job: Mapping[str, Any]) -> str | None:
    parts = []
    for key, heading in (("description", "Description"),
                         ("basic_qualifications", "Basic qualifications"),
                         ("preferred_qualifications", "Preferred qualifications")):
        text = html_to_text(job.get(key))
        if text:
            parts.append(f"{heading}\n{text}")
    return "\n\n".join(parts) or None


def amazon(company: TargetCompany, get: Getter, keep: Prefilter, terms: tuple[str, ...]):
    """amazon.jobs search (the JSON its own search page uses), in Ireland, Poland and
    the Netherlands. Every result carries the full description."""
    listed: dict[str, Mapping[str, Any]] = {}
    for term in terms:
        params = {"base_query": term, "country[]": list(AMAZON_COUNTRIES),
                  "result_limit": AMAZON_PAGE_SIZE, "offset": 0, "sort": "recent"}
        data = get(AMAZON_SEARCH_URL, params) or {}
        for job in data.get("jobs") or []:
            key = str(job.get("id_icims") or job.get("id") or "")
            if key:
                listed.setdefault(key, job)
    postings, dropped = [], 0
    for key, job in listed.items():
        title = job.get("title") or ""
        code = str(job.get("country_code") or "").upper()
        location = ", ".join(p for p in (job.get("city"), AMAZON_COUNTRIES.get(code, code)) if p)
        if not keep(title, location):
            dropped += 1
            continue
        path = job.get("job_path") or f"/en/jobs/{key}"
        postings.append(
            RawPosting(
                source=SOURCE,
                board=BOARD,
                title=title,
                company=company.name,
                location_text=location,
                url=f"https://www.amazon.jobs{path}",
                posting_id=f"amazon-{key}",
                posted_date=_amazon_date(job.get("posted_date")),
                description=_amazon_description(job),
            )
        )
    return postings, dropped, 0


# ---------------------------------------------------------------- Avature (list pages)

AVATURE_PAGE_SIZE = 50
AVATURE_MAX_PAGES = 6
AVATURE_JOB = re.compile(r"/JobDetail/(?:[^/?#]*/)?(\d+)")


def _page_url(url: str, offset: int) -> str:
    parts = urlsplit(url)
    query = {k: v for k, v in parse_qs(parts.query, keep_blank_values=True).items()
             if k not in ("jobRecordsPerPage", "jobOffset")}
    query["jobRecordsPerPage"] = [str(AVATURE_PAGE_SIZE)]
    query["jobOffset"] = [str(offset)]
    return urlunsplit(parts._replace(query=urlencode(query, doseq=True)))


def _card_location(anchor: Any, title: str) -> str:
    """The place line next to a job link: "Gdansk, Warsaw - Poland"."""
    node = anchor
    for _ in range(4):
        node = node.parent
        if node is None:
            break
        jobs = {m.group(1) for a in node.find_all("a", href=True)
                if (m := AVATURE_JOB.search(a["href"]))}
        if len(jobs) > 1:  # this block holds other jobs too
            break
        lines = [line.strip() for line in node.get_text("\n").splitlines() if line.strip()]
        if len(lines) > 12:
            break
        for line in lines:
            if line != title and len(line) < 200 and (
                re.search(r"poland|netherlands|ireland|polska|nederland", line, re.I)
            ):
                return line
    return ""


def avature(company: TargetCompany, board: Board, page: PageGetter, keep: Prefilter):
    """Jobs listed on an Avature SearchJobs page (the page's own filters, for example the
    country, are kept). Descriptions are read later from each job page (sweep/fulltext.py)."""
    postings, dropped, seen = [], 0, set()
    for n in range(AVATURE_MAX_PAGES):
        final_url, html_text = page(_page_url(board.token, n * AVATURE_PAGE_SIZE))
        soup = BeautifulSoup(html_text, "html.parser")
        found = 0
        for anchor in soup.find_all("a", href=True):
            href = urljoin(final_url, anchor["href"])
            match = AVATURE_JOB.search(href)
            title = anchor.get_text(" ", strip=True)
            if not match or match.group(1) in seen or not title or len(title) > 150:
                continue
            seen.add(match.group(1))
            found += 1
            location = _card_location(anchor, title) or company.region or ""
            if not keep(title, location):
                dropped += 1
                continue
            postings.append(RawPosting(
                source=SOURCE, board=BOARD, title=title, company=company.name,
                location_text=location, url=href, posting_id=f"avature-{match.group(1)}",
            ))
        if found < AVATURE_PAGE_SIZE:
            break
    return postings, dropped, 0


# ---------------------------------------------------------------- finding the board


# Words dropped from a company name before it is tried as a board name.
NAME_NOISE = {"sp", "z", "o", "oo", "s", "a", "sa", "bv", "b", "v", "nv", "n", "ltd", "limited",
              "inc", "gmbh", "plc", "llc", "group", "the", "ireland", "poland", "netherlands",
              "polska", "nederland", "europe", "emea", "technology", "technologies",
              # FETCH-23 B (24 Dec): "ProPursuit Careers"; "SE", "AG", "AB" are legal forms
              "careers", "career", "jobs", "se", "ag", "ab"}
# FETCH-23 B: a slogan after a spaced dash ("MO4 - Setting New Offshore Standards")
_SLOGAN = re.compile(r"\s+[-\u2013\u2014|]\s+")
COUNTRY_SLUG = {"Netherlands": "netherlands", "Poland": "poland", "Ireland": "ireland"}
MAX_GUESS_SLUGS = 4


def canon_name(name: str) -> str:
    """"Infosys (IE)" -> "infosys": the company without its country suffix, lower case."""
    return " ".join(re.sub(r"\(.*?\)", " ", name).lower().split())


MAX_SLUG = 63  # the longest a part of a host name may be (Recruitee boards are hosts)


def name_slugs(name: str) -> list[str]:
    """Board names a company may use: "Acme Cloud (IE)" gives acmecloud and acme-cloud.

    P27 / F25-33 (5 Dec): without its legal form first ("PHOENIX CONTACT BUSINESS SERVICES
    SPÓŁKA Z OGRANICZONĄ ODPOWIEDZIALNOŚCIĄ" gave one name over 63 characters, and the
    Recruitee host failed with "UnicodeError: label empty or too long")."""
    from jobengine.screen.add_link import short_company

    base = re.sub(r"\(.*?\)", " ", short_company(_SLOGAN.split(name)[0]).lower())
    words = [w for w in re.split(r"[^a-z0-9]+", base) if w and w not in NAME_NOISE]
    if not words:
        return []
    return [slug for slug in dict.fromkeys(["".join(words), "-".join(words)])
            if len(slug) <= MAX_SLUG]


def guess_slugs(name: str, country: str | None = None) -> list[str]:
    """FETCH-23 B (24 Dec): the board names to try, best first. The full name before its
    words are cut ("Deloitte Netherlands" is the SmartRecruiters board deloittenetherlands,
    and the cut drops "Netherlands" and "Group"), then name_slugs, then the name with the
    row's country added ("Deloitte" in the Netherlands: deloittenetherlands)."""
    from jobengine.screen.add_link import short_company

    head = _SLOGAN.split(name)[0]
    base = re.sub(r"\(.*?\)", " ", short_company(head).lower())
    full = [w for w in re.split(r"[^a-z0-9]+", base) if w]
    cut = name_slugs(name)
    out = ["".join(full)] if full else []
    out += cut
    land = COUNTRY_SLUG.get(str(country or ""))
    if cut and land and land not in cut[0]:
        out.append(cut[0].replace("-", "") + land)
    return [s for s in dict.fromkeys(out) if s and len(s) <= MAX_SLUG][:MAX_GUESS_SLUGS]


def _problem(exc: http.HttpError) -> str:
    if exc.status:
        return f"HTTP {exc.status}"
    return "blocked" if "page not read" in str(exc) else "no answer"


class Detector:
    """Finds the job board of companies whose careers URL is their own site.

    1. Read the careers page and use the ATS it redirects to or links to.
    2. Otherwise try the company name on the public Greenhouse, Lever, SmartRecruiters and
       Ashby APIs (many career sites block robots, but their ATS answers).
    A company whose Careers URL changed since is checked again at once.
    Results, also "nothing found" and the reason, are kept in bot_state for a week. Sites that
    refused us are listed so their job board link can be put in Careers URL."""

    def __init__(self, s: Settings, page: PageGetter | None, get: Getter | None, state: Any,
                 today: date):
        cfg = s.sweep.get("ats") or {}
        self.page = page
        self.get = get
        self.state = state
        self.today = today
        self.every = timedelta(days=int(cfg.get("detect_every_days", DEFAULT_DETECT_EVERY_DAYS)))
        self.left = int(cfg.get("max_detect_per_run", DEFAULT_MAX_DETECT_PER_RUN))
        self.guess_names = bool(cfg.get("guess_by_name", True))
        self.cache: dict[str, Any] = {}
        if state is not None:
            try:
                self.cache = dict(state.get(DETECT_KEY) or {})
            except Exception:  # a missing cache only means pages are read again
                log.exception("could not read %s", DETECT_KEY)
        self.changed = False
        self.found = 0
        self.blocked: list[str] = []  # "Company (HTTP 403)"
        self.no_board: list[str] = []  # page read, no known board linked, name not found

    def _note(self, company: TargetCompany, entry: Mapping[str, Any]) -> None:
        if entry.get("ats"):
            return
        if entry.get("problem"):
            self.blocked.append(f"{company.name} ({entry['problem']})")
        else:
            self.no_board.append(company.name)

    def _due(self, entry: Mapping[str, Any], checked: date) -> bool:
        """An answer that is not sure (Workable refused, or did not answer) counts one day."""
        every = timedelta(days=1) if entry.get("unsure") else self.every
        return self.today - checked >= every

    def _cached(self, company: TargetCompany) -> tuple[bool, Board | None]:
        """(True, board) when the cache or the run budget decides; (False, None) when the
        careers page must be read."""
        entry = self.cache.get(company.name)
        if entry and entry.get("url") != (company.careers_url or ""):
            entry = None  # the Careers URL changed since (or was never noted): check again
        if entry and entry.get("ats") and str(entry.get("token")).lower() in NOT_ACCOUNTS:
            entry = None  # FETCH-46 B: saved before we knew that this is no company
        checked = _iso_date(entry.get("checked")) if entry else None
        if entry and checked and not self._due(entry, checked):
            self._note(company, entry)
            return True, Board.from_dict(entry) if entry.get("ats") else None
        if self.left <= 0:
            return True, Board.from_dict(entry) if entry and entry.get("ats") else None
        self.left -= 1
        return False, None

    def _check(self, company: TargetCompany) -> tuple[Board | None, str | None, bool]:
        """Network only (safe on a worker thread): read the careers page, then guess. The
        last value: a guess was refused or not answered, so "no board" is not sure."""
        board, problem, unsure = None, None, False
        url = company.careers_url or ""
        if self.page is not None and url.lower().startswith("https://"):
            try:
                final_url, page = self.page(url)
                board = board_in_page(final_url, page)
            except http.HttpError as exc:
                log.info("careers page not read for %s: %s", company.name, exc)
                problem = _problem(exc)
        if board is None and self.guess_names:
            board, unsure = self._guess(company)
        return board, problem, unsure

    def _record(self, company: TargetCompany, board: Board | None,
                problem: str | None, unsure: bool = False) -> Board | None:
        old = self.cache.get(company.name) or {}
        if board is None and unsure and old.get("ats") and old.get("url") == (
                company.careers_url or ""):
            board = Board.from_dict(old)  # found before; a refusal now does not undo that
        else:
            unsure = unsure and board is None
        entry = {**(board.as_dict() if board else {"ats": None}),
                 "checked": self.today.isoformat(), "url": company.careers_url or ""}
        if unsure:
            entry["unsure"] = True  # checked again tomorrow (_due)
        if board is None and problem:
            entry["problem"] = problem
        self.cache[company.name] = entry
        self.changed = True
        if board is not None:
            self.found += 1
        self._note(company, entry)
        return board

    def board(self, company: TargetCompany) -> Board | None:
        decided, board = self._cached(company)
        if decided:
            return board
        return self._record(company, *self._check(company))

    def known(self, companies: list[TargetCompany]) -> tuple[dict[str, Board | None],
                                                            list[TargetCompany]]:
        """What the cache or the run's budget decides without a request, and the companies
        whose careers page must be read (check)."""
        out: dict[str, Board | None] = {}
        to_check = []
        for company in companies:
            decided, board = self._cached(company)
            if decided:
                out[company.name] = board
            else:
                to_check.append(company)
        # The boards found before come first: their check asks for the name that worked.
        to_check.sort(key=lambda c: not (self.cache.get(c.name) or {}).get("ats"))
        return out, to_check

    def check(self, companies: list[TargetCompany], workers: int) -> dict[str, Board | None]:
        """Read the careers pages, `workers` at a time, then guess the names. The cache, the
        budget and the lists are updated here, in company order."""
        return {company.name: self._record(company, *found) for company, found in zip(
            companies, run_all(self._check, companies, workers), strict=True)}

    def resolve(self, companies: list[TargetCompany], workers: int) -> dict[str, Board | None]:
        """board() for many companies."""
        out, to_check = self.known(companies)
        return {**out, **self.check(to_check, workers)}

    def guess(self, company: TargetCompany) -> Board | None:
        """The company name as a Greenhouse, Lever, SmartRecruiters or Ashby board, when one
        exists and lists at least one job."""
        board, self.unsure = self._guess(company)
        return board

    def _guess(self, company: TargetCompany) -> tuple[Board | None, bool]:
        """(the board, was an answer missing). FETCH-23 B: a 429 or no answer is "not known",
        not "no board"."""
        unsure = False
        if self.get is None:
            return None, False
        for n, slug in enumerate(guess_slugs(company.name, company.region)):
            probes = (
                (Board("greenhouse", slug), f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
                 {}),
                (Board("lever", slug), f"https://api.lever.co/v0/postings/{slug}",
                 {"mode": "json", "limit": 1}),
                (Board("lever", slug, eu=True), f"https://api.eu.lever.co/v0/postings/{slug}",
                 {"mode": "json", "limit": 1}),
                (Board("smartrecruiters", slug),
                 f"https://api.smartrecruiters.com/v1/companies/{slug}/postings", {"limit": 1}),
                (Board("ashby", slug), ASHBY_API.format(token=slug), {}),
                (Board("workable", slug), WORKABLE_API.format(token=slug), {}),
                (Board("recruitee", slug), RECRUITEE_API.format(token=slug), {}),
            )
            for board, url, params in probes:
                if board.ats == "workable":
                    # FETCH-40 A: Workable counts every request of this machine. No name is
                    # guessed there after one HTTP 429 in this /fetch, and only the best two.
                    if n >= WORKABLE_GUESSES:
                        continue
                    if http.refused_since_run(WORKABLE_HOST_NAME):
                        unsure = True
                        continue
                try:
                    data = self.get(url, params)
                except http.HttpError as exc:
                    if exc.status == 429 or exc.status is None or exc.status >= 500:
                        unsure = True
                    continue
                except UnicodeError:  # P27: a name no host can hold
                    continue
                if _has_jobs(data):
                    log.info("board for %s found by name: %s %s", company.name, board.ats, slug)
                    return board, False
        return None, unsure

    def save(self) -> None:
        if self.changed and self.state is not None:
            try:
                self.state.set(DETECT_KEY, self.cache)
            except Exception:  # never fail a sweep over the cache
                log.exception("could not store %s", DETECT_KEY)


def _has_jobs(data: Any) -> bool:
    if isinstance(data, list):  # Lever
        return bool(data)
    if isinstance(data, dict):
        if "jobs" in data:  # Greenhouse, Ashby, Workable
            return bool(data["jobs"])
        if "offers" in data:  # Recruitee
            return bool(data["offers"])
        if "totalFound" in data:  # SmartRecruiters answers for any name
            return int(data.get("totalFound") or 0) > 0
    return False


# ---------------------------------------------------------------- source


def fetch(
    s: Settings,
    companies: list[TargetCompany],
    keep: Prefilter,
    get: Getter | None = None,
    post: Poster | None = None,
    page: PageGetter | None = None,
    state: Any = None,
    today: date | None = None,
    now: datetime | None = None,
) -> SourceResult:
    """ATS source over the active Target Companies. `get`, `post` and `page` are the fakes;
    `state` (bot_state) caches the boards found on careers pages and Workday's turns."""
    result = SourceResult(name=SOURCE)
    if get is None:

        def get(url: str, params: Mapping[str, Any]) -> Any:
            return http.get_json(url, params=params or None, s=s)

    if post is None:

        def post(url: str, body: Any) -> Any:
            return http.post_json(url, json=body, s=s)

    if page is None:

        def page(url: str) -> tuple[str, str]:
            return http.get_page(url, s=s, accept_json=url.endswith(RECRUITEE_OFFERS))

        def feed(url: str) -> tuple[str, str]:
            return http.get_page(url, s=s, accept_feed=True)
    else:
        feed = page

    today = today or date.today()
    cfg = s.sweep.get("ats") or {}
    overrides = s.sweep.get("ats_boards") or {}
    sr_budget = Budget(int(cfg.get("max_detail_calls", 20)))
    wd_budget = Budget(int(cfg.get("workday_detail_calls", 40)))
    terms = tuple(cfg.get("search_terms") or DEFAULT_SEARCH_TERMS)
    # LOG-08: fewer searches per Workday site (each one is a request Workday counts).
    wd_terms = tuple(cfg.get("workday_search_terms") or terms)
    wd_pages = int(cfg.get("workday_pages_per_term", 1))
    turns = WorkdayTurns(cfg, state, now or datetime.now(UTC),
                         "this PC" if s.app_env == "local" else "Cloud Run",
                         off=not workday_here(s))
    workers = max(1, int(s.sweep.get("workers", 8)))
    detector = Detector(s, page, get, state, today)
    active = [c for c in companies if c.active]
    # 1. Which board each company uses (careers pages are read several at a time).
    known = {c.name: detect_board(c, overrides) for c in active}
    # Companies with their own job site and no public job list (your decision of 5 Oct):
    # kept for contacts and referrals, covered by your alerts, never looked up here.
    own_sites = {canon_name(n) for n in cfg.get("own_site_companies") or []}
    for company in active:
        if known[company.name] is None and canon_name(company.name) in own_sites:
            result.own_site.append(company.name)
    skip = set(result.own_site)
    unknown = [c for c in active if known[c.name] is None and c.name not in skip]
    # FETCH-40 A: the boards that are known (Careers URL, ats_boards, learned or found before)
    # are read first. Guessing names comes after them, so it cannot use up a job system's
    # limit before the known boards are read.
    decided, to_check = detector.known(unknown)
    # A board shared by several rows (Capgemini, Capgemini (IE) and Capgemini (NL); Amazon and
    # AWS) is read once: every row gave the same jobs again on 6 Oct, three reads for one.
    read: set[tuple[Any, ...]] = set()

    def tasks_of(some: list[TargetCompany],
                 found: Mapping[str, Board | None]) -> list[tuple[TargetCompany, Board]]:
        tasks: list[tuple[TargetCompany, Board]] = []
        for company in some:
            board = known[company.name] or found.get(company.name)
            if board is not None and board.ats == "eightfold" and not cfg.get(
                    "eightfold_in_fetch"):
                result.own_site.append(company.name)  # until --check-boards shows it works
                continue
            if board is None or board.ats not in SUPPORTED:
                result.not_supported.append(company.name)
                continue
            key = ("amazon",) if board.ats == "amazon" else (
                board.ats, board.token.lower(), board.host, board.site, board.eu)
            if key in read:
                continue
            read.add(key)
            name = without_region(company.name).strip() or company.name
            tasks.append((replace(company, name=name), board))
        return tasks

    # 2. Every board's feed, several at a time; results are kept in company order.
    def read_board(task: tuple[TargetCompany, Board]) -> tuple[list[RawPosting], int] | str:
        company, board = task
        try:
            if board.ats == "greenhouse":
                postings, dropped, _ = greenhouse(company, board, get, keep)
            elif board.ats == "lever":
                postings, dropped, _ = lever(company, board, get, keep)
            elif board.ats == "workday":
                if http.workday_pause_left() > 0:
                    return LATER  # Workday refused this PC during this /fetch
                postings, dropped, _ = workday(company, board, get, post, keep, wd_budget,
                                               today, wd_terms, wd_pages)
            elif board.ats == "avature":
                postings, dropped, _ = avature(company, board, page, keep)
            elif board.ats == "amazon":
                postings, dropped, _ = amazon(company, get, keep, terms)
            elif board.ats == "ashby":
                postings, dropped, _ = ashby(company, board, get, keep)
            elif board.ats == "successfactors":
                postings, dropped, _ = successfactors(company, board, feed, keep, terms)
            elif board.ats == "phenom":
                postings, dropped, _ = phenom(company, board, page, keep, terms)
            elif board.ats == "oracle":
                postings, dropped, _ = oracle(company, board, get, keep, terms)
            elif board.ats == "workable":
                postings, dropped, _ = workable(company, board, get, keep)
            elif board.ats == "recruitee":
                postings, dropped, _ = recruitee(company, board, get, keep, page)
            elif board.ats == "personio":
                postings, dropped, _ = personio(company, board, feed, keep)
            elif board.ats == "teamtailor":
                postings, dropped, _ = teamtailor(company, board, feed, keep)
            elif board.ats == "traffit":
                postings, dropped, _ = traffit(company, board, get, keep)
            elif board.ats == "eightfold":
                postings, dropped, _ = eightfold(company, board, get, keep, terms)
            else:
                postings, dropped, _ = smartrecruiters(company, board, get, keep, sr_budget)
        except http.HttpError as exc:
            return str(exc)
        return postings, dropped

    dropped_total = 0
    busy: list[tuple[TargetCompany, Board]] = []  # Workable boards that answered HTTP 429

    def take(tasks: list[tuple[TargetCompany, Board]], outcomes: list[Any]) -> None:
        nonlocal dropped_total
        for (company, board), outcome in zip(tasks, outcomes, strict=True):
            refused = isinstance(outcome, str) and "HTTP 429" in outcome
            if board.ats == "workday" and (outcome == LATER or refused):
                turns.waiting += 1  # read in a later /fetch, not a site that blocks the bot
                continue
            if board.ats == "workable" and refused:
                busy.append((company, board))
                continue
            if isinstance(outcome, str):
                result.notes.append(f"ats {company.name}: {outcome}")
                # A wrong job board link (HTTP 404) shows in the summary, like a blocked site.
                status = re.search(r"HTTP (\d{3})", outcome)
                problem = f"HTTP {status.group(1)}" if status else "no answer"
                result.blocked.append(f"{company.name} (job board {problem})")
                continue
            postings, dropped = outcome
            result.postings.extend(postings)
            result.read.append(company.name)
            dropped_total += dropped
            if board.ats == "workday":
                turns.done(workday_key(board))

    in_reach = [c for c in active if c.name not in skip]
    waiting_names = {c.name for c in to_check}
    tasks = tasks_of([c for c in in_reach if c.name not in waiting_names], decided)
    first = [task for task in tasks if task[1].ats != "workday"]
    take(first, run_all(read_board, first, workers))
    found = detector.check(to_check, workers)
    rest = [task for task in tasks if task[1].ats == "workday"]
    rest += tasks_of(to_check, found)
    # LOG-08: only some Workday sites per /fetch, none while Workday rests after a refusal.
    wd_keys = [workday_key(board) for _, board in rest if board.ats == "workday"]
    picked = turns.pick(wd_keys)
    turns.waiting = len(wd_keys) - len(picked) - turns.recent
    rest = [(company, board) for company, board in rest
            if board.ats != "workday" or workday_key(board) in picked]
    take(rest, run_all(read_board, rest, workers))
    # FETCH-40 A: a Workable board refused with HTTP 429 is asked once more now that the others
    # are done, after the time Workable asked for, one by one. The first new refusal ends it.
    again, busy = busy, []
    pause = http.polite_pause_left(WORKABLE_HOST_NAME)
    if again and pause <= http.MAX_RETRY_AFTER:
        http._sleep(pause)
        while again and not busy:
            task = again.pop(0)
            take([task], [read_board(task)])
    place = {c.name: n for n, c in enumerate(active)}  # the lists in Target Companies order
    result.not_supported.sort(key=place.__getitem__)
    result.own_site.sort(key=place.__getitem__)
    result.busy = [company.name for company, _board in [*busy, *again]]
    detector.save()
    turns.save()
    result.workday_line = turns.line()
    if result.workday_line:
        log.info("%s", result.workday_line)
    if detector.found:
        result.notes.append(f"ats: found the job board of {detector.found} companies "
                            "on their careers page or by their name")
    result.blocked = detector.blocked + result.blocked
    result.no_board = detector.no_board
    if dropped_total:
        result.notes.append(
            f"ats: {dropped_total} postings outside title or location scope were not fetched"
        )
    return result
