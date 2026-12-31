"""Adzuna search API (spec section 3.2). Poland and the Netherlands only.

Salaries are stored only when Adzuna does not mark them as predicted. Adzuna results carry
no currency field; each country endpoint reports salaries in that country's currency, which
config sweep.adzuna.currency lists.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from jobengine import http
from jobengine.settings import Settings
from jobengine.sweep.models import RawPosting, SourceResult

log = logging.getLogger("jobengine.sweep")

SOURCE = "adzuna"
BOARD = "Adzuna"
SEARCH_URL = "https://api.adzuna.com/v1/api/jobs/{cc}/search/{page}"

Getter = Callable[[str, Mapping[str, Any]], Any]


def _strip_tags(text: str | None) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text or "")).strip()


def _number(value: Any) -> str:
    return str(int(round(float(value))))


# FETCH-01 (9 Dec): Adzuna gives the posted figures without a period, so a B2B day rate
# "1200 - 1680 PLN" read as a monthly salary. The highest figure up to these limits is an
# hour, a day, a month; above them a year.
PERIOD_LIMITS = {"PLN": (500, 5000, 60000), "EUR": (150, 2000, 20000)}
PERIOD_LIMITS_OTHER = (150, 2000, 20000)


def period_word(high: float, currency: str) -> str:
    hour, day, month = PERIOD_LIMITS.get(currency.upper(), PERIOD_LIMITS_OTHER)
    if high <= hour:
        return "an hour"
    if high <= day:
        return "a day"
    return "a month" if high <= month else "a year"


def salary_text(result: Mapping[str, Any], currency: str) -> str | None:
    """"{min} - {max} {currency} {period} (Adzuna)", or None when predicted or missing."""
    if str(result.get("salary_is_predicted", "0")) == "1":
        return None
    low, high = result.get("salary_min"), result.get("salary_max")
    if low is None and high is None:
        return None
    if low is not None and high is not None and float(low) != float(high):
        amount = f"{_number(low)} - {_number(high)}"
    else:
        amount = _number(low if low is not None else high)
    top = max(float(v) for v in (low, high) if v is not None)
    return f"{amount} {currency} {period_word(top, currency)} (Adzuna)".replace("  ", " ")


def _posted(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def to_posting(result: Mapping[str, Any], currency: str) -> RawPosting:
    location = result.get("location") or {}
    description = _strip_tags(result.get("description"))
    return RawPosting(
        source=SOURCE,
        board=BOARD,
        title=_strip_tags(result.get("title")),
        company=((result.get("company") or {}).get("display_name") or "(unknown)").strip(),
        location_text=location.get("display_name") or "",
        location_area=tuple(location.get("area") or ()),
        url=result.get("redirect_url") or "",
        posting_id=str(result.get("id")),
        posted_date=_posted(result.get("created")),
        salary_text=salary_text(result, currency),
        description=description or None,
        description_is_snippet=True,
    )


def fetch(s: Settings, get: Getter | None = None) -> SourceResult:
    """Adzuna source. `get` is the fake; the default goes through jobengine.http."""
    cfg = s.sweep.get("adzuna") or {}
    result = SourceResult(name=SOURCE)
    if get is None:
        if not s.adzuna_app_id or not s.adzuna_app_key:
            result.skipped_reason = "adzuna skipped: ADZUNA_APP_ID or ADZUNA_APP_KEY missing"
            return result

        def get(url: str, params: Mapping[str, Any]) -> Any:
            return http.get_json(url, params=params, s=s)

    max_calls = int(cfg.get("max_calls_per_run", 6))
    countries = list(cfg.get("countries") or [])
    parts = []
    run = _Run()
    for cc, budget in zip(countries, split_budget(max_calls, len(countries)), strict=True):
        parts.append(_country(s, cfg, cc, budget, get, result, run))
    result.read_line = "Adzuna: " + ", ".join(p for p in parts if p) if any(parts) else ""
    if run.new_refused:
        log.warning("adzuna: the new searches were refused (%s), the search of before is used",
                    run.new_refused)
        result.read_line += f"; the new searches were refused ({run.new_refused})"
    if run.failed and not result.postings:
        problem = f"Adzuna gave no answer ({run.failed}): no Adzuna jobs in this run"
        if run.failed == LIMIT:
            problem = ("Adzuna's limit of calls is used up (HTTP 429): no Adzuna jobs in this run")
        log.warning("adzuna: %s", problem)
        result.problems.append(problem)
    elif run.failed:
        log.warning("adzuna: stopped early (%s)", run.failed)
    return result


# FETCH-49 (31 Dec, prod): all six runs read exactly 600 results, and 254 of them were the same
# job in another city. One search asked for "cloud", "platform" and so on anywhere in the advert,
# in Adzuna's own order. Now each word is asked for in the title, newest first, with one search in
# the whole text for the rare words. `title_only`, `sort_by` and `sort_dir` as Adzuna's API
# description has them. Adzuna's free plan gives 25 calls a minute, 250 a day, 1,000 a week and
# 2,500 a month, for DEV and prod together: the calls stay at 12 a run.
COUNTRY_NAMES = {"pl": "Poland", "nl": "Netherlands"}
LIMIT = "HTTP 429"


@dataclass
class _Run:
    """FETCH-51 (31 Dec, prod): the first live run of the new searches gave 0 jobs, twice, and no
    log line or report said why. The first refusal now switches to exactly the request that gave
    600 jobs before (`what_or` alone, no sorting), for the rest of the run."""

    new_refused: str = ""  # why the new searches are not used: "HTTP 400"
    failed: str = ""  # why Adzuna gave nothing (more): "HTTP 410", "no answer"


@dataclass
class _Search:
    param: str  # "title_only" or "what_or"
    words: str
    newest_first: bool = True  # False: the request of before FETCH-49, without any sorting
    page: int = 0  # the last page read
    read: int = 0
    count: int = 0  # Adzuna's own number of results
    done: bool = False

    @property
    def unread(self) -> int:
        return 0 if self.done else max(0, self.count - self.read)


def without_key(text: str, s: Settings) -> str:
    """An error text (the address in it has no query, but Adzuna's answer is quoted) without
    the app id and the key."""
    for secret in (s.adzuna_app_key, s.adzuna_app_id):
        if secret and len(str(secret)) > 3:
            text = text.replace(str(secret), "(hidden)")
    return text


def broad_search(cfg: Mapping[str, Any], cc: str) -> _Search:
    """The one search of before FETCH-49, as it was sent on 31 Dec 12:11 (600 results)."""
    local = str((cfg.get("what_or_local") or {}).get(cc) or "")
    return _Search("what_or", " ".join(w for w in (str(cfg.get("what_or") or ""), local) if w),
                   newest_first=False)


def searches_of(cfg: Mapping[str, Any], cc: str) -> list[_Search]:
    """The searches of a country, from sweep.adzuna.searches; without it the one broad search."""
    local = str((cfg.get("what_or_local") or {}).get(cc) or "")
    out = []
    for one in cfg.get("searches") or []:
        if one.get("title"):
            out.append(_Search("title_only", str(one["title"])))
        elif one.get("any"):  # 13 Nov (fetch idea 5): plus the country's own words
            out.append(_Search("what_or", " ".join(w for w in (str(one["any"]), local) if w)))
    return out or [broad_search(cfg, cc)]


def _country(s: Settings, cfg: Mapping[str, Any], cc: str, budget: int, get: Getter,
             result: SourceResult, run: _Run) -> str:
    """Page 1 of each search, then the rest of the calls where most is left. Returns "Poland 210
    of 480 read (limit of 6 calls)"."""
    per_page = int(cfg.get("results_per_page", 50))
    currency = (cfg.get("currency") or {}).get(cc, "")
    name = COUNTRY_NAMES.get(cc, cc)
    if run.failed:  # the same key: the second country gets the same answer
        return f"{name} not asked"
    searches = [broad_search(cfg, cc)] if run.new_refused else searches_of(cfg, cc)
    seen: set[str] = set()
    calls = 0
    while calls < budget:
        ahead = next((x for x in searches if x.page == 0 and not x.done), None) or max(
            (x for x in searches if x.unread), key=lambda x: x.unread, default=None)
        if ahead is None:
            titles = [x for x in searches if x.param == "title_only"]
            if titles and not any(x.read for x in titles):
                # The title searches gave nothing at all: the search of before, so that a
                # change at Adzuna never empties the /fetch.
                searches = [broad_search(cfg, cc)]
                continue
            break
        calls += 1
        params = {
            "app_id": s.adzuna_app_id or "",
            "app_key": s.adzuna_app_key or "",
            "results_per_page": per_page,
            "max_days_old": int(cfg.get("max_days_old", 3)),
            ahead.param: ahead.words,
            **({"sort_by": "date", "sort_dir": "down"} if ahead.newest_first else {}),
            "content-type": "application/json",
        }
        try:
            data = get(SEARCH_URL.format(cc=cc, page=ahead.page + 1), params)
        except http.HttpError as exc:
            why = f"HTTP {exc.status}" if exc.status else "no answer"
            said = without_key(str(exc), s)
            result.notes.append(f"adzuna {cc}: {said}")
            log.warning("adzuna %s %s=%r page %d: %s", cc, ahead.param, ahead.words,
                        ahead.page + 1, said)
            if ahead.newest_first and why != LIMIT:
                # Refused, whatever the number: once more with the request that worked before.
                run.new_refused = why
                searches = [broad_search(cfg, cc)]
                continue
            run.failed = why
            break
        results = data.get("results") or []
        ahead.page += 1
        ahead.read += len(results)
        ahead.count = max(int(data.get("count") or 0), ahead.read)
        ahead.done = len(results) < per_page
        if not data.get("count") and not ahead.done:
            ahead.count += 1  # no number given: a full page says that there may be more
        log.info("adzuna %s %s=%r page %d: %d of %s", cc, ahead.param, ahead.words, ahead.page,
                 len(results), data.get("count"))
        for item in results:
            posting = to_posting(item, currency)
            key = posting.posting_id if item.get("id") else f"no id, {len(seen)}"
            if key not in seen:  # "Cloud Platform Engineer" is in two searches
                seen.add(key)
                result.postings.append(posting)
    left = sum(x.unread for x in searches) + sum(1 for x in searches if x.page == 0 and not x.done)
    if left and calls >= budget:
        result.notes.append(f"adzuna {cc}: stopped at its limit of {budget} calls")
    if run.failed and not seen:
        return f"{name} no answer ({run.failed})"
    total = len(seen) + sum(x.unread for x in searches)
    return f"{name} {len(seen)} of about {total} read" + (
        f" (limit of {budget} calls)" if left and calls >= budget else "") if calls else ""


def split_budget(max_calls: int, countries: int) -> list[int]:
    """Share max_calls_per_run fairly between countries, so every country gets searched."""
    if countries <= 0:
        return []
    base, extra = divmod(max_calls, countries)
    return [base + (1 if i < extra else 0) for i in range(countries)]
