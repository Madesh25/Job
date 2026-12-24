"""LLM extraction (stage `score`): prompt, schema validation and the quote check.

Rule: every extracted value must carry a verbatim quote that is found in the job description
(whitespace-normalised, case-insensitive). A field whose quote is not found is dropped and
treated as "not stated". Nothing is inferred.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from pydantic import ValidationError

from jobengine.jdtrim import trim_jd
from jobengine.llm import DEFAULT_MODEL, LLMClient, LLMError, use_claude_once
from jobengine.screen.models import Extraction, Language, Quoted, Requirement

STAGE = "score"
MAX_DETAILS = 3
MAX_DETAIL_WORDS = 8
DETAIL_MIN_OVERLAP = 0.6
STOPWORDS = frozenset(
    "a an and are as at be by for from in into is it of on or our the their this to we with "
    "you your will using use".split()
)

log = logging.getLogger(__name__)

MAX_REQUIREMENTS = 10
# AI-MIX-05 (8 Dec): deepseek-v4-flash once kept no requirement of MongoDB's full
# description ("no requirements found"). A full description with fewer than
# tiering.MIN_REQUIREMENTS named requirements is asked again once with this note, then once
# on Haiku when the stage runs on another model.
REQUIREMENTS_AGAIN = (
    "\n\nThis is the full job description. List every requirement it states in "
    "mandatory_requirements or nice_to_have, each with a quote copied word for word from the "
    "text above.")
MAX_NICE = 6
MAX_OUTPUT_TOKENS = 1500

SYSTEM_PROMPT = """You extract facts from a job description for a job search assistant.
Return one compact JSON object (no indentation, no line breaks). Leave out every key whose
value is not stated in the description. Keys:

{"years_required_min":{"value":<integer>,"quote":<q>},
"seniority_title_flag":{"value":"lead"|"principal","quote":<q>},
"languages":[{"language":<string>,"level":"mandatory"|"preferred","quote":<q>}],
"contract_types":[{"value":"UoP"|"B2B"|"permanent"|"contract","quote":<q>}],
"mandatory_requirements":[<requirement>],
"nice_to_have":[<requirement>],
"sponsorship":{"value":"stated_yes"|"stated_no","quote":<q>},
"work_mode":{"value":"Remote"|"Hybrid"|"Office","quote":<q>},
"salary_text":{"value":<string>,"quote":<q>},
"expires":{"value":"YYYY-MM-DD","quote":<q>},
"agency_posting":{"value":true,"quote":<q>},
"specific_details":[<string>]}

<requirement> is {"terms":[<string>],"kind":<kind>,"quote":<q>} with <kind> one of
"tool", "practice", "education", "certification", "other".
<q> is a verbatim copy of the words in the description that state the value, at most
12 words. Copy the words exactly; never paraphrase inside a quote.

Rules:
- Extract only what is written. Never guess, never infer, never use outside knowledge.
- "preferred", "nice to have", "a plus", "an advantage" or "bonus" mean level "preferred" and
  belong in nice_to_have, never in mandatory_requirements.
- At most 10 mandatory_requirements and 6 nice_to_have, the most important first.
- "terms" are the concrete technology or skill names, for example ["Kubernetes"] or
  ["AWS", "Terraform"]. When a requirement names a kind of skill and gives examples
  ("scripting languages (e.g. Bash, Python)", "CI/CD tools such as Jenkins"), the terms are
  the examples: ["Bash", "Python"]. Kind "tool" is a named technology or product, never a general
  phrase like "build tooling" or "CI/CD pipelines".
- years_required_min is the minimum years of experience the candidate must have: when
  several requirements are stated ("5 years in IT, 2 years in a similar role"), the largest
  one (5); for a range ("3-5 years") its lower number (3). Ignore nice-to-have years.
- Salary, sponsorship and dates only when the description states them explicitly.
- expires is only a date the description calls a closing date, deadline, "apply by",
  "valid until", "expires" or "wazne do". A "Published", "Posted", "Opublikowano" or "Added"
  date is the day the job was posted, never expires.
- sponsorship: "stated_yes" only when visa sponsorship or relocation with a work permit is
  offered (relocation support alone, such as moving costs or a relocation package, is
  "not_mentioned"); "stated_no" when the description says there is no sponsorship, or that
  only EU or EEA nationals or citizens can apply (that rules out a candidate who needs a
  visa).
- agency_posting: only when the description says it is posted by a recruitment agency on
  behalf of a client.
- specific_details: up to 3 short phrases (at most 8 words each) about concrete work in this
  role that could follow "the part about" in a message, using the description's own words.
"""


def normalise(text: str | None) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip().casefold()


def quote_found(quote: str | None, jd: str) -> bool:
    q = normalise(quote)
    return bool(q) and q in normalise(jd)


def _content_words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9+#]+", text.casefold()) if w not in STOPWORDS]


def detail_ok(detail: str, jd: str) -> bool:
    words = _content_words(detail)
    if not words or len(detail.split()) > MAX_DETAIL_WORDS:
        return False
    jd_words = set(_content_words(jd))
    return sum(1 for w in words if w in jd_words) / len(words) >= DETAIL_MIN_OVERLAP


def user_prompt(title: str, company: str, country: str, jd: str) -> str:
    return (
        f"Job title: {title}\nCompany: {company}\nCountry: {country}\n\n"
        f"Job description:\n<<<\n{jd}\n>>>"
    )


def _quoted(raw: Any, jd: str, empty: Any, dropped: list[str], name: str) -> Quoted:
    try:
        item = Quoted.model_validate(raw) if isinstance(raw, dict) else Quoted(value=None)
    except ValidationError:
        item = Quoted(value=None)
    if item.value is False or item.value in (None, "", empty, "unknown", "not_mentioned",
                                             "none"):
        return Quoted(value=empty)
    if not quote_found(item.quote, jd):
        dropped.append(name)
        return Quoted(value=empty)
    return item


# A "stated_yes" quote must name a visa or a work permit (10 Nov, Phase 23 3-06: Swisscom's
# "Full relocation support" was read as sponsorship, so the job ranked as a sponsor).
VISA_WORDS = re.compile(r"visa|sponsor|work(?:ing)? permit|residence permit|permit to work|"
                        r"right to work|immigration|kennismigrant|highly skilled migrant|"
                        r"blue card|work authori[sz]ation|employment permit|critical skills",
                        re.I)


# SCREEN-02 (9 Dec, Air Apps): "open to support with relocation" became "Sponsorship
# stated". A relocation sponsorship or package is moving help, not a visa.
RELOCATION_ONLY = re.compile(r"relocation\s+(?:sponsor\w*|support\w*|packages?|assistance|"
                             r"bonus|budget|help)", re.I)


# SCREEN-14 (21 Dec, PSI Polska on JustJoin IT): "Published: 18.12.2026" was taken as the
# closing date and a live job was skipped as Expired. A posting date is never an expiry.
POSTED_WORDS = re.compile(r"\b(?:published|posted|opublikowan\w*|added|dodan\w*|"
                          r"date of publication|publication date)\b", re.I)
CLOSING_WORDS = re.compile(r"\b(?:clos\w*|deadline|apply by|apply before|valid until|"
                           r"expir\w*|until|wa[zż]n\w* do|end date|last day)\b", re.I)


def _expiry(item: Quoted, dropped: list[str]) -> Quoted:
    quote = str(item.quote or "")
    if item.value and POSTED_WORDS.search(quote) and not CLOSING_WORDS.search(quote):
        dropped.append("expires")
        return Quoted(value=None)
    return item


# SCREEN-14: a pasted JustJoin IT text kept its line breaks as "<br />", and two requirement
# lines were glued into one ("... preferably GCP<br />- experience with ...").
_BREAKS = re.compile(r"<br\s*/?>", re.I)


def plain_breaks(jd: str) -> str:
    return _BREAKS.sub("\n", jd or "")


def _sponsorship(item: Quoted, dropped: list[str]) -> Quoted:
    quote = RELOCATION_ONLY.sub(" ", str(item.quote or ""))
    if item.value == "stated_yes" and not VISA_WORDS.search(quote):
        dropped.append("sponsorship")
        return Quoted(value="not_mentioned")
    return item


# AI-MIX-07 (8 Dec, retest 2): a requirement's text is its quote, at most 12 words, and
# MongoDB's came out as "Kubernetes Operators or extending the", a gap cut mid-phrase in the
# Gaps column and /prep. The text now runs to the end of the phrase in the description.
CLAUSE_END = re.compile(r"[.;:!?\n\u2022]|\)")
MAX_TEXT_WORDS = 16
DANGLING = frozenset("a an the or and of to with for in on by as at from into using such like "
                     "including via within e.g. i.e.".split())


def phrase_text(quote: str, jd: str) -> str:
    """A quote that looks cut (it ends on "the", "or"... or inside a bracket), completed to
    the end of its phrase in the description (at most MAX_TEXT_WORDS words), without a
    dangling word at the end. A complete quote is kept as it is."""
    words = quote.split()
    if not words:
        return quote
    if words[-1].strip(",").lower() not in DANGLING and quote.count("(") <= quote.count(")"):
        return quote
    found = re.search(r"\s+".join(map(re.escape, words)), jd, re.I)
    if found:
        rest = jd[found.end():]
        stop = CLAUSE_END.search(rest)
        tail = rest[:stop.start() + (1 if stop and stop.group() == ")" else 0)] if stop \
            else rest
        words = [*words, *tail.split()]
    words = words[:MAX_TEXT_WORDS]
    while len(words) > 1 and words[-1].strip(",").lower() in DANGLING:
        words.pop()
    text = " ".join(words).rstrip(",")
    if text.count("(") > text.count(")"):  # cut inside brackets: drop the open bracket part
        text = text[:text.rfind("(")].rstrip(" ,")
    return text or quote


def _items(raw: Any, model: type, jd: str, dropped: list[str], name: str,
           limit: int | None = None) -> list:
    out = []
    for i, entry in enumerate(raw if isinstance(raw, list) else []):
        if isinstance(entry, dict) and entry.get("value") in ("unknown", None, "") \
                and "value" in entry:
            continue  # "not stated" written out as an item: nothing to keep or drop
        if model is Requirement and isinstance(entry, dict) and not entry.get("text"):
            quote = str(entry.get("quote") or "")
            entry = {**entry, "text": phrase_text(quote, jd) if quote
                     else ", ".join(entry.get("terms") or [])}
        try:
            item = model.model_validate(entry)
        except ValidationError:
            dropped.append(f"{name}[{i}] invalid")
            continue
        if not quote_found(getattr(item, "quote", None), jd):
            dropped.append(f"{name}[{i}]")
            continue
        out.append(item)
    return out[:limit] if limit is not None else out


def check_quotes(raw: dict[str, Any], jd: str) -> tuple[Extraction, list[str]]:
    """Validate the raw LLM JSON and drop every value whose quote is not in the text.
    Returns the checked extraction and the names of the dropped fields."""
    dropped: list[str] = []
    jd = plain_breaks(jd)
    years = _quoted(raw.get("years_required_min"), jd, None, dropped, "years_required_min")
    if years.value is not None:
        try:
            years = Quoted(value=int(years.value), quote=years.quote)
        except (TypeError, ValueError):
            dropped.append("years_required_min")
            years = Quoted(value=None)
    details = [
        d for d in (raw.get("specific_details") or [])[:MAX_DETAILS]
        if isinstance(d, str) and detail_ok(d, jd)
    ]
    extraction = Extraction(
        years_required_min=years,
        seniority_title_flag=_quoted(raw.get("seniority_title_flag"), jd, "none", dropped,
                                     "seniority_title_flag"),
        languages=_items(raw.get("languages"), Language, jd, dropped, "languages"),
        contract_types=_items(raw.get("contract_types"), Quoted, jd, dropped, "contract_types"),
        mandatory_requirements=_items(raw.get("mandatory_requirements"), Requirement, jd,
                                      dropped, "mandatory_requirements", MAX_REQUIREMENTS),
        nice_to_have=_items(raw.get("nice_to_have"), Requirement, jd, dropped, "nice_to_have",
                            MAX_NICE),
        sponsorship=_sponsorship(_quoted(raw.get("sponsorship"), jd, "not_mentioned", dropped,
                                         "sponsorship"), dropped),
        work_mode=_quoted(raw.get("work_mode"), jd, "unknown", dropped, "work_mode"),
        salary_text=_quoted(raw.get("salary_text"), jd, None, dropped, "salary_text"),
        expires=_expiry(_quoted(raw.get("expires"), jd, None, dropped, "expires"), dropped),
        agency_posting=_quoted(raw.get("agency_posting"), jd, None, dropped, "agency_posting"),
        specific_details=details,
    )
    # "preferred" languages never count as mandatory, whatever the model said.
    for lang in extraction.languages:
        if lang.level not in ("mandatory", "preferred"):
            lang.level = "preferred"
    return extraction, dropped


def extract(
    llm: LLMClient, *, title: str, company: str, country: str, jd: str, key: str | None = None,
    full: bool = False,
) -> tuple[Extraction, list[str]]:
    """One LLM call per job, then the quote check. The LLM gets only the job text: never
    contacts, emails or phone numbers. `full` (the whole description, not a snippet,
    AI-MIX-05): fewer than MIN_REQUIREMENTS named requirements are asked again once, then
    once on Haiku when the stage runs on another model; the answer naming the most wins."""
    from jobengine.screen.tiering import MIN_REQUIREMENTS, requirement_count

    def ask(note: str = "") -> tuple[Extraction, list[str]]:
        raw = llm.complete_json(
            STAGE, SYSTEM_PROMPT, request_text(title, company, country, jd) + note, key=key,
            max_tokens=MAX_OUTPUT_TOKENS,
        )
        return check_quotes(raw, jd)

    ext, dropped = ask()
    if not full or requirement_count(ext) >= MIN_REQUIREMENTS:
        return ext, dropped
    for attempt in ("again", "claude"):
        undo = use_claude_once(llm, STAGE) if attempt == "claude" else (lambda: None)
        if undo is None:
            break
        log.info("%s at %s: %d requirements kept (%s dropped), asking %s", title, company,
                 requirement_count(ext), len(dropped),
                 "again" if attempt == "again" else DEFAULT_MODEL)
        try:
            more, more_dropped = ask(REQUIREMENTS_AGAIN)
        except LLMError as exc:  # the first answer stands
            log.warning("requirements asked again for %s failed: %s", company, exc)
            break
        finally:
            undo()
        if requirement_count(more) > requirement_count(ext):
            ext, dropped = more, more_dropped
        if requirement_count(ext) >= MIN_REQUIREMENTS:
            break
    return ext, dropped


def request_text(title: str, company: str, country: str, jd: str) -> str:
    """The user prompt for one job (also sent in batches). The LLM reads the description
    without legal boilerplate (fewer input tokens); quotes are still checked against the full
    text, which contains every trimmed line."""
    return user_prompt(title, company, country, trim_jd(plain_breaks(jd)))
