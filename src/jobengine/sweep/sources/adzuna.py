"""Adzuna search API (spec section 3.2). Poland and the Netherlands only.

Salaries are stored only when Adzuna does not mark them as predicted. Adzuna results carry
no currency field; each country endpoint reports salaries in that country's currency, which
config sweep.adzuna.currency lists.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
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

    per_page = int(cfg.get("results_per_page", 50))
    max_calls = int(cfg.get("max_calls_per_run", 6))
    countries = list(cfg.get("countries") or [])
    for cc, budget in zip(countries, split_budget(max_calls, len(countries)), strict=True):
        currency = (cfg.get("currency") or {}).get(cc, "")
        page = 1
        more = True
        while more:
            if page > budget:
                result.notes.append(f"adzuna {cc}: stopped at its limit of {budget} calls")
                break
            params = {
                "app_id": s.adzuna_app_id or "",
                "app_key": s.adzuna_app_key or "",
                "results_per_page": per_page,
                "max_days_old": int(cfg.get("max_days_old", 3)),
                # 13 Nov (fetch idea 5): plus the country's own words (Polish "chmury")
                "what_or": " ".join(w for w in (cfg.get("what_or", ""),
                                                (cfg.get("what_or_local") or {}).get(cc, ""))
                                    if w),
                "content-type": "application/json",
            }
            try:
                data = get(SEARCH_URL.format(cc=cc, page=page), params)
            except http.HttpError as exc:
                result.notes.append(f"adzuna {cc}: {exc}")
                break
            results = data.get("results") or []
            log.info("adzuna %s page %d: %d postings", cc, page, len(results))
            result.postings.extend(to_posting(item, currency) for item in results)
            more = len(results) >= per_page
            page += 1
    return result


def split_budget(max_calls: int, countries: int) -> list[int]:
    """Share max_calls_per_run fairly between countries, so every country gets searched."""
    if countries <= 0:
        return []
    base, extra = divmod(max_calls, countries)
    return [base + (1 if i < extra else 0) for i in range(countries)]
