"""FORM-RULES (your decision, 21 Dec 22:50 IST): how to answer each kind of form question is
written as rows of the Notion table "Form rules (read by the bot and the AI)". Minor form fixes
are a row there, not a PR.

Each row: the words a question uses ("Question words", any one matches; "Not when" words stop
it), what the bot does, where the value comes from ("Value from": a Config key such as
apply.notice_period, a profile key, your /answers, the job's country, fixed words in quotes),
plain instructions the AI also gets, and filters (field types, sites, countries). When two rows
match, the lower Order wins.

How a row is used:
- A row whose State is "In code today" describes what the code already does: the code keeps
  answering, the report names the row, and its instruction goes to the AI with the question.
- Any other row (New from testing, Waits for FORM-RULES code, Needs your value) decides the
  answer: Answer / Choose option from its "Value from", Answer No, Leave for you, Never touch,
  or AI with this instruction. Changing a row's State in Notion hands the question to the row.
- The hard rules of the code always win over a row: never Submit, dry runs never send, a
  question aimed at an AI is never answered, a consent only when it is mandatory, the resume
  only the approved one, never a skill you do not have.

The rows are read once per dry run; when Notion cannot be read, the built-in answers are used
and the report says "Form rules not read".
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger("jobengine.apply")

IN_CODE = "In code today"
# What the bot does: the actions a row may take over (the others stay with the code).
ANSWER, CHOOSE, NO, LEAVE, NEVER, AI, TICK, PRESS = (
    "Answer", "Choose option", "Answer No", "Leave for you", "Never touch",
    "AI with this instruction", "Tick", "Press button")
# Field kinds of form_bot.Field to the "Field types" options of the table.
KIND_TYPES = {"text": "Text", "email": "Text", "tel": "Text", "url": "Text",
              "textarea": "Text", "number": "Number", "select": "List", "combobox": "List",
              "radio": "List", "checkbox": "Checkbox", "date": "Date", "file": "Upload"}


@dataclass(frozen=True)
class Rule:
    name: str
    words: tuple[str, ...]
    not_when: tuple[str, ...] = ()
    action: str = ""
    value_from: str = ""
    instruction: str = ""
    field_types: tuple[str, ...] = ()
    sites: tuple[str, ...] = ()
    countries: tuple[str, ...] = ()
    order: float = 100.0
    state: str = ""

    @property
    def takes_over(self) -> bool:
        """A row that decides the answer (not one that describes the code)."""
        return self.state != IN_CODE


@dataclass
class Rules:
    """The Active rows, lowest Order first; `error` when Notion could not be read."""

    items: list[Rule] = field(default_factory=list)
    error: str = ""


def _norm(text: Any) -> str:
    return re.sub(r"[^a-z0-9+]+", " ", str(text or "").lower()).strip()


def _split(text: Any) -> tuple[str, ...]:
    return tuple(w for w in (_norm(p) for p in str(text or "").split(";")) if w)


def _list(value: Any) -> tuple[str, ...]:
    if isinstance(value, (list, tuple)):
        return tuple(str(v) for v in value if v)
    return (str(value),) if value else ()


def from_row(row: Mapping[str, Any]) -> Rule | None:
    """A Rule from a Notion row's plain values, or None (inactive, no name or no words)."""
    if not row.get("Active") or not row.get("Rule") or not row.get("Question words"):
        return None
    try:
        order = float(row.get("Order") if row.get("Order") is not None else 100)
    except (TypeError, ValueError):
        order = 100.0
    return Rule(name=" ".join(str(row["Rule"]).split()), words=_split(row["Question words"]),
                not_when=_split(row.get("Not when")),
                action=str(row.get("What the bot does") or ""),
                value_from=" ".join(str(row.get("Value from") or "").split()),
                instruction=" ".join(str(row.get("Instruction") or "").split()),
                field_types=_list(row.get("Field types")), sites=_list(row.get("Sites")),
                countries=_list(row.get("Countries")), order=order,
                state=str(row.get("State") or ""))


# 22 Dec: the bot could not read the table (HTTP 404): the table was made through your account
# and is not connected to the bot's Notion integration. The Error Log called it "Page gone".
NOT_CONNECTED = re.compile(r"\b404\b|object_not_found|could not find", re.I)
NOT_CONNECTED_NOTE = ("Form rules not read: the bot cannot see the Notion table (connect it to "
                      "the bot: the table's ... menu > Connections > the bot's integration): "
                      "built-in answers used")


def load(read_rows: Any) -> Rules | None:
    """The Active rules from `read_rows()` (a list of plain row dicts); None when this bot has
    no Form rules table; an error leaves the built-in answers in charge."""
    if read_rows is None:
        return None
    try:
        rows = list(read_rows())
    except Exception as exc:  # Notion down: the code's own answers are used
        log.warning("form rules not read: %s", exc)
        if NOT_CONNECTED.search(str(exc)):  # AUTO-MON-09: the 404 of 22 Dec
            return Rules(error=NOT_CONNECTED_NOTE)
        return Rules(error=f"Form rules not read ({str(exc)[:80]}): built-in answers used")
    items = [r for r in (from_row(row) for row in rows) if r is not None]
    return Rules(items=sorted(items, key=lambda r: (r.order, r.name)))


def _has(text: str, word: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", text) is not None


def field_type(kind: str, options: Sequence[str] = ()) -> str:
    """The table's field type of a form field ("Yes/No" for a list of only Yes and No)."""
    if kind in ("select", "radio", "combobox"):
        named = {_norm(o) for o in options if _norm(o) and not _norm(o).startswith("select")}
        if named and named <= {"yes", "no"}:
            return "Yes/No"
    return KIND_TYPES.get(kind, "Text")


def match(rules: Rules | None, label: str, kind: str = "text", options: Sequence[str] = (),
          site: str = "", country: str = "") -> Rule | None:
    """The first Active rule (by Order) whose words are in the label, none of its Not when
    words, and whose field types, sites and countries fit (empty or All: any)."""
    if not rules:
        return None
    text = _norm(label)
    ftype = field_type(kind, options)
    for rule in rules.items:
        if not any(_has(text, w) for w in rule.words):
            continue
        if any(_has(text, w) for w in rule.not_when):
            continue
        if rule.field_types and ftype not in rule.field_types and not (
                ftype == "Yes/No" and "List" in rule.field_types):
            continue
        if rule.sites and "All" not in rule.sites and site not in rule.sites:
            continue
        if rule.countries and "All" not in rule.countries and country not in rule.countries:
            continue
        return rule
    return None


CONFIG_KEY = re.compile(r"\b((?:apply|profile)\.[a-z_]+)\b")
QUOTED = re.compile(r"[\"\u201c]([^\"\u201d]+)[\"\u201d]")
DIAL = re.compile(r"^\s*\+(\d{1,3})")


def dial_code(phone: str) -> str:
    """The + prefix of a phone number as written ("+91 98765 43210": "+91"), or ""."""
    found = re.match(r"\s*\+(\d{1,3})(?=[\s().-]|$)", phone or "")
    return f"+{found.group(1)}" if found else ""


def dial_option(options: Sequence[str], phone: str) -> int | None:
    """The option of a dialling-code list that carries your own phone's code ("+91")."""
    digits = re.sub(r"[^\d+]", "", phone or "")
    if not digits.startswith("+"):
        return None
    code = dial_code(phone)  # APPLY-18: the code as written ("+91 98765 ..."), when it is
    if code:
        hits = [i for i, o in enumerate(options)
                if re.search(rf"\+\s?{code[1:]}(?!\d)", str(o))]
        if len(hits) == 1:
            return hits[0]
    for size in (3, 2, 1):
        code = digits[1:1 + size]
        hits = [i for i, o in enumerate(options)
                if re.search(rf"\+\s?{code}(?!\d)", str(o))]
        if len(hits) == 1:
            return hits[0]
    return None


def value_for(rule: Rule, label: str, values: Mapping[str, Any], config: Any = None,
              saved_answer: str | None = None) -> str | None:
    """The answer a row's "Value from" points to, or None (not set: the row leaves it)."""
    source = rule.value_from.lower()
    if not source:
        return None
    quoted = QUOTED.search(rule.value_from)
    if quoted:
        return quoted.group(1)
    if "/answers" in source and saved_answer:
        return saved_answer
    if "salary" in source:  # your saved salary for the job's country (FEAT-04)
        monthly = "month" in source
        key = "expected_salary_month" if monthly else "expected_salary_year"
        return str(values.get(key) or ("" if monthly else values.get("expected_salary"))
                   or "") or None
    if "job's country" in source or "jobs country" in source:
        return str(values.get("job_country") or "") or None
    if "cover letter" in source:
        return str(values.get("cover_letter") or "") or None
    for key in CONFIG_KEY.findall(rule.value_from):
        short = key.split(".", 1)[1]
        got = values.get(short) or values.get(key)
        if not got and config is not None:
            try:
                got = config.get(key)
            except Exception:  # a Config that cannot be read: the next key
                got = None
        if got:
            return " ".join(str(got).split())
    return None


def instruction_lines(rules: Rules | None, label: str, kind: str = "text",
                      options: Sequence[str] = (), site: str = "", country: str = "") -> str:
    """The matching row's instruction for the AI prompt, or ""."""
    rule = match(rules, label, kind, options, site, country)
    return f"{rule.name}: {rule.instruction}" if rule and rule.instruction else ""


def listing(rules: Rules | None) -> str:
    """/rules form: the Active rules, what each does and its state."""
    if rules is None:
        return "Form rules: this bot has no Form rules table."
    if rules.error:
        return rules.error + "."
    if not rules.items:
        return "Form rules: no Active row in the Notion table."
    lines = [f"Form rules (Notion, {len(rules.items)} active, lowest Order first):"]
    for r in rules.items:
        lines.append(f"{r.order:g}. {r.name}: {r.action or 'no action'}"
                     + ("" if r.takes_over else " (in code today)"))
    lines += ["", "/rules test <question words> shows which rule a question would match."]
    return "\n".join(lines)


def test_text(rules: Rules | None, words: str) -> str:
    """/rules test <words>: the rule a question with these words would match."""
    if rules is None:
        return "Form rules: this bot has no Form rules table."
    if rules.error:
        return rules.error + "."
    rule = match(rules, words, "text") or next(
        (m for kind in ("select", "number", "checkbox", "file", "date")
         if (m := match(rules, words, kind))), None)
    if rule is None:
        return f"No form rule matches \"{words}\": the built-in answers and the AI decide."
    who = "the code (in code today)" if not rule.takes_over else "this row"
    lines = [f"\"{words}\" matches: {rule.name} (Order {rule.order:g})",
             f"What the bot does: {rule.action or 'no action'}, decided by {who}"]
    if rule.value_from:
        lines.append(f"Value from: {rule.value_from}")
    if rule.instruction:
        lines.append(f"Instruction: {rule.instruction}")
    return "\n".join(lines)
