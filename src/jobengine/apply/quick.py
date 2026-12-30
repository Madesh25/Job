"""Quick answers for a form you fill by hand (APPLY-24, 29 Dec, your ask): send one word
("address", "salary") and copy the answer with one tap. /copy shows all words as buttons.

The answers are the form bot's own: each word is asked as the question a form would ask, and
form_bot.plan answers it from your saved answers, your profile and Apply pack, and the Form
rules, in that order. So a form filled by hand and one filled by the bot say the same. No AI.
A word without an answer is never guessed: the bot shows how to save it once.

The message holds only the value, without the [DEV] label, so it can be pasted as it is.
Values are never logged.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from jobengine.apply import answers
from jobengine.apply.form_bot import Field, plan

COPY_MAX = 256  # Telegram's limit for a copy button; a longer text comes as a code block


@dataclass(frozen=True)
class Word:
    label: str  # the question a form asks, and the name on the button
    says: tuple[str, ...]  # what you may type
    by_country: bool = False


WORDS: dict[str, Word] = {
    "name": Word("Full name", ("name", "full name")),
    "first": Word("First name", ("first name", "firstname")),
    "last": Word("Last name", ("last name", "lastname", "surname")),
    "email": Word("Email", ("email", "e-mail", "mail")),
    "phone": Word("Phone number", ("phone", "mobile", "telephone", "phone number")),
    "address": Word("Address", ("address", "street")),
    "zip": Word("Postal code", ("zip", "zip code", "postcode", "postal code", "postal")),
    "city": Word("City", ("city", "town", "location")),
    "linkedin": Word("LinkedIn", ("linkedin",)),
    "github": Word("GitHub", ("github",)),
    "website": Word("Website", ("website", "portfolio")),
    "salary": Word("Expected salary", ("salary", "expected salary"), True),
    "current": Word("Current salary", ("current salary",)),
    "notice": Word("Notice period", ("notice", "notice period")),
    "start": Word("Earliest start date", ("start date", "earliest start")),
    "visa": Word("Visa and work permit", ("visa", "sponsorship", "permit", "work permit"), True),
    "experience": Word("Years of experience", ("experience", "years of experience")),
    "relocation": Word("Are you willing to relocate?", ("relocation", "relocate")),
    "english": Word("English level", ("english", "english level")),
    "education": Word("Field of study", ("education", "field of study")),
    "gender": Word("Gender", ("gender",)),
}
COUNTRIES = {"poland": "Poland", "pl": "Poland", "netherlands": "Netherlands",
             "the netherlands": "Netherlands", "nl": "Netherlands", "holland": "Netherlands",
             "ireland": "Ireland", "ie": "Ireland"}
SPONSOR = "Will you now or in the future require visa sponsorship?"
AUTHORISED = "Are you authorised to work here without sponsorship?"


@dataclass(frozen=True)
class Value:
    """One answer: `text` alone in a message, `copies` as (button label, text to copy)."""

    text: str
    copies: tuple[tuple[str, str], ...] = ()
    note: bool = False  # a line for you, nothing to copy


@dataclass(frozen=True)
class Source:
    """Where the answers come from, as for a dry run."""

    profile: Mapping[str, str]  # apply/autofill.fields
    saved: Sequence[Mapping[str, str]]  # the /answer list and the approved Answer bank rows
    facts: Mapping[str, str] = field(default_factory=dict)
    rules: Any = None
    permit: str = ""  # the country's work permit line


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.casefold()).split())


_SAID = {_norm(says): key for key, word in WORDS.items() for says in word.says}


def asked(text: str) -> tuple[str, str | None] | None:
    """("salary", "Poland") for "salary poland", "/Salary Poland" or "Salary (PL)"; None when
    the message is anything more than a quick word and a country."""
    words = _norm(text.lstrip("/").split("\n")[0]) if "\n" not in text.strip() else ""
    if not words or "://" in text or "=" in text or len(text) > 60:
        return None
    if words in _SAID:
        return _SAID[words], None
    for name, country in COUNTRIES.items():
        head = words.removesuffix(f" {name}")
        if head != words:
            key = _SAID.get(head.removesuffix(" in").removesuffix(" the"))
            if key and WORDS[key].by_country:
                return key, country
    return None


def _ask(label: str, source: Source) -> str | None:
    [found] = plan([Field("0", "text", label)], source.profile, source.saved, None, source.rules)
    return found.value if found.value and not found.note else None


def value(text: str, label: str = "Copy") -> Value:
    return Value(text, ((label, text),) if len(text) <= COPY_MAX else ())


def answer(key: str, source: Source) -> list[Value]:
    """The answers for a word; [] when nothing is saved for it."""
    if key == "salary":
        return _salary(source)
    if key == "visa":
        found = [(name, _ask(label, source)) for name, label in (
            ("Need sponsorship", SPONSOR), ("Authorised without it", AUTHORISED))]
        out = [value(text, f"{name}: {text}"[:60]) for name, text in found if text]
        return [*out, value(source.permit, "Work permit")] if source.permit else out
    text = _ask(WORDS[key].label, source)
    if text is None and key == "address":  # APPLY-27 C: nothing is guessed; what is known
        place = _ask(WORDS["city"].label, source)
        return [Value(missing(WORDS[key].label) + " City and country:", note=True),
                value(place, "City and country")] if place else []
    if text is None and key == "experience":
        text = source.facts.get("experience")
    return [value(text)] if text else []


def _salary(source: Source) -> list[Value]:
    """The amount as text, with a button per year and per month, and the digits only."""
    text = _ask(WORDS["salary"].label, source)
    if not text:  # APPLY-27 B: why there is no amount ("" is the usual "not saved")
        why = source.profile.get("expected_salary_open") or ""
        why = why.removeprefix("no answer yet: ")
        return [Value(why[:1].upper() + why[1:] + ".", note=True)] if why else []
    copies = [("Copy", text)]
    for period in ("year", "month"):
        amount = source.profile.get(f"expected_salary_{period}")
        digits = source.profile.get(f"expected_salary_{period}_number")
        if amount and digits:
            copies += [(f"Per {period}", amount), (f"Digits, {period}", digits)]
    if len(copies) > 1:
        copies = copies[1:]  # the same amount is on the buttons per year and per month
    return [Value(text, tuple(copies))]


# ------------------------------------------------------------------ your own saved answers


def ident(row: Mapping[str, str]) -> str:
    raw = f"{_norm(row.get('q') or '')}|{row.get('country') or ''}"
    return hashlib.sha1(raw.encode()).hexdigest()[:10]


def _words(text: str) -> set[str]:
    return {answers._SAME_WORDS.get(w, w) for w in _norm(text).split()}


def search(rows: Sequence[Mapping[str, str]], text: str) -> list[Mapping[str, str]]:
    """The saved answers whose question has every word of `text` ("driving licence"), each
    answer once."""
    want = _words(text)
    out: list[Mapping[str, str]] = []
    for row in rows:
        if want and want <= _words(row.get("q") or "") and row.get("a") and not any(
                r.get("a") == row["a"] and r.get("country") == row.get("country") for r in out):
            out.append(row)
    return out


def missing(name: str) -> str:
    return (f"I have no saved answer for \"{name}\", and I never guess one. Save it once: "
            f"/answer {name} = <your answer>. /copy shows all quick answers.")
