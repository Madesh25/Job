"""A warning before a key expires, a credit runs out or a bill is due (REMIND-01, 29 Dec, your
ask). The list is the Notion table "Bills and expiry dates"; a new service is a new row, no code.

Once a day (Config yaml `bills.daily`, on in prod only, so DEV and prod do not both mail you) and
at /bills check:

- where a service can be asked (DeepSeek, Hunter, Snov, Prospeo, Tomba, the Gmail tokens) its
  balance goes to "Balance now", with "Last checked" and "Status";
- Claude has no way to ask for the prepaid credit that is left (the documentation of 29 Dec: only
  past costs, with an admin key). Your last top-up, typed in "Balance now" ("20 USD, 5 Jan"), minus
  the cost this bot counts gives an estimate; a call Anthropic refuses for credit warns at once.
- date: 7 days before, 2 days before, on the day, then once a week while it is late;
- balance: when it is under "Warn below", and again when it is empty; a refused key: the same day;
- no date and no balance known: named once a month as "date missing".

All warnings of a day are one mail to you (alerts.owner_mail, also in dry run) and the same text
in Telegram, with "Paid / renewed" buttons that move the date one period on. The bot never pays.
No key, no address with a key in it and no answer of a service is shown: only the number and the
HTTP status.
"""

from __future__ import annotations

import calendar
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from jobengine import http

log = logging.getLogger("jobengine.track")

KEY = "bills"  # bot_state: {"day": iso day of the last check, "warned": {row: {what: day}},
#                            "claude": {"typed", "spent", "month", "seen"},
#                            "credit": the refusal of Anthropic that was told}
STAGES = (7, 2, 0)  # days before the date
LATE_EVERY = 7
OK, MISSING, SOON, OVER, UNUSED = ("OK", "Date missing", "Due soon", "Expired or empty",
                                   "Not used")
NUMBER = re.compile(r"-?\d+(?:[.,]\d+)?")
CURRENCY = re.compile(r"\b(USD|EUR|CNY|GBP|INR|PLN)\b|([$€])")
SIGNS = {"$": "USD", "€": "EUR"}


@dataclass
class Asked:
    """What a service answered: the text for "Balance now", the number in it, or a problem."""

    text: str = ""
    number: float | None = None
    refused: int | None = None  # the HTTP status when the key was refused


@dataclass
class Row:
    page_id: str
    values: dict[str, Any]
    asked: Asked | None = None

    @property
    def name(self) -> str:
        return " ".join(str(self.values.get("Service") or "a service").split())

    @property
    def date(self) -> date | None:
        value = self.values.get("Next date")
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        try:
            return date.fromisoformat(str(value)[:10]) if value else None
        except ValueError:
            return None


@dataclass
class Warning_:
    row: Row
    what: str
    mark: str  # the key kept in Bot State, so that it is said once


@dataclass
class Report:
    warnings: list[Warning_] = field(default_factory=list)
    missing: list[Row] = field(default_factory=list)
    text: str = ""


def number(text: Any) -> float | None:
    found = NUMBER.search(str(text or "").replace(",", ""))
    return float(found.group(0)) if found else None


def currency(text: Any) -> str | None:
    found = CURRENCY.search(str(text or "").upper())
    return (found.group(1) or SIGNS[found.group(2)]) if found else None


# ---------------------------------------------------------------------- asking a service


def deepseek(s: Any, get: Callable[..., Any] | None = None) -> Asked | None:
    from jobengine.llm import DEEPSEEK_BALANCE_URL

    if not s.deepseek_api_key:
        return None
    data = (get or http.get_json)(DEEPSEEK_BALANCE_URL, s=s, headers={
        "Authorization": f"Bearer {s.deepseek_api_key}"})
    infos = [i for i in (data or {}).get("balance_infos") or [] if isinstance(i, Mapping)]
    infos.sort(key=lambda i: i.get("currency") != "USD")
    if not infos:
        return None
    left = number(infos[0].get("total_balance"))
    return Asked(f"{left:.2f} {infos[0].get('currency') or 'USD'}", left) \
        if left is not None else None


def contact_credits(name: str, s: Any, config: Any,
                    request_for: Callable[[str], Any]) -> Asked | None:
    """The credits a contact finder has left, both accounts together."""
    from jobengine.contacts import balance
    from jobengine.contacts.finder import accounts, providers_off
    from jobengine.safety import paid_api_allowed

    if not paid_api_allowed(name, s):
        return None  # this bot asks the contact finders nothing, not even the free balance
    if name in providers_off(s, config):
        return Asked("off (Config contacts.providers_off)")
    _label, has_key, check = balance.CHECKS[name]
    texts, total = [], None
    for _account, settings in accounts(name, s):
        if has_key(settings):
            said = check(settings, request_for(name))
            texts.append(said)
            left = re.match(r"\s*(\d+(?:\.\d+)?)", said)
            if left:
                total = (total or 0) + float(left.group(1))
    return Asked("; ".join(texts), total) if texts else None


def gmail(s: Any, config: Any, today: date,
          failing: Callable[[Any], list[str]] | None = None) -> Asked:
    from jobengine import gmail_renew

    bad = (failing or gmail_renew.failing_tokens)(s)
    if bad:
        return Asked(f"not working: {', '.join(bad)}", refused=401)
    left = [days for _name, days in gmail_renew.token_left(s, config, today)]
    return Asked("working" + (f", {min(left)} days left" if left else ""))


def claude_left(state: Any, typed: str, today: date) -> Asked | None:
    """Your typed top-up minus the cost the bot counted since it first saw that text."""
    from jobengine.track import costs

    amount = number(typed)
    if amount is None or state is None:
        return None
    all_ = dict(state.get(KEY) or {})
    kept = dict(all_.get("claude") or {})
    month, now_spent = today.strftime("%Y-%m"), costs.provider_spent(state, today, "claude")
    if kept.get("typed") != typed:
        kept = {"typed": typed, "spent": 0.0, "month": month, "seen": now_spent}
    elif kept.get("month") != month:  # what last month cost after the last check, and this one
        rest = max(0.0, costs.last_month_spent(state, str(kept.get("month")), "claude")
                   - float(kept.get("seen") or 0))
        kept.update(spent=float(kept["spent"]) + rest + now_spent, month=month, seen=now_spent)
    else:
        kept.update(spent=float(kept["spent"]) + max(0.0, now_spent - float(kept["seen"])),
                    seen=now_spent)
    all_["claude"] = kept
    state.set(KEY, all_)
    left = max(0.0, amount - float(kept["spent"]))
    unit = currency(typed) or "USD"
    return Asked(f"about {left:.2f} {unit} left (your top-up minus the bot's own count; the "
                 "Claude Console has the exact number)", left)


FINDERS = ("hunter", "snov", "prospeo", "tomba")


def ask(row: Row, s: Any, config: Any, state: Any, today: date,
        request_for: Callable[[str], Any], get: Callable[..., Any] | None = None,
        failing: Callable[[Any], list[str]] | None = None) -> Asked | None:
    """What the row's service says now, None when it cannot be asked. Never raises."""
    name = row.name.casefold()
    try:
        if "deepseek" in name:
            return deepseek(s, get)
        if "gmail" in name:
            return gmail(s, config, today, failing)
        if "claude api" in name or "anthropic" in name:
            from jobengine.llm import CREDIT_KEY

            stamp = (state.get(CREDIT_KEY) if state is not None else None) or {}
            if stamp.get("at"):
                return Asked("refused by Anthropic", 0.0 if stamp.get("kind") != "key" else None,
                             None if stamp.get("kind") != "key" else 401)
            return claude_left(state, str(row.values.get("Balance now") or ""), today)
        finder = next((f for f in FINDERS if f in name), None)
        return contact_credits(finder, s, config, request_for) if finder else None
    except http.HttpError as exc:
        if exc.status in (401, 403):
            return Asked(f"the key was refused (HTTP {exc.status})", refused=exc.status)
        log.info("balance of %s not asked: HTTP %s", row.name, exc.status)
    except Exception as exc:  # one service never stops the others
        log.info("balance of %s not asked: %s", row.name, type(exc).__name__)
    return None


# ---------------------------------------------------------------------- the rules


def _due_marks(due: date, today: date, warned: Mapping[str, str]) -> str | None:
    """The date warning that is due now: "7", "2", "0" or "late", or None."""
    left = (due - today).days
    if left > STAGES[0]:
        return None
    if left < 0:
        last = max((d for k, d in warned.items() if k.startswith(f"{due}:late")
                    or k == f"{due}:0"), default="")
        if last and (today - date.fromisoformat(last)).days < LATE_EVERY:
            return None
        return f"{due}:late"
    stage = min(d for d in STAGES if left <= d)
    return None if f"{due}:{stage}" in warned else f"{due}:{stage}"


def day_text(due: date, today: date) -> str:
    left = (due - today).days
    when = f"{due.day} {due:%b %Y}"
    return (f"{when}, today" if left == 0 else f"{when}, tomorrow" if left == 1 else
            f"{when}, in {left} days" if left > 0 else f"{when}, {-left} day(s) late")


def _verb(row: Row) -> str:
    return "expires" if row.values.get("What it is") == "Key or token" else "is due"


def _new_credits(row: Row) -> bool:
    return row.values.get("What it is") == "Free plan credits"


def judge(row: Row, today: date, warned: dict[str, str]) -> tuple[str, list[Warning_]]:
    """(the Status, the warnings that are due today). `warned` forgets what is over."""
    asked, due = row.asked, row.date
    found: list[Warning_] = []
    status = OK
    limit = number(row.values.get("Warn below"))
    if asked is not None and asked.refused:
        status = OVER
        last = warned.get("refused")
        if not last or (today - date.fromisoformat(last)).days >= LATE_EVERY:
            found.append(Warning_(row, f"{asked.text}", "refused"))
    else:
        warned.pop("refused", None)
    left = asked.number if asked is not None else None
    if left is not None:
        unit, other = currency(asked.text if asked else ""), currency(row.values.get("Warn below"))
        same = unit is None or other is None or unit == other
        if left <= 0:
            status = OVER
            if "empty" not in warned:
                found.append(Warning_(row, "nothing is left", "empty"))
        elif limit is not None and same and left < limit:
            status = SOON
            if "low" not in warned:
                found.append(Warning_(row, f"{asked.text if asked else ''}: under your limit "
                                           f"({row.values.get('Warn below')})", "low"))
        else:
            warned.pop("low", None)
            warned.pop("empty", None)
    if due is not None and _new_credits(row):
        pass  # nothing to pay: the date only says when new credits come
    elif due is not None:
        for key in [k for k in warned if ":" in k and not k.startswith(str(due))]:
            warned.pop(key)  # an earlier date, paid meanwhile
        if f"{due}:paid" not in warned:
            days = (due - today).days
            status = OVER if days < 0 else SOON if days <= STAGES[0] and status == OK else status
            mark = _due_marks(due, today, warned)
            if mark is not None:
                found.append(Warning_(row, f"{_verb(row)} {day_text(due, today)}", mark))
    if due is None and (asked is None or not asked.text):
        status = MISSING
    return status, found


def next_date(due: date, repeats: str, today: date) -> date | None:
    """One period on, and on again until it is in the future; None for a one-time date."""
    months = {"Monthly": 1, "Yearly": 12}.get(repeats)
    if months is None:
        return None
    steps = 0
    new = due
    while new <= max(due, today):
        steps += months
        year, month = divmod(due.year * 12 + due.month - 1 + steps, 12)
        new = date(year, month + 1, min(due.day, calendar.monthrange(year, month + 1)[1]))
    return new


# ---------------------------------------------------------------------- one check


def rows_of(table: Any) -> list[Row]:
    rows = [Row(pid, dict(v)) for pid, v in table.page_rows()]
    return [r for r in rows if r.values.get("Service") and r.values.get("Status") != UNUSED]


def check(table: Any, s: Any, config: Any, state: Any, now: datetime,
          asker: Callable[[Row], Asked | None]) -> Report:
    """Ask every service, write the answers, and collect the warnings of the day."""
    today = now.date()
    saved = dict((state.get(KEY) if state is not None else None) or {})
    warned_all: dict[str, dict[str, str]] = {
        k: dict(v) for k, v in (saved.get("warned") or {}).items()}
    out = Report()
    for row in rows_of(table):
        row.asked = asker(row)
        warned = warned_all.setdefault(row.page_id, {})
        status, found = judge(row, today, warned)
        if status == MISSING:
            if warned.get("missing", "")[:7] != today.isoformat()[:7]:
                warned["missing"] = today.isoformat()
                out.missing.append(row)
        else:
            warned.pop("missing", None)
        for item in found:
            warned[item.mark] = today.isoformat()
        out.warnings += found
        props: dict[str, Any] = {"Status": status}
        if row.asked is not None and row.asked.text:
            props["Last checked"] = today
            if "claude" not in row.name.casefold():  # your typed top-up stays there
                props["Balance now"] = row.asked.text[:200]
        if _new_credits(row) and row.date is not None and row.date < today:
            moved = next_date(row.date, str(row.values.get("Repeats") or ""), today)
            props.update({"Next date": moved} if moved else {})
        if any(str(row.values.get(k) or "") != str(v) for k, v in props.items()):
            try:
                table.update(row.page_id, props)
            except Exception as exc:  # the warnings still go out
                log.warning("Bills and expiry dates: %s not updated: %s", row.name, exc)
    if state is not None:
        saved = dict(state.get(KEY) or {})  # claude_left wrote its part meanwhile
        state.set(KEY, {**saved, "day": today.isoformat(), "warned": warned_all,
                        "credit": _credit_stamp(state)})
    out.text = text(out)
    return out


def text(report: Report) -> str:
    if not report.warnings and not report.missing:
        return ""
    lines = []
    if report.warnings:
        lines.append("💳 Bills and expiry dates: this needs you")
        for item in report.warnings:
            values = item.row.values
            lines += ["", f"{item.row.name}: {item.what}."]
            if values.get("What stops without it"):
                lines.append(f"What stops: {values['What stops without it']}")
            if values.get("Pay or renew here"):
                lines.append(f"Pay or renew: {values['Pay or renew here']}")
    if report.missing:
        lines += ["", "Date missing (said once a month): "
                  + ", ".join(r.name for r in report.missing)
                  + ". Type the next date in the Notion table \"Bills and expiry dates\"."]
    return "\n".join(lines).strip()


def subject(report: Report) -> str:
    names = list(dict.fromkeys(w.row.name.split(" (")[0] for w in report.warnings))
    if not names:
        return "Job Engine: dates missing in your list of bills"
    more = f" and {len(names) - 3} more" if len(names) > 3 else ""
    return f"Job Engine: {', '.join(names[:3])}{more} needs you"


def buttons(report: Report) -> list[tuple[str, str]]:
    """Paid / renewed, for each warning about a date."""
    out = {}
    for item in report.warnings:
        due = item.row.date
        if due is not None and ":" in item.mark:
            short = item.row.page_id.replace("-", "")
            out[short] = (f"✅ Paid / renewed: {item.row.name.split(' (')[0]}"[:40],
                          f"bp:{short}:{due.isoformat()}")
    return list(out.values())


def paid(table: Any, state: Any, page: str, due: str, today: date) -> str:
    """The button: the next date moves one period on. A second tap changes nothing."""
    row = next((r for r in rows_of(table) if r.page_id.replace("-", "") == page), None)
    if row is None:
        return "That row is no longer in the table."
    if row.date is None or row.date.isoformat() != due:
        return (f"{row.name}: already done"
                + (f", the next date is {day_text(row.date, today)}." if row.date else "."))
    new = next_date(row.date, str(row.values.get("Repeats") or ""), today)
    if new is None:  # one time, or no fixed period: only no more warnings for this date
        saved = dict(state.get(KEY) or {})
        warned = {k: dict(v) for k, v in (saved.get("warned") or {}).items()}
        warned.setdefault(row.page_id, {})[f"{due}:paid"] = today.isoformat()
        state.set(KEY, {**saved, "warned": warned})
        table.update(row.page_id, {"Status": OK})
        return (f"✅ {row.name}: done. It does not repeat, so there are no more warnings for "
                "this date. Type a new date in the table when there is one.")
    table.update(row.page_id, {"Next date": new, "Status": OK})
    return f"✅ {row.name}: the next date is {day_text(new, today)}."


def listing(table: Any, today: date) -> str:
    """/bills: the whole list, the next due first."""
    rows = sorted(rows_of(table), key=lambda r: (r.date is None, r.date or today, r.name))
    if not rows:
        return "The table \"Bills and expiry dates\" has no rows."
    lines = ["💳 Bills and expiry dates"]
    for row in rows:
        due = day_text(row.date, today) if row.date else "no date"
        parts = [due, *([str(row.values["Balance now"])] if row.values.get("Balance now")
                        else [])]
        lines.append(f"- {row.name}: {'; '.join(parts)}")
    lines.append("\nDates are typed in the Notion table. /bills check asks the services now.")
    return "\n".join(lines)


# ---------------------------------------------------------------------- when


def due_now(s: Any, config: Any, state: Any, now: datetime) -> bool:
    """Once a day in the bot that has `bills.daily` (prod); at once when Anthropic refused a
    call for credit since the last check."""
    if not s.bills.get("daily") or state is None:
        return False
    saved = state.get(KEY) or {}
    return saved.get("day") != now.date().isoformat() or (
        bool(_credit_stamp(state)) and saved.get("credit") != _credit_stamp(state))


def _credit_stamp(state: Any) -> str:
    """When Anthropic last refused a call for credit or its key ("" when it works)."""
    from jobengine.llm import CREDIT_KEY

    return str(((state.get(CREDIT_KEY) if state is not None else None) or {}).get("at") or "")
