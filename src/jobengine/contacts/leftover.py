"""Leftover credits (your idea of 23 Oct, built in full 8 Dec): credits a provider gives each
month are lost when it renews, so on the last day before each account renews the bot spends
what is left.

Every account of Prospeo, Hunter and Tomba (the second accounts too; Apollo and Snov stay
out: their free plans have no API). In this order, as long as credits are left:

1. Your LinkedIn connections (contacts/connection_lookup.py): Prospeo fills the country and a
   verified work email, Hunter a work email at a Target Company.
2. Contacts at Target Companies with no open job yet: a domain search (Prospeo, Hunter,
   Tomba), written to Contacts without a job. The Contacts cache keeps them for
   contacts.cache_months (6), so they are ready when a job comes.
3. Email checks left (Hunter, Tomba): the Unverified Contacts emails are verified; a valid
   one becomes Verified, an invalid one gets a Notes line and is never mailed (Dead end).

Paid calls follow the usual rule (safety.paid_api_allowed: prod with DRY_RUN off). Each run
is one line per account in the evening report (REPORT_KEY).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from urllib.parse import quote

from jobengine import http
from jobengine.contacts import balance, cache
from jobengine.contacts import connection_lookup as lookup
from jobengine.contacts.classify import fill_slots, title_allowed
from jobengine.contacts.models import HIRING, PEER, RECRUITER, Candidate
from jobengine.contacts.providers import hunter, prospeo, tomba
from jobengine.contacts.providers.base import ProviderDeps
from jobengine.sweep.normalize import canon_company

log = logging.getLogger("jobengine.contacts")

PROVIDERS = ("prospeo", "hunter", "tomba")
SEARCH = {"prospeo": prospeo.search, "hunter": hunter.search, "tomba": tomba.search}
MAX_PEOPLE = 300  # per account per renewal: a safety net, not a limit you should meet
AHEAD_SLOTS = {PEER: 2, HIRING: 1, RECRUITER: 1}  # per company, as a job's mix
AHEAD_NOTE = "Found ahead with leftover credits (no job yet)"
OPEN_STATUSES = ("New", "Screened", "Approved", "Resume built", "Applied", "Interview")
HUNTER_VERIFIER = "https://api.hunter.io/v2/email-verifier"
TOMBA_VERIFIER = "https://api.tomba.io/v1/email-verifier/{email}"
REPORT_KEY = "contacts.leftover_report"  # bot_state: {"day": iso, "lines": [...]}
COUNTRY_OF_REGION = {"pl": "Poland", "nl": "Netherlands", "ie": "Ireland"}


@dataclass
class Spent:
    """What one account's leftover run did."""

    account: str
    left: int
    connections: int = 0
    ahead: int = 0  # contacts found at Target Companies without a job
    verified: int = 0
    invalid: int = 0
    credits: int = 0
    notes: list[str] = field(default_factory=list)

    def line(self) -> str:
        from jobengine.contacts.credits import account_label

        parts = [f"{self.connections} connection(s) filled" if self.connections else "",
                 f"{self.ahead} contact(s) found ahead at Target Companies" if self.ahead
                 else "", f"{self.verified} email(s) verified" if self.verified else "",
                 f"{self.invalid} invalid" if self.invalid else ""]
        done = ", ".join(p for p in parts if p) or "nothing left to use them on"
        text = (f"Leftover credits, {account_label(self.account)}: {self.left} left before "
                f"renewal, {self.credits} used: {done}.")
        return text + "".join(f" {note}" for note in self.notes[:2])


def account_balance(provider: str, settings: Any, request: Any, today: date,
                    renewal_day: Any = None) -> tuple[int | None, date | None]:
    """(credits left, the day they renew) of one account."""
    if provider == "prospeo":
        left, days = balance.prospeo_account(settings, request)
        return left, lookup.renewal_from_days(days, today)
    if provider == "hunter":
        left, reset = balance.hunter_account(settings, request)
        return left, (lookup.renewal_from_date(reset)
                      or lookup.renewal_from_day(renewal_day, today))
    left = balance.tomba_account(settings, request)
    return left, lookup.renewal_from_day(renewal_day or 1, today)


def ahead_companies(companies: Iterable[Any], job_rows: Iterable[dict[str, Any]],
                    contact_rows: list[tuple[str, dict[str, Any]]], today: date,
                    months: int) -> list[Any]:
    """Active Target Companies with an email domain, no open job and no usable contact."""
    open_jobs = {canon_company(v.get("Company")) for v in job_rows
                 if v.get("Status") in OPEN_STATUSES}
    out = []
    for company in companies:
        if not getattr(company, "active", True) or not getattr(company, "domain", None):
            continue
        if canon_company(company.name) in open_jobs:
            continue
        rows = cache.company_rows(contact_rows, company.name)
        if any(cache.usable(r, today, months) and cache.still_fits(r) for r in rows):
            continue
        out.append(company)
    return out


def country_of(company: Any) -> str:
    region = str(getattr(company, "region", "") or "").strip().lower()
    return COUNTRY_OF_REGION.get(region[:2], "Other")


def find_ahead(provider: str, settings: Any, request: Any, company: Any, seen: set[str],
               patterns: Any = None) -> tuple[list[tuple[Candidate, str, str]], int]:
    """(people chosen, credits used) at one Target Company."""
    country = country_of(company)
    pdeps = ProviderDeps(s=settings, request=request, search_titles={}, patterns=patterns)
    found = SEARCH[provider](company.name, str(company.domain), country, dict(AHEAD_SLOTS),
                             pdeps)
    if found.skipped_reason:
        raise http.HttpError(found.skipped_reason)
    chosen = fill_slots(found.candidates, dict(AHEAD_SLOTS), country, str(company.domain),
                        seen, patterns)
    return [c for c in chosen if title_allowed(c[0].title, c[1])], found.credits_used


def contact_props(candidate: Candidate, kind: str, note: str, company: Any,
                  today: date) -> dict[str, Any]:
    return {"Name": candidate.name, "Title": candidate.title, "Email": candidate.email,
            "Company": company.name, "Country": candidate.country or country_of(company),
            "Type": kind, "Source": candidate.source,
            "Status": "Verified" if candidate.provider_verified else "Unverified",
            "Date found": today, "Related jobs": [],
            "Notes": "; ".join(p for p in (AHEAD_NOTE, note) if p)}


def verify(provider: str, settings: Any, request: Any, email: str) -> str | None:
    """"valid", "invalid" or None (not sure: accept-all, unknown, webmail)."""
    if provider == "hunter":
        data = (request("GET", HUNTER_VERIFIER,
                        params={"email": email, "api_key": settings.hunter_api_key}) or {}
                ).get("data") or {}
        status = str(data.get("status") or data.get("result") or "").lower()
    else:
        data = (request("GET", TOMBA_VERIFIER.format(email=quote(email, safe="@")),
                        headers=tomba.headers(settings.tomba_api_key or "",
                                              settings.tomba_api_secret or "")) or {}
                ).get("data") or {}
        found = data.get("email") if isinstance(data.get("email"), dict) else data
        status = str(found.get("status") or found.get("result") or "").lower()
    if status in ("valid", "deliverable"):
        return "valid"
    if status in ("invalid", "undeliverable"):
        return "invalid"
    return None


def unverified(contact_rows: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, str]]:
    """(page id, email) of the Unverified contacts, newest first."""
    rows = [(pid, v) for pid, v in contact_rows
            if v.get("Status") == "Unverified" and v.get("Email")]
    rows.sort(key=lambda r: r[1].get("Date found") or date.min, reverse=True)
    return [(pid, str(v["Email"]).strip()) for pid, v in rows]


def spend(provider: str, account: str, settings: Any, request: Any, left: int, *,
          connections: Any, connection_rows: list[Any] | None, targets: list[Any],
          contacts: Any, job_rows: list[dict[str, Any]], today: date, months: int,
          pause: Callable[[], None] = lambda: None, patterns: Any = None) -> Spent:
    """Spend one account's `left` credits in the order above."""
    out = Spent(account, left)
    room = min(left, MAX_PEOPLE)
    # 1. Your LinkedIn connections.
    if connections is not None and connection_rows is not None and provider != "tomba":
        if provider == "prospeo":
            key = str(settings.prospeo_api_key)
            done = lookup.run(connections, lookup.prospeo_picks(connection_rows, targets, room),
                              lambda row: lookup.prospeo_lookup(row, request, key), pause=pause)
        else:
            key = str(settings.hunter_api_key)
            done = lookup.run(connections, lookup.hunter_picks(connection_rows, targets, room),
                              lambda pick: lookup.hunter_lookup(pick[0], pick[1], request, key))
        out.connections, out.credits = done.filled, done.credits
        out.notes += done.notes
        room -= done.credits
    # 2. Target Companies with no job yet.
    contact_rows = contacts.all_rows() if contacts is not None else []
    if room > 0 and contacts is not None:
        seen = {str(v.get("Email") or "").strip().lower() for _, v in contact_rows}
        for company in ahead_companies(targets, job_rows, contact_rows, today, months):
            if room <= 0:
                break
            try:
                chosen, used = find_ahead(provider, settings, request, company, seen, patterns)
            except http.HttpError as exc:
                out.notes.append(f"stopped at {company.name}: {exc}")
                break
            room -= max(1, used)
            out.credits += used
            for candidate, kind, note in chosen:
                contacts.create(contact_props(candidate, kind, note, company, today))
                out.ahead += 1
    # 3. Email checks (Hunter and Tomba).
    if room > 0 and contacts is not None and provider in ("hunter", "tomba"):
        for page_id, email in unverified(contacts.all_rows())[:room]:
            try:
                result = verify(provider, settings, request, email)
            except http.HttpError as exc:
                out.notes.append(f"email check stopped: {exc}")
                break
            out.credits += 1
            if result == "valid":
                contacts.update(page_id, {"Status": "Verified"})
                out.verified += 1
            elif result == "invalid":
                contacts.update(page_id, {"Status": "Dead end",
                                          "Notes": f"{provider.title()} says the address is "
                                                   "invalid (leftover email check)"})
                out.invalid += 1
    return out


def note_report(state: Any, today: date, lines: list[str]) -> None:
    """Keep today's lines for the evening report."""
    if state is None or not lines:
        return
    old = state.get(REPORT_KEY) or {}
    kept = list(old.get("lines") or []) if old.get("day") == today.isoformat() else []
    state.set(REPORT_KEY, {"day": today.isoformat(), "lines": [*kept, *lines]})


def report_lines(state: Any, today: date) -> list[str]:
    value = (state.get(REPORT_KEY) if state is not None else None) or {}
    return list(value.get("lines") or []) if value.get("day") == today.isoformat() else []
