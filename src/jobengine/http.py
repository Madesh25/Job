"""The one place that makes HTTP requests for the sweep (spec section 8).

Every API request is checked by safety.assert_fetch_allowed first: https only, host on
safety.allowed_hosts, and never a linkedin host. Job pages (get_page) go through
safety.assert_page_fetch_allowed instead: any public https host, never linkedin, a plain GET
without cookies or login, every redirect checked again and a size limit.
Query strings are never logged or put in error messages because they can carry API keys
(Adzuna app_key).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Collection, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from jobengine.safety import SafetyError, assert_fetch_allowed, assert_page_fetch_allowed
from jobengine.settings import Settings, get_settings

log = logging.getLogger("jobengine.http")

# httpx and httpcore log every request URL, query string included, at INFO/DEBUG.
# The Adzuna key travels in the query string, so their logs are kept at WARNING and above.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)

TIMEOUT_SECONDS = 20
MAX_429_RETRIES = 3
# A short network hiccup (home Wi-Fi, a busy API) should not fail a whole resume build or
# sweep. Connection errors happen before the request reaches the server, so they are retried
# for every method; a read timeout or a 502/503/504 only for GET (a POST or PATCH may already
# have been applied, and repeating it could create a row twice).
NETWORK_WAITS = (2.0, 5.0)  # seconds before the 2nd and 3rd attempt
CONNECT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
GET_ERRORS = (httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError)
GET_RETRY_STATUS = (502, 503, 504)
READ_ONLY_POSTS = ("/query", "/search")  # Notion reads sent as POST
PAGE_TIMEOUT_SECONDS = 12
PAGE_MAX_BYTES = 3_000_000
PAGE_MAX_REDIRECTS = 5
PAGE_USER_AGENT = "Mozilla/5.0 (compatible; JobEngine/1.0; personal job search)"
PAGE_TYPES = ("text/html", "application/xhtml+xml", "text/plain")
FEED_TYPES = ("application/rss+xml", "application/xml", "text/xml", "application/atom+xml")

# Tests replace these with httpx.MockTransport and a no-op sleep.
_transport: httpx.BaseTransport | None = None
_sleep: Callable[[float], None] = time.sleep


class HttpError(Exception):
    """A request failed. The message has the method, host and path, never the query."""

    def __init__(self, message: str, status: int | None = None, host: str | None = None):
        super().__init__(message)
        self.status = status
        self.host = host  # the host that answered `status` (get_page), for blocked sites


def host_in(host: str, hosts: Collection[str]) -> bool:
    """True when host is one of `hosts` or a subdomain of one (www.pracuj.pl, pracuj.pl).
    An entry ending in ".*" is the site in every country: "glassdoor.*" is glassdoor.com,
    www.glassdoor.co.in and so on (16 Nov: a glassdoor.co.in link was opened)."""
    host = host.lower().rstrip(".")
    for h in hosts:
        if h.endswith(".*"):
            if f".{h[:-2]}." in f".{host}":
                return True
        elif host == h or host.endswith("." + h):
            return True
    return False


def set_transport(transport: httpx.BaseTransport | None) -> None:
    global _transport
    _transport = transport


def safe_url(url: str) -> str:
    """scheme://host/path without the query string, for logs and errors."""
    parts = urlsplit(url)
    path = parts.path
    if (parts.hostname or "").endswith("jooble.org") and path.startswith("/api/"):
        path = "/api/(key hidden)"  # the Jooble key is the last part of the path
    return f"{parts.scheme}://{parts.hostname}{path}"


# Waits for an HTTP 429 without Retry-After (16 Oct: three 1-second waits were too short for
# Prospeo's free plan).
RATE_LIMIT_WAITS = (2.0, 5.0, 15.0)
# A server may ask for a long Retry-After (22 Oct: one amazon.jobs read waited 6.5 minutes in
# the sweep). Longer than this, the request fails at once with HTTP 429 and the sweep moves on.
MAX_RETRY_AFTER = 60.0


def _retry_after(resp: httpx.Response, attempt: int = 0) -> float:
    fallback = RATE_LIMIT_WAITS[min(attempt, len(RATE_LIMIT_WAITS) - 1)]
    try:
        return max(0.0, float(resp.headers.get("Retry-After", fallback)))
    except ValueError:
        return fallback


# 17 Nov /fetch: about 30 Workday career sites answered HTTP 429 within seconds. Every
# company has its own address (lseg.wd3..., accenture.wd103...) but Workday counts them as
# one visitor, and 8 boards were read at a time, each retrying on its own (2, 5, 15 s), which
# kept the block going. Workday is now asked one request at a time, SLOW_GAP apart; a "too
# many requests" pauses every Workday request SLOW_COOL seconds once; when that does not help
# twice in a row, Workday is left for SLOW_CLOSE seconds (the rest of the /fetch).
# 19 Nov /fetch: the 10 min pause ended before the /fetch did (it takes about 20 min now),
# and job pages (get_page: the job-link lookup, the closed-job check) did not look at the
# pause at all: 32 more Workday pages were asked and refused. The pause is now an hour and
# covers every Workday request; a job page refused with HTTP 429 starts it too.
# LOG-08 (24 Nov): Workday still refused this PC on every /fetch, the next one too: requests
# are now 3 s apart (were 0.5 s) and a refusal leaves Workday alone for 6 hours (was 1);
# the sweep keeps that time in bot_state, so a restarted bot does not ask again
# (sweep/sources/ats.py WorkdayTurns).
SLOW_HOSTS = ("myworkdayjobs.com", "myworkdaysite.com")
SLOW_GAP = 3.0
SLOW_COOL = 30.0
SLOW_STRIKES = 2
SLOW_CLOSE = 6 * 3600.0
# P4 / F25-11 (4 Dec, DEV on Cloud Run): the first 429 left all 31 Workday sites for 6 hours.
# Now the site (tenant) that refused waits SLOW_CLOSE alone; only when SLOW_STRIKES different
# sites refuse in a row (no Workday answer in between) is all of Workday left alone, as before.
_clock: Callable[[], float] = time.monotonic


class _SlowGate:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self.next_ok = 0.0
        self.strikes = 0
        self.closed_until = 0.0
        self.tenants: dict[str, float] = {}  # host -> monotonic time it may be asked again
        self.refused: set[str] = set()  # sites refused in a row, since the last answer


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _shut(host: str) -> bool:
    """True when this Workday site, or all of Workday, is left alone now (lock held)."""
    now = _clock()
    return now < _slow.closed_until or now < _slow.tenants.get(host, 0.0)


def _refuse(host: str, why: str) -> None:
    """A Workday site refused (lock held): it waits alone; SLOW_STRIKES sites in a row: all."""
    _slow.tenants[host] = _clock() + SLOW_CLOSE
    _slow.refused.add(host)
    _slow.strikes = len(_slow.refused)
    if _slow.strikes >= SLOW_STRIKES:
        _slow.closed_until = _clock() + SLOW_CLOSE
        log.info("%s: %d Workday sites refused in a row: no Workday site is asked for "
                 "%.0f min", why, _slow.strikes, SLOW_CLOSE / 60)
    else:
        log.info("%s: %s is not asked for %.0f min (other Workday sites go on)", why, host,
                 SLOW_CLOSE / 60)


_slow = _SlowGate()


def _closed_message(where: str) -> str:
    return (f"{where} failed: HTTP 429 (Workday refused this machine a moment ago: not asked "
            "again for now)")


def _workday_page_turn(where: str, host: str = "") -> None:
    """A Workday job page waits for its turn like the job board requests, and is not asked
    at all while its site (or all of Workday) is left alone."""
    with _slow.lock:
        if _shut(host):
            raise HttpError(_closed_message(where), 429)
        wait = _slow.next_ok - _clock()
        if wait > 0:
            _sleep(wait)
        _slow.next_ok = _clock() + SLOW_GAP


def _workday_refused_page(host: str = "") -> None:
    with _slow.lock:
        if not _shut(host):
            _refuse(host, "Workday refused a job page (HTTP 429)")


def workday_pause_left() -> float:
    """Seconds Workday is still left alone (0 when it may be asked)."""
    with _slow.lock:
        return max(0.0, _slow.closed_until - _clock())


def pause_workday(seconds: float) -> None:
    """Leave Workday alone for `seconds` (a refusal remembered from an earlier run)."""
    if seconds <= 0:
        return
    with _slow.lock:
        _slow.closed_until = max(_slow.closed_until, _clock() + seconds)


def reset_slow_hosts() -> None:
    """Tests: forget earlier pauses."""
    with _slow.lock:
        _slow.reset()


def _error_detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return ""
    if not isinstance(body, dict):
        return ""
    if body.get("error") is True or body.get("error_code"):
        # Prospeo: {"error": true, "error_code": "NO_RESULTS", "filter_error": "..."} (16 Oct:
        # the bot showed only "True").
        parts = [body.get("error_code"), body.get("filter_error") or body.get("message")]
        return " ".join(str(p) for p in parts if p)[:300]
    error = body.get("error")
    if isinstance(error, dict) and error.get("message"):
        # Google: {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "..."}}
        return " ".join(str(p) for p in (error.get("status"), error.get("message")) if p)[:300]
    detail = body.get("message") or error or body.get("description") or ""
    errors = body.get("errors")
    if errors:  # Snov 422: which field was refused
        detail = f"{detail} {json.dumps(errors, ensure_ascii=False)}".strip()
    return str(detail)[:300]


# FETCH-40 A (28 Dec): two known Workable boards were refused with HTTP 429 after the bot had
# tried guessed names there for 39 companies, 8 at a time. These hosts get one request every so
# many seconds, whoever asks. After a 429 nothing is sent before the time the host asked for
# (Retry-After, at least POLITE_COOL: Workable also answers "0"), no request is repeated by
# itself, and `refused_since_run` tells the callers that only guess a name to stop for this
# /fetch.
POLITE_HOSTS = {"apply.workable.com": 1.2}
POLITE_COOL = 30.0


class _PoliteGate:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self.next_ok: dict[str, float] = {}
        self.closed_until: dict[str, float] = {}
        self.refused: set[str] = set()


_polite = _PoliteGate()


def _polite_turn(host: str, where: str) -> None:
    gap = POLITE_HOSTS.get(host)
    if gap is None:
        return
    with _polite.lock:
        if _clock() < _polite.closed_until.get(host, 0.0):
            raise HttpError(f"{where} failed: HTTP 429 ({host} asked to wait: not asked again "
                            "yet)", 429, host)
        wait = _polite.next_ok.get(host, 0.0) - _clock()
        if wait > 0:
            _sleep(wait)
        _polite.next_ok[host] = _clock() + gap


def _polite_refused(host: str, resp: httpx.Response) -> None:
    if host not in POLITE_HOSTS:
        return
    wait = max(POLITE_COOL, _asked_wait(resp))  # 28 Dec: Workable refused with Retry-After 0
    with _polite.lock:
        _polite.refused.add(host)
        _polite.closed_until[host] = max(_polite.closed_until.get(host, 0.0), _clock() + wait)
    log.info("%s answered HTTP 429: nothing is asked there for %.0f s", host, wait)


def _asked_wait(resp: httpx.Response) -> float:
    """Retry-After in seconds: a number, or a date."""
    value = resp.headers.get("Retry-After", "")
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        return max(0.0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds())
    except (TypeError, ValueError):
        return POLITE_COOL


def polite_pause_left(host: str) -> float:
    """Seconds before this host may be asked again after its HTTP 429 (0: now)."""
    with _polite.lock:
        return max(0.0, _polite.closed_until.get(host, 0.0) - _clock())


def refused_since_run(host: str) -> bool:
    """This host answered HTTP 429 since new_run (one /fetch)."""
    with _polite.lock:
        return host in _polite.refused


def new_run() -> None:
    """A /fetch starts: guessing is allowed again. A wait a host asked for still counts."""
    with _polite.lock:
        _polite.refused.clear()


def reset_polite_hosts() -> None:
    """Tests: forget earlier refusals."""
    with _polite.lock:
        _polite.reset()


def _send(
    method: str,
    url: str,
    *,
    params: Mapping[str, Any] | list[tuple[str, Any]] | None = None,
    headers: Mapping[str, str] | None = None,
    json: Any = None,
    s: Settings | None = None,
    data: Mapping[str, str] | None = None,
    timeout: float = TIMEOUT_SECONDS,
    retry_429: bool = True,
) -> tuple[str, httpx.Response]:
    """Send one request. HTTP 429 is retried up to MAX_429_RETRIES times (Retry-After);
    network hiccups up to twice (NETWORK_WAITS), see the comment on NETWORK_WAITS. Workday
    sites go one at a time (SLOW_HOSTS)."""
    s = s or get_settings()
    assert_fetch_allowed(url, s)
    if not host_in(urlsplit(url).hostname or "", SLOW_HOSTS):
        host = _host(url)
        if host in POLITE_HOSTS:
            _polite_turn(host, f"{method} {safe_url(url)}")
            retry_429 = False  # the caller decides, after the time the host asked for
        return _attempts(method, url, params, headers, json, data, timeout, slow=False,
                         retry_429=retry_429)
    with _slow.lock:
        where = f"{method} {safe_url(url)}"
        if _shut(_host(url)):
            raise HttpError(_closed_message(where), 429)
        wait = _slow.next_ok - _clock()
        if wait > 0:
            _sleep(wait)
        try:
            return _attempts(method, url, params, headers, json, data, timeout, slow=True)
        finally:
            _slow.next_ok = _clock() + SLOW_GAP


def _attempts(
    method: str,
    url: str,
    params: Mapping[str, Any] | list[tuple[str, Any]] | None,
    headers: Mapping[str, str] | None,
    json: Any,
    data: Mapping[str, str] | None,
    timeout: float,
    slow: bool,
    retry_429: bool = True,
) -> tuple[str, httpx.Response]:
    where = f"{method} {safe_url(url)}"
    # A Notion query or search is a POST that only reads (Phase 19 A-01, 3 Nov: one HTTP 502
    # on a query lost a starter answer): retried like a GET.
    reads = method == "GET" or (method == "POST" and urlsplit(url).path.rstrip("/").endswith(
        READ_ONLY_POSTS))
    network_tries = 0
    with httpx.Client(transport=_transport, timeout=timeout) as client:
        attempt = 0
        while attempt <= MAX_429_RETRIES:
            log.debug("%s", where)
            try:
                resp = client.request(method, url, params=params, headers=headers, json=json,
                                      data=data)
                resp.read()
            except httpx.HTTPError as exc:
                retryable = isinstance(exc, CONNECT_ERRORS) or (
                    (reads or _notion_same_again(method, url)) and isinstance(exc, GET_ERRORS))
                if retryable and network_tries < len(NETWORK_WAITS):
                    wait = NETWORK_WAITS[network_tries]
                    network_tries += 1
                    log.info("%s %s, retrying in %.0fs", where, type(exc).__name__, wait)
                    _sleep(wait)
                    continue
                raise HttpError(f"{where} failed: {type(exc).__name__}") from None
            if ((reads and resp.status_code in GET_RETRY_STATUS) or _notion_unavailable(
                    url, resp)) and network_tries < len(NETWORK_WAITS):
                wait = NETWORK_WAITS[network_tries]
                network_tries += 1
                log.info("%s HTTP %s, retrying in %.0fs", where, resp.status_code, wait)
                _sleep(wait)
                continue
            if resp.status_code == 429 and slow:
                if attempt == 0:
                    log.info("%s rate limited: every Workday site waits %.0fs", where,
                             SLOW_COOL)
                    _sleep(SLOW_COOL)
                    attempt += 1
                    continue
                _refuse(_host(url), f"{where} still refused after a {SLOW_COOL:.0f}s pause")
                raise HttpError(f"{where} failed: HTTP 429 (still rate limited after a "
                                f"{SLOW_COOL:.0f}s pause)", 429)
            if slow:  # a Workday answer: the run of refusals is over
                _slow.strikes = 0
                _slow.refused.clear()
            if resp.status_code == 429 and attempt < MAX_429_RETRIES and retry_429:
                wait = _retry_after(resp, attempt)
                if wait > MAX_RETRY_AFTER:
                    raise HttpError(f"{where} failed: rate limited, asked to wait {wait:.0f}s",
                                    429)
                log.info("%s rate limited, retrying in %.1fs", where, wait)
                _sleep(wait)
                attempt += 1
                continue
            if resp.status_code == 429:
                _polite_refused(_host(url), resp)
            if resp.status_code >= 400:
                detail = _error_detail(resp)
                message = f"{where} failed: HTTP {resp.status_code} {detail}".strip()
                raise HttpError(message, resp.status_code)
            return where, resp
    raise HttpError(f"{where} failed: still rate limited", 429)  # pragma: no cover


NOTION_HOST = "api.notion.com"


def _notion_same_again(method: str, url: str) -> bool:
    """F27-05 (7 Dec, Full test 2 B-02): "learning job boards failed: PATCH ... ReadTimeout".
    A Notion PATCH that sets a page's or a block's values gives the same result when sent
    twice, so a timeout is retried; appending blocks (/children) is not, it would add them
    twice."""
    parts = urlsplit(url)
    return (method == "PATCH" and (parts.hostname or "") == NOTION_HOST
            and not parts.path.rstrip("/").endswith("/children"))


def _notion_unavailable(url: str, resp: httpx.Response) -> bool:
    """F26-06 (7 Dec, Full test 1 B-07): "PATCH .../pages/... failed: HTTP 503 Public API
    service is temporarily unavailable" lost a saved page at the first try. Notion's 503
    with the code service_unavailable means it turned the request away without doing it, so
    a write is retried too (a 502 or 504 may come after the write was done: not retried)."""
    if resp.status_code != 503 or (urlsplit(url).hostname or "") != NOTION_HOST:
        return False
    try:
        code = resp.json().get("code")
    except ValueError:
        code = None
    return code == "service_unavailable" or "temporarily unavailable" in resp.text


def request_json(
    method: str,
    url: str,
    *,
    params: Mapping[str, Any] | list[tuple[str, Any]] | None = None,
    headers: Mapping[str, str] | None = None,
    json: Any = None,
    s: Settings | None = None,
    timeout: float = TIMEOUT_SECONDS,
    retry_429: bool = True,
) -> Any:
    """Send one request and return the decoded JSON body.

    HTTP 429 is retried up to MAX_429_RETRIES times, waiting for Retry-After, unless
    `retry_429` is False (freehire.me, your rule of 24 Dec: on 429 stop for this run).
    """
    where, resp = _send(method, url, params=params, headers=headers, json=json, s=s,
                        timeout=timeout, retry_429=retry_429)
    try:
        return resp.json()
    except ValueError:
        raise HttpError(f"{where} failed: response was not JSON") from None


def get_text(
    url: str,
    params: Mapping[str, Any] | list[tuple[str, Any]] | None = None,
    headers: Mapping[str, str] | None = None,
    s: Settings | None = None,
) -> str:
    """GET a page (HTML or text) and return its body."""
    return _send("GET", url, params=params, headers=headers, s=s)[1].text


def get_file(url: str, s: Settings | None = None, max_redirects: int = 5) -> tuple[str, str, bytes]:
    """GET a public file (a published list: Excel, PDF, CSV or a web page) on an allowed
    host: (final url, content type, body). Redirects are followed, each one checked."""
    for _ in range(max_redirects + 1):
        _where, resp = _send("GET", url, s=s)
        if resp.is_redirect and resp.headers.get("location"):
            url = urljoin(url, resp.headers["location"])
            continue
        kind = resp.headers.get("content-type", "").split(";")[0].strip().lower()
        return url, kind, resp.content
    raise HttpError(f"GET {safe_url(url)} failed: more than {max_redirects} redirects")


# FETCH-25: job systems that give their page size only by a header. Traffit's public list gives
# 10 jobs without it, at most 100 with it.
API_HEADERS = {"traffit.com": {"X-Request-Page-Size": "100"}}


def api_headers(url: str) -> Mapping[str, str] | None:
    host = _host(url)
    return next((h for site, h in API_HEADERS.items() if host_in(host, (site,))), None)


def get_json(
    url: str,
    params: Mapping[str, Any] | list[tuple[str, Any]] | None = None,
    headers: Mapping[str, str] | None = None,
    s: Settings | None = None,
) -> Any:
    return request_json("GET", url, params=params, headers=headers or api_headers(url), s=s)


def post_json(
    url: str,
    json: Any = None,
    params: Mapping[str, Any] | list[tuple[str, Any]] | None = None,
    headers: Mapping[str, str] | None = None,
    s: Settings | None = None,
    timeout: float = TIMEOUT_SECONDS,
) -> Any:
    return request_json("POST", url, params=params, headers=headers, json=json, s=s,
                        timeout=timeout)


def redirect_location(url: str, s: Settings | None = None) -> str | None:
    """Where a redirect link points, without opening that address (Google's grounding links
    in /update). None when the answer is not a redirect."""
    where, resp = _send("GET", url, s=s)
    if resp.status_code not in (301, 302, 303, 307, 308):
        log.info("%s: no redirect (HTTP %s)", where, resp.status_code)
        return None
    target = resp.headers.get("location") or ""
    return urljoin(url, target) if target else None


def post_form(url: str, data: Mapping[str, str], s: Settings | None = None) -> Any:
    """POST a form (application/x-www-form-urlencoded) and return the JSON answer: the
    Google OAuth token exchange (gmail_renew.py)."""
    where, resp = _send("POST", url, data=data, s=s)
    try:
        return resp.json()
    except ValueError:
        raise HttpError(f"{where} failed: response was not JSON") from None


def patch_json(
    url: str,
    json: Any = None,
    headers: Mapping[str, str] | None = None,
    s: Settings | None = None,
) -> Any:
    return request_json("PATCH", url, headers=headers, json=json, s=s)


def get_page(
    url: str, s: Settings | None = None, max_bytes: int = PAGE_MAX_BYTES, *,
    accept_json: bool = False, json_body: Any = None, accept_feed: bool = False,
    blocked: Collection[str] = (), timeout: float = PAGE_TIMEOUT_SECONDS,
) -> tuple[str, str]:
    """Read one public job page: (final URL, text). Plain GET, no cookies, no login.

    Redirects are followed by hand (at most PAGE_MAX_REDIRECTS) so every hop is checked by
    safety.assert_page_fetch_allowed. Bodies over max_bytes and non HTML answers fail.
    Raises HttpError, never SafetyError (a refused hop is just a page that cannot be read).
    `accept_json`: a JSON answer is read too (a job board's public search). `json_body`: the
    request is a POST with that JSON (a public search form); a redirect is then a GET.
    `accept_feed`: an RSS or XML answer is read too (a career site's job feed).
    `blocked`: sites that refuse the bot (sweep.fulltext.blocked_hosts); a link or redirect to
    one is not followed, so a tracking link in an alert stops before the blocked site.
    `timeout`: seconds per request (/add waits longer: you are waiting for that one page).
    """
    s = s or get_settings()
    types = (*PAGE_TYPES, "application/json") if accept_json else PAGE_TYPES
    if accept_feed:
        types = (*types, *FEED_TYPES)
    accept = "application/json,text/html" if accept_json else "text/html,application/xhtml+xml"
    if accept_feed:
        # SuccessFactors answers HTTP 406 to a feed request that only accepts web pages.
        accept = "application/rss+xml,application/xml;q=0.9,text/xml;q=0.9,*/*;q=0.8"
    headers = {"User-Agent": PAGE_USER_AGENT, "Accept": accept}
    method = "GET" if json_body is None else "POST"
    with httpx.Client(transport=_transport, timeout=timeout,
                      follow_redirects=False) as client:
        for _ in range(PAGE_MAX_REDIRECTS + 1):
            try:
                assert_page_fetch_allowed(url, s)
            except SafetyError as exc:
                raise HttpError(f"page not read: {exc}") from None
            host = (urlsplit(url).hostname or "").lower()
            if blocked and host_in(host, blocked):
                raise HttpError(f"page not read: {host} blocks the bot (alerts only)", 403, host)
            where = f"{method} {safe_url(url)}"
            workday = host_in(host, SLOW_HOSTS)
            if workday:
                _workday_page_turn(where, host)
            _polite_turn(host, where)
            client.cookies.clear()
            body_kw = {"json": json_body} if method == "POST" else {}
            try:
                with client.stream(method, url, headers=headers, **body_kw) as resp:
                    if resp.is_redirect:
                        location = resp.headers.get("location")
                        if not location:
                            raise HttpError(f"{where} failed: redirect without a location")
                        url = urljoin(url, location)
                        method = "GET"
                        continue
                    if resp.status_code >= 400:
                        if workday and resp.status_code == 429:
                            _workday_refused_page(host)
                        if resp.status_code == 429:
                            _polite_refused(host, resp)
                        raise HttpError(f"{where} failed: HTTP {resp.status_code}",
                                        resp.status_code, host)
                    kind = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                    if kind and kind not in types:
                        raise HttpError(f"{where} failed: not a web page ({kind})")
                    body = bytearray()
                    for chunk in resp.iter_bytes():
                        body.extend(chunk)
                        if len(body) > max_bytes:
                            raise HttpError(f"{where} failed: page larger than {max_bytes} bytes")
                    charset = resp.charset_encoding or "utf-8"
                    try:
                        return url, bytes(body).decode(charset, errors="replace")
                    except LookupError:  # an unknown charset name
                        return url, bytes(body).decode("utf-8", errors="replace")
            except httpx.HTTPError as exc:
                raise HttpError(f"{where} failed: {type(exc).__name__}") from None
    raise HttpError(f"GET {safe_url(url)} failed: more than {PAGE_MAX_REDIRECTS} redirects")
