"""The expected salary for one job, the same in the Apply pack, the autofill code, the quick
answers and the form bot (FEAT-04, 8 Dec; your rule of 29 Dec, APPLY-27 B).

1. The posting states a range: the MIDDLE of it. When that is below the country's visa minimum,
   you are asked first: the question stays open for you.
2. No range: the figure you typed in Notion Config for the job's country
   (apply.salary.<country>, for example apply.salary.netherlands = "EUR 65000 a year"), never
   below the visa minimum; without a figure the visa minimum itself.
3. Poland has no visa minimum: without a Config figure there is no amount, and the bot says so.

The minimum is in config/base.yaml apply_pack.countries.<name>.visa_min; FLOOR_MARGIN raises it
(1.0: the minimum as it is; 1.10 from 8 to 29 Dec).

Your saved /answer salary for a country still wins (apply/answers.saved_salary). No Glassdoor
check and no waiting for you: the autopilot applies with these rules. A form that asks per
month gets the monthly amount, one that asks per year the yearly one; a number field gets
only the number. Amounts are never written in chat or in this code: only in Notion Config.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

FLOOR_MARGIN = 1.0  # your rule of 29 Dec: the visa minimum itself (was plus 10%)
CONFIG_KEY = "apply.salary.{country}"
CURRENCIES = {"€": "EUR", "eur": "EUR", "euro": "EUR", "euros": "EUR", "zł": "PLN",
              "zl": "PLN", "pln": "PLN", "$": "USD", "usd": "USD", "£": "GBP", "gbp": "GBP"}
MONTH = re.compile(r"\b(month|monthly|mo|mth|miesi\w*|maand\w*)\b|/\s*m\b", re.I)
YEAR = re.compile(r"\b(year|yearly|yr|annual|annually|annum|p\.?a|rok\w*|jaar\w*)\b|/\s*y\b",
                  re.I)
HOUR = re.compile(r"\b(hour|hourly|hr|godz\w*|uur)\b|/\s*h\b", re.I)
# FETCH-01 (9 Dec): a B2B day rate ("1200 - 1680 PLN a day") is not a salary either.
DAY = re.compile(r"\b(day|daily|dzie\w*|dag)\b|/\s*d\b", re.I)
NUMBER = re.compile(r"(\d{1,3}(?:[   .,]\d{3})+|\d+(?:[.,]\d+)?)\s*([kK])?\b")
CURRENCY = re.compile(r"€|£|\$|zł|\b(?:eur|euro|euros|pln|zl|usd|gbp)\b", re.I)
# Without a word for the period: below this a month, from it a year (a Polish salary is
# given per month, "PLN 18 000 - 24 000").
SMALL_YEARLY = {"PLN": 60000}
SMALL_YEARLY_OTHER = 20000


@dataclass(frozen=True)
class Money:
    amount: float
    currency: str
    period: str  # "year" or "month"

    def per(self, period: str) -> Money:
        if period == self.period:
            return self
        factor = 12 if period == "year" else 1 / 12
        return Money(self.amount * factor, self.currency, period)

    def number(self) -> str:
        return str(int(round(self.amount)))

    def text(self) -> str:
        word = "a year" if self.period == "year" else "a month"
        return f"{self.currency} {round(self.amount):,} {word}"


@dataclass(frozen=True)
class Expected:
    money: Money
    how: str  # why this amount, for the Apply pack
    ask: bool = False  # the middle of the posted range is below the visa minimum: you decide


def _amount(raw: str, k: str | None) -> float:
    digits = re.sub(r"[   ]", "", raw)
    if re.fullmatch(r"\d{1,3}([.,]\d{3})+", digits):
        digits = re.sub(r"[.,]", "", digits)  # 60.000 or 60,000: thousands
    value = float(digits.replace(",", "."))
    return value * 1000 if k else value


def _currency(text: str) -> str | None:
    found = CURRENCY.search(text)
    return CURRENCIES.get(found.group(0).casefold()) if found else None


def _period(text: str, amount: float, currency: str | None = None) -> str | None:
    if HOUR.search(text) or DAY.search(text):
        return None  # an hourly or day rate is not a salary the forms ask for
    if MONTH.search(text):
        return "month"
    if YEAR.search(text):
        return "year"
    return "month" if amount < SMALL_YEARLY.get(currency or "", SMALL_YEARLY_OTHER) else "year"


def parse_range(text: Any) -> tuple[Money, Money] | None:
    """A posted range ("60000 - 80000 EUR (Adzuna)", "18 000 - 24 000 PLN per month",
    "€60K to €80K" with any dash between), or None when the text has no range with a currency."""
    value = str(text or "")
    numbers = [_amount(m.group(1), m.group(2)) for m in NUMBER.finditer(value)]
    numbers = [n for n in numbers if n >= 100]  # "(B2B)", years of experience
    currency = _currency(value)
    if len(numbers) < 2 or currency is None:
        return None
    low, high = min(numbers[:2]), max(numbers[:2])
    period = _period(value, high, currency)
    if period is None or low <= 0:
        return None
    return Money(low, currency, period), Money(high, currency, period)


def parse_money(text: Any) -> Money | None:
    """One amount with a currency ("EUR 65000 a year", "4 500 EUR monthly"), or None."""
    value = str(text or "")
    found = NUMBER.search(value)
    currency = _currency(value)
    if not found or currency is None:
        return None
    amount = _amount(found.group(1), found.group(2))
    period = _period(value, amount, currency)
    return Money(amount, currency, period) if period and amount > 0 else None


def visa_floor(s: Any, country: str | None) -> Money | None:
    """The country's visa minimum (base.yaml apply_pack.countries.<name>.visa_min)."""
    countries = (getattr(s, "apply_pack", None) or {}).get("countries") or {}
    entry = next((v for k, v in countries.items()
                  if k.casefold() == str(country or "").strip().casefold()), {}) or {}
    floor = entry.get("visa_min") or {}
    if not floor.get("amount"):
        return None
    return Money(float(floor["amount"]), str(floor.get("currency") or "EUR"),
                 str(floor.get("period") or "year"))


def config_figure(config: Any, country: str | None) -> Money | None:
    """Your figure for the country in Notion Config, or None when it is not there."""
    if config is None or not country:
        return None
    return parse_money(config.get(CONFIG_KEY.format(country=str(country).strip().lower())))


def missing_figure(config: Any, country: str | None, s: Any = None) -> bool:
    """True when the country has no Config figure and no visa minimum to use (FEAT-05 tells
    you)."""
    return config_figure(config, country) is None and visa_floor(s, country) is None


def _round_up(amount: float, step: int) -> float:
    return math.ceil(amount / step) * step


def least(s: Any, country: str | None, period: str = "") -> Money | None:
    """The lowest amount to name for the country: its visa minimum (with FLOOR_MARGIN)."""
    floor = visa_floor(s, country)
    if floor is None:
        return None
    floor = floor.per(period or floor.period)
    if FLOOR_MARGIN == 1:
        return floor
    step = 100 if floor.period == "month" else 1000
    return Money(_round_up(floor.amount * FLOOR_MARGIN, step), floor.currency, floor.period)


def expected(s: Any, config: Any, values: dict[str, Any]) -> Expected | None:
    """The amount for this job by the rules above, or None (nothing to name)."""
    country = values.get("Country")
    posted, figure = parse_range(values.get("Salary")), config_figure(config, country)
    if posted is not None:
        low, high = posted
        money = Money(round((low.amount + high.amount) / 2, -1), low.currency, low.period)
        floor = least(s, country, money.period)
        below = (floor is not None and floor.currency == money.currency
                 and money.amount < floor.amount)
        return Expected(money, f"the middle of the posted range ({low.currency} "
                        f"{round(low.amount):,} to {round(high.amount):,} a {low.period})", below)
    if figure is None:
        floor = least(s, country)
        return Expected(floor, f"the visa minimum for {country}") if floor else None
    how = f"your Notion Config figure for {country}"
    floor = least(s, country, figure.period)
    if floor is not None and floor.currency == figure.currency and figure.amount < floor.amount:
        return Expected(floor, f"{how}, raised to the visa minimum")
    return Expected(figure, how)


ASK = ("no answer yet: the middle of this job's salary range ({middle}) is below the visa minimum. "
       "You decide: /answer Expected salary ({country}) = <your amount>, or fill it yourself")
NO_FIGURE = ("no answer yet: {country} has no visa minimum, and your Config row "
             "apply.salary.{key} is empty. Type your figure there once")


def why_open(found: Expected | None, s: Any, country: str | None) -> str:
    """Why no amount is given for this job, "" when there is one."""
    if found is not None:
        return ASK.format(middle=found.money.text(), country=country) if found.ask else ""
    if country and visa_floor(s, country) is None:
        return NO_FIGURE.format(country=country, key=str(country).strip().lower())
    return ""


def fields(found: Expected | None, saved: str | None) -> dict[str, str]:
    """The salary answers for a form: the text, and per month or year and as a number for
    the form bot. Your saved /answer wins; with only a saved text that has no amount, just it."""
    if found is not None and found.ask:
        found = None
    money = parse_money(saved) if saved else (found.money if found else None)
    out: dict[str, str] = {}
    if saved:
        out["expected_salary"] = " ".join(saved.split())
    elif found is not None:
        out["expected_salary"] = found.money.text()
    if money is not None:
        for period in ("year", "month"):
            amount = money.per(period)
            out[f"expected_salary_{period}"] = amount.text()
            out[f"expected_salary_{period}_number"] = amount.number()
        out["expected_salary_currency"] = money.currency
    return out
