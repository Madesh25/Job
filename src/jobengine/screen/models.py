"""Data carried through screening."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from pydantic import BaseModel, Field

# ---------------------------------------------------------------- LLM extraction schema


class Quoted(BaseModel):
    value: Any = None
    quote: str | None = None


class Language(BaseModel):
    language: str
    level: str  # mandatory | preferred
    quote: str | None = None


class Requirement(BaseModel):
    text: str
    terms: list[str] = Field(default_factory=list)
    kind: str = "other"  # tool | practice | education | certification | other
    quote: str | None = None


class Extraction(BaseModel):
    """What the LLM found in the job description, after the quote check."""

    years_required_min: Quoted = Field(default_factory=Quoted)
    seniority_title_flag: Quoted = Field(default_factory=lambda: Quoted(value="none"))
    languages: list[Language] = Field(default_factory=list)
    contract_types: list[Quoted] = Field(default_factory=list)
    mandatory_requirements: list[Requirement] = Field(default_factory=list)
    nice_to_have: list[Requirement] = Field(default_factory=list)
    sponsorship: Quoted = Field(default_factory=lambda: Quoted(value="not_mentioned"))
    work_mode: Quoted = Field(default_factory=lambda: Quoted(value="unknown"))
    salary_text: Quoted = Field(default_factory=Quoted)
    expires: Quoted = Field(default_factory=Quoted)
    agency_posting: Quoted = Field(default_factory=Quoted)
    specific_details: list[str] = Field(default_factory=list)

    # Convenience accessors -------------------------------------------------

    @property
    def years(self) -> int | None:
        value = self.years_required_min.value
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    @property
    def sponsorship_value(self) -> str:
        return self.sponsorship.value or "not_mentioned"

    @property
    def contract_values(self) -> set[str]:
        return {str(c.value) for c in self.contract_types if c.value and c.value != "unknown"}

    @property
    def expires_date(self) -> date | None:
        try:
            return date.fromisoformat(str(self.expires.value)[:10]) if self.expires.value else None
        except ValueError:
            return None


# ---------------------------------------------------------------- screening results


@dataclass(frozen=True)
class MatrixItem:
    strength: str  # Strong | Transferable | Gap
    text: str
    backing: str | None
    mandatory: bool
    kind: str


@dataclass
class ScreenResult:
    page_id: str
    verdict: str  # Apply high | Apply normal | Apply low | Needs review | Skip | Unscreened
    skip_reason: str | None = None
    matrix: list[MatrixItem] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    tech_terms: list[str] = field(default_factory=list)
    visa_flags: list[str] = field(default_factory=list)
    bottom: bool = False
    notes: list[str] = field(default_factory=list)
    extraction: Extraction | None = None
    employer: str | None = None  # large | normal | weak
    description_kind: str = "none"  # full | snippet | none
    llm_used: bool = True  # False when a free check skipped the row before the LLM

    @property
    def counts(self) -> dict[str, int]:
        out = {"Strong": 0, "Transferable": 0, "Gap": 0}
        for item in self.matrix:
            out[item.strength] += 1
        return out


@dataclass
class ScreenSummary:
    screened: int = 0
    by_verdict: dict[str, int] = field(default_factory=dict)
    # None: this run did not look at rows without a description (/screen collect).
    waiting_for_jd: int | None = 0
    # LOG-03 (24 Nov): which jobs the waiting count covers ("found today"): /screen,
    # /screen week, /jd and /pending each counted their own set without saying so.
    waiting_scope: str = ""
    errors: list[str] = field(default_factory=list)
    results: list[ScreenResult] = field(default_factory=list)
    usage_line: str | None = None  # "AI used: ... about $0.01" (llm.Usage.line)

    def add(self, result: ScreenResult) -> None:
        self.results.append(result)
        if result.verdict == "Unscreened":
            return
        self.screened += 1
        self.by_verdict[result.verdict] = self.by_verdict.get(result.verdict, 0) + 1

    def text(self) -> str:
        v = self.by_verdict
        line = (
            f"Screening done: {self.screened} screened ({v.get('Apply high', 0)} high, "
            f"{v.get('Apply normal', 0)} normal, {v.get('Apply low', 0)} low, "
            f"{v.get('Needs review', 0)} needs review, {v.get('Skip', 0)} skipped)"
        )
        line += ("." if self.waiting_for_jd is None
                 else f", {self.waiting_for_jd} waiting for JD{self._scope()}.")
        free = sum(1 for r in self.results if not r.llm_used and r.verdict == "Skip")
        if free:
            # Phase 19 (3 Nov): "72 screened" read as over the limit of 50; the limit counts
            # only the jobs the AI screened.
            ai = sum(1 for r in self.results if r.llm_used and r.verdict != "Unscreened")
            line += (f" {free} skipped without the AI (free, not counted in the daily "
                     f"limit); {ai} screened by the AI.")
        extra = [self.usage_line] if self.usage_line else []
        return "\n".join([line, *extra, *self.errors])

    def _scope(self) -> str:
        return f" ({self.waiting_scope})" if self.waiting_scope else ""

    def short_text(self) -> str:
        """The /screen message for Telegram (23 Nov, your ask: short and easy to read; the
        full text with tokens and model goes to the Run Log row's page)."""
        lines = [f"Screening done: {self.screened} screened"]
        shown = [f"{self.by_verdict[v]} {v}" for v in VERDICT_ORDER if self.by_verdict.get(v)]
        if shown:
            lines.append("\u2705 " + " \u00b7 ".join(shown))
        if self.waiting_for_jd:
            lines.append(f"\u23F3 {self.waiting_for_jd} waiting for JD{self._scope()}: /jd")
        cost = re.search(r"about \$([\d.]+)", self.usage_line or "")
        if cost:
            lines.append(f"\U0001F4B0 AI about ${cost.group(1)}")
        for error in self.errors:
            older = _OLDER.match(error)
            lines.append(f"\u2139\uFE0F {older.group(1)} older jobs not screened: "
                         f"/screen {older.group(2)}" if older else f"\u26A0\uFE0F {error}")
        return "\n".join(lines)


VERDICT_ORDER = ("Apply high", "Apply normal", "Apply low", "Needs review", "Skip")
# runner._outside_note: "Only the jobs found today: 290 older Unscreened jobs not taken
# (/screen week or /screen all for those)."
_OLDER = re.compile(r"Only the jobs .*?: (\d+) older Unscreened jobs? not taken "
                    r"\(/screen (\w+)")


# ---------------------------------------------------------------- Job Opportunities row


@dataclass(frozen=True)
class JobRow:
    """The Job Opportunities properties screening reads."""

    page_id: str
    company: str
    role: str
    country: str | None = None
    city: str | None = None
    dedupe_key: str | None = None
    status: str | None = None
    screen_verdict: str | None = None
    years_required: int | None = None
    expires: date | None = None
    posted_date: date | None = None
    ghost_risk: str | None = None
    salary: str | None = None
    visa_flags: tuple[str, ...] = ()
    url: str | None = None
    board: str | None = None
    posting_ids: str | None = None
    sponsorship: str | None = None  # Stated yes | Stated no | Not mentioned
    contract_type: str | None = None
    gaps: str | None = None
    swept_date: date | None = None
    first_seen: date | None = None  # the day a /fetch first found it (Swept: the last time)
    contacts_to_find: int | None = None  # LOG-18: set by screening, yours to change


# ---------------------------------------------------------------- the Gaps column

GAP_SEPARATOR = "; "


def split_gaps(text: str | None) -> list[str]:
    """The gaps in a Gaps cell. Since 5 Oct they are separated by ";" because one gap can hold
    commas ("monitoring, logging, and observability"); older cells use ",". Each gap once."""
    raw = str(text or "")
    parts = _outside_brackets(raw, ";" if ";" in raw else ",")
    return join_list([p.strip() for p in parts if p.strip()])


def _outside_brackets(text: str, sep: str) -> list[str]:
    """F26-10: `text` split at `sep`, not inside brackets: "MongoDB (document database; not in
    the resume)" is one gap, the AI's comment kept whole so it can go."""
    parts, depth, start = [], 0, 0
    for i, ch in enumerate(text):
        depth += (ch == "(") - (ch == ")" and depth > 0)
        if ch == sep and depth == 0:
            parts.append(text[start:i])
            start = i + 1
    return [*parts, text[start:]]


# F25-03 (3 Dec, DEV bot): screening sometimes writes a requirement as the job phrased it:
# "Strong experience with Azure Cloud", "At least 4 years of experience in CI/CD", "Deep dive
# into Salesforce DX", or a field ("Engineering"). /gaps ranked those as skills.
_GAP_LEAD_IN = re.compile(
    r"^(?:deep\s+dive\s+into\s+|"
    r"(?:(?:strong|solid|deep|good|proven|extensive|excellent|hands-on|demonstrated)\s+)?"
    r"(?:(?:at\s+least|minimum(?:\s+of)?|min\.?|over)\s+)?"
    r"(?:\d+(?:\s*-\s*\d+)?\s*\+?\s*(?:years?|yrs?)\s+(?:of\s+)?)?"
    r"(?:(?:professional|working|hands-on|commercial|practical)\s+)?"
    r"(?:experience|knowledge|expertise|familiarity|proficiency|understanding)\s+"
    r"(?:with|in|of|on|using|across)\s+)", re.I)
FIELD_WORDS = frozenset({
    "engineering", "information technology", "computer science", "computer engineering",
    "it", "technology", "science", "mathematics", "a related field", "related field",
    "bachelor's degree", "master's degree", "degree",
    "devops", "platform engineering",  # P9: the field of every job you look at, not a gap
    # SCREEN-13 (21 Dec, Capgemini): the fields of a degree line ("a degree in Computer
    # Science, Software Engineering, Statistics or a related discipline") are not skills.
    "software engineering", "statistics", "physics", "applied mathematics", "math", "maths",
    "electrical engineering", "electronics", "information systems", "related discipline",
    "a related discipline", "related disciplines", "quantitative field", "stem",
})
MAX_GAP_WORDS = 5  # longer, after the lead-in is gone: a sentence, not a skill
# P9 / F25-13, F25-25 (4 Dec): more ways a requirement is phrased around its skill.
_MORE_LEAD_INS = re.compile(
    r"^(?:(?:strong|solid|good|deep|basic|working)\s+)?(?:command|knowledge|understanding|"
    r"grasp)\s+of\s+|^experience\s+(?:supporting|managing|building|designing|running|"
    r"working\s+with|coordinating)\s+|^(?:hands-on\s+)?(?:production\s+)?experience\s+"
    r"(?:with|in|of)\s+|^certifications?\s+(?:such\s+as|like|in)\s+|^ability\s+to\s+"
    r"|^expected(?:\s+skills)?\s*:?\s+",  # F27-05 (D-07): "Expected Linux Kubernetes CI/CD"
    re.I)
_TAILS = re.compile(r"(?:,\s*(?:including|such as|e\.g\.?|for example)\b.*$|"
                    r"\s+(?:implementation\s+)?experience$|\s+skills?$)", re.I)
_COMMENT = re.compile(r"\s*\(([^()]*)\)")
SOFT_SKILLS = re.compile(
    r"\b(?:communication|interpersonal|analytical|critical thinking|problem[- ]solving|"
    r"stakeholder|teamwork|team player|leadership|ownership|attitude|mindset|attention to "
    r"detail|presentation|organi[sz]ational|time management|self-motivated|proactive)\b", re.I)


# P24 / F25-25 leftovers (5 Dec): pieces that are not a skill, and words around one.
_FILLERS = frozenset({"similar", "others", "other", "etc", "and more", "the like",
                      "equivalent", "alike", "similar tools", "or similar"})
_QUALIFIER = re.compile(r"^(?:particularly|especially|ideally|preferably|mainly|primarily|"
                        r"notably|specifically|e\.g\.?|i\.e\.?)\s+", re.I)
_DUTY = re.compile(r"^(?:responsible|accountable|responsibility)\s+for\b|^(?:ensure|"
                   r"ensuring)\b", re.I)
_FIELD_END = frozenset({"tools", "solutions", "technologies", "practices", "concepts",
                        "principles", "processes", "systems", "platforms", "frameworks",
                        "testing", "reviews",  # SCREEN-11: "code reviews and testing"
                        # RESUME-12 (21 Dec, Volta): "multi-region production services"
                        "services", "environments", "workloads", "applications"})
# RESUME-12: "high-throughput" alone (a piece of "high-throughput, multi-region production
# services") describes a skill, it is none.
_ADJECTIVE = re.compile(r"^(?:high|low|large|small|multi|mission|highly|fault|real|cross|self|"
                        r"well|fast|hyper|ultra|long|short|full|near)-[a-z]+$"
                        r"|^(?:scalable|distributed|resilient|reliable|robust|performant|"
                        r"available|critical|secure|fast|efficient)$")
# F26-10 (7 Dec, Full test 1 B-08, F-03): what every engineering job asks for, naming no tool:
# /prep's Gaps listed "systems in production", "command line" and "modern programming language".
_GENERIC = re.compile(
    r"^(?:(?:a|an|any|another|other|one|at least one|modern|general[- ]purpose|high[- ]level|"
    r"object[- ]oriented)\s+)*(?:programming|scripting|coding|software)\s+languages?$"
    r"|^(?:the\s+)?command[- ]line(?:\s+tools?|\s+interfaces?)?$"
    r"|^(?:working\s+with\s+)?(?:systems|services|software|applications)\s+in\s+production$"
    r"|^production\s+(?:systems|environments?|workloads|services)$", re.I)
_ACRONYM_HEAD = re.compile(r"^(.+?\([A-Z][A-Za-z0-9&/-]{1,9}\))\s+(.+)$")


def _skill_piece(piece: str) -> str:
    """One piece of a requirement, its qualifiers and plural mark gone, and a named acronym
    kept without what follows it ("Privileged Access Management (PAM) environment" ->
    "Privileged Access Management (PAM)"; "... (AKS) and Kubernetes" keeps its tail)."""
    piece = _QUALIFIER.sub("", piece.strip(" .;:-"))
    piece = re.sub(r"^(?:a|an|the)\s+", "", piece, flags=re.I).replace("(s)", "")
    head = _ACRONYM_HEAD.match(piece)
    if head and not re.search(r"[A-Z0-9]", head.group(2)):
        piece = head.group(1)  # only lower-case general words follow the acronym
    return piece.strip(" .;:-")


# SCREEN-07 (14 Dec, Nasdaq): "Bachelor's degree in computer science, Engineering, or equivalent
# practical experience" was saved as a gap although you have an engineering degree. A degree
# is not a skill gap ("Scrum Master" is no degree).
EDUCATION = re.compile(r"\b(?:bachelor'?s?|master'?s\b|masters?\s+degree|b\.?\s?sc\b|m\.?\s?sc\b"
                       r"|ph\.?\s?d\b|degree|diploma|university|graduate\s+in"
                       # SCREEN-11 (16 Dec, Riot Games): "BS in Computer Science"
                       r"|(?:b\.?s|b\.?a|m\.?s|b\.?e|m\.?e)\.?\s+(?:in|of)\s)", re.I)


def is_education(text: str | None) -> bool:
    return bool(EDUCATION.search(str(text or "")))


# SCREEN-13 (21 Dec, Swisscom): "any other languages" is a fragment of a list, no skill.
_FRAGMENT = re.compile(r"^(?:any|other|similar|related|relevant|equivalent|comparable)\b"
                       r"(?:\s+[a-z]+){0,3}$")


def _not_a_skill(piece: str) -> bool:
    """A filler ("similar"), a duty ("responsible for monitoring"), a line every job asks for
    ("command line", F26-10), a degree (SCREEN-07), a fragment ("any other languages") or a
    field in plain words ("cloud compliance/auditing/monitoring tools")."""
    if piece.casefold() in _FILLERS or _DUTY.match(piece) or _GENERIC.match(piece) \
            or is_education(piece) or _FRAGMENT.match(piece) or _ADJECTIVE.match(piece):
        return True
    words = piece.split()
    return (len(words) > 1 and not re.search(r"[A-Z0-9]", piece)
            and words[-1].casefold() in _FIELD_END)


def _no_comment(text: str) -> str:
    """Brackets that hold a comment go ("Golang (modern programming language requirement;
    candidate has Python)"); short ones that name the tool stay ("Kubernetes (AKS)")."""
    def keep(m: re.Match[str]) -> str:
        inner = m.group(1)
        return m.group(0) if len(inner.split()) <= 3 and ";" not in inner else ""
    return _COMMENT.sub(keep, text)


_ACRONYM = re.compile(r"[A-Z0-9][A-Z0-9/+.#-]+")


def _named(text: str) -> bool:
    """A tool's name: a known one, or written with a capital, a digit or a slash after its
    first letter ("CI/CD", "SQL/Oracle", "Apache Kafka"); "audit" is a field word."""
    from jobengine.reference import TOOL_NAMES

    text = text.strip(" .;:-")
    return bool(text) and (text.casefold() in TOOL_NAMES
                           or bool(re.search(r"[A-Z0-9/]", text[1:])))


def _named_pair(piece: str) -> list[str]:
    """F27-09 (7 Dec, Full test 2): /gaps showed "Kubernetes and CI/CD" and "Apache Kafka and
    SQL/Oracle" as one skill each. Two tool names joined by "and" are two skills; "compliance
    and audit" stays one."""
    left, sep, right = piece.partition(" and ")
    if sep and " and " not in right and _named(left) and _named(right):
        return [left.strip(), right.strip()]
    return [piece]


def _tool_run(piece: str) -> list[str]:
    """Three or more tool names in a row with nothing between them ("Linux Kubernetes CI/CD"),
    each a known tool (reference.TOOL_NAMES) or an acronym; [] otherwise ("Azure DevOps")."""
    from jobengine.reference import TOOL_NAMES

    words = piece.split()
    if len(words) < 3 or piece.casefold() in TOOL_NAMES:
        return []
    if all(w.casefold() in TOOL_NAMES or _ACRONYM.fullmatch(w) for w in words):
        return words
    return []


# SCREEN-11 (16 Dec, /screen 10:31): Vattenfall's gaps ended "OneView is advantageous" and
# "IBM) is advantageous", HCLTech's "certification is preferred." A nice-to-have ending says
# how much the job wants it, not what it is.
_WANTED_TAIL = re.compile(
    r"\s*,?\s+(?:(?:is|are|would\s+be|will\s+be)\s+)?(?:(?:highly|strongly|very)\s+)?"
    r"(?:advantageous|preferred|desired|desirable|beneficial|a\s+plus|an\s+advantage|"
    r"an\s+asset|a\s+bonus|nice[\s-]to[\s-]have)\s*\.?$", re.I)
# "server hardware (Dell, HPE, IBM)": the list in the brackets names the skills.
_BRACKET_LIST = re.compile(r"^[^()]*\(([^()]*,[^()]*)\)$")


def _until_unmatched(text: str) -> str:
    """The text up to a closing bracket it never opened: an "e.g." list that was inside
    brackets ("ITSM frameworks (e.g. ServiceNow, ITIL)" gave "ServiceNow, ITIL)")."""
    depth = 0
    for i, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")":
            if not depth:
                return text[:i]
            depth -= 1
    return text


_BULLET = re.compile(r"^[\u2022\u00b7\u25aa\u25cf*\-\u2013]+\s*")


def requirement_skills(text: str | None, pairs: bool = False) -> list[str]:
    """P9: the skills a requirement names, short ("Istio or Linkerd" -> Istio, Linkerd;
    "Certifications such as AZ-400, AZ-104" -> AZ-400, AZ-104), or [] when it names none
    (a field, a soft skill, a sentence)."""
    raw = " ".join(str(text or "").split()).strip(" .;:-")
    raw = _BULLET.sub("", raw)  # SCREEN-13 (GlobalLogic): "\u2022 Crossplane"
    raw = _WANTED_TAIL.sub("", _no_comment(raw)).strip(" .;:-")
    if SOFT_SKILLS.search(raw):
        return []
    example = re.search(r"\b(?:such as|like|e\.g\.?|for example)\s+(.+)$", raw, re.I)
    if example and not raw.lower().startswith(("including", "such as")):
        raw = example.group(1)  # "Azure security solutions such as Sentinel, Defender" -> them
        raw = _until_unmatched(raw).strip(" .;:-")
    listed = _BRACKET_LIST.match(_GAP_LEAD_IN.sub("", raw).strip(" .;:-"))
    if listed:
        raw = listed.group(1)
    raw = _GAP_LEAD_IN.sub("", raw).strip(" .;:-")
    raw = _MORE_LEAD_INS.sub("", raw).strip(" .;:-")
    raw = _TAILS.sub("", raw).strip(" .;:-")
    if not raw:
        return []
    pieces = [p for p in re.split(r"\s*,\s*|\s+(?:and/or|or)\s+", raw) if p.strip()]
    if len(pieces) > 1 and any(len(p.split()) > 3 for p in pieces):
        pieces = [raw]  # a sentence with a comma in it, not a list of skills
    if pairs:  # F27-09: gap lists only; a card's Why line keeps "X and Y"
        pieces = [part for piece in pieces for part in _named_pair(piece)]
    out: list[str] = []
    for piece in pieces:
        piece = re.sub(r"^(?:and|or|&)\s+", "", piece.strip(" .;:-"), flags=re.I)
        piece = re.sub(r"^(?:strong|solid|good|basic|deep|advanced|proven)\s+", "", piece,
                       flags=re.I)
        piece = _skill_piece(piece)
        if _not_a_skill(piece):
            continue
        tools = _tool_run(piece)
        if tools:  # F27-05 (D-07): "Linux Kubernetes CI/CD" is three skills
            out.extend(t for t in tools if t.casefold() not in (o.casefold() for o in out))
            continue
        if (not piece or piece.casefold() in FIELD_WORDS or piece.casefold() in ("none", "n/a")
                or len(piece.split()) > MAX_GAP_WORDS):
            continue
        if len(piece.split()) > 1 and re.match(r"^[a-z]+ing\b", piece):
            continue  # "maintaining CI/CD pipelines at scale": an activity, not a skill
        if piece.casefold() not in (o.casefold() for o in out):
            out.append(piece)
    return out


def short_requirement(text: str | None) -> str:
    """The requirement for a card line: its skills, else the text without its lead-in
    ("Strong knowledge of Azure Kubernetes Service (AKS) and Kubernetes" -> "Azure
    Kubernetes Service (AKS) and Kubernetes")."""
    skills = requirement_skills(text)
    if skills:
        return ", ".join(skills)
    raw = _no_comment(" ".join(str(text or "").split()).strip(" .;:-"))
    raw = _MORE_LEAD_INS.sub("", _GAP_LEAD_IN.sub("", raw).strip(" .;:-")).strip(" .;:-")
    return _TAILS.sub("", raw).strip(" .;:-") or str(text or "")


def clean_gap(gap: str | None) -> str | None:
    """The skill a Gaps item names, or None when it names none (a field, a sentence). With
    several ("Istio or Linkerd"), the first; clean_gaps gives them all."""
    found = requirement_skills(gap)
    return found[0] if found else None


def plain_role(role: str | None, company: str | None = None) -> str:
    """P9 / F25-13: "Integration Systems Engineer (Security & Compliance) @ Lufthansa Systems
    Poland" -> without the " @ company" the card already shows."""
    text = str(role or "")
    head, at, tail = text.rpartition(" @ ")
    name, there = str(company or "").strip().casefold(), tail.strip().casefold()
    # F26-13 (B-05): "DevOps Engineer with Data @ Acaisoft Poland Sp. z o.o." for Acaisoft
    if at and head and (not company or there == name or len(tail.split()) <= 4
                        or (name and (there.startswith(name) or name.startswith(there)))):
        return head.strip()
    return text


# SCREEN-16 (21 Dec, Montrose): "AWS Management Console; AWS CLI; AWS SDK" were gaps while the
# card said "strong on AWS": a gap that starts with a strength's name is a part of it. Not when
# that first word is a general one ("Cloud Run" next to "cloud experience"), and not for a
# product of its own that only shares the vendor's name.
_GENERAL_LEAD = frozenset((
    "cloud", "data", "site", "software", "platform", "security", "network", "networking",
    "distributed", "infrastructure", "production", "service", "services", "system", "systems",
    "web", "api", "apis", "ci", "cd", "it", "big", "machine", "deep", "open", "event",
    "container", "containers", "release", "test", "testing", "monitoring", "incident"))
SEPARATE_PRODUCTS = frozenset((
    "azure devops", "google analytics", "google ads", "google workspace", "microsoft office",
    "microsoft 365", "aws marketplace"))


def _part_of_strength(skill: str, strengths: Sequence[str]) -> bool:
    words = skill.split()
    if len(words) < 2 or skill.casefold() in SEPARATE_PRODUCTS:
        return False
    lead = words[0].strip("()/,.")
    if len(lead) < 2 or lead.casefold() in _GENERAL_LEAD:
        return False
    named = re.compile(rf"(?<![\w-]){re.escape(lead)}(?![\w-])", re.I)
    return any(named.search(text) for text in strengths)


def clean_gaps(gaps: list[str], strong: Iterable[str] = ()) -> list[str]:
    """Every skill the Gaps items name, each once (P9), without one a requirement you match
    strongly names (`strong`, SCREEN-13: MLOps was a gap and "strong on ... MLOps"), nor a
    part of one (SCREEN-16: "AWS CLI" while strong on AWS)."""
    strengths = [str(t) for t in strong if t]
    out: list[str] = []
    for gap in gaps:
        for skill in requirement_skills(gap, pairs=True):
            if skill.casefold() in (o.casefold() for o in out):
                continue
            named = re.compile(rf"(?<![\w-]){re.escape(skill)}(?![\w-])", re.I)
            if any(named.search(text) for text in strengths):
                continue
            if _part_of_strength(skill, strengths):
                continue
            out.append(skill)
    return out


# Phase 9 P9-12, P9-15: a list such as "SLOs, SLIs, and Error Budgets" split at its commas
# left the gap "and Error Budgets".
_LEADING_JOIN = re.compile(r"^(?:and|or|&)\s+", re.I)


def join_list(gaps: list[str]) -> list[str]:
    seen: set[str] = set()
    out = []
    for gap in gaps:
        gap = _LEADING_JOIN.sub("", gap.strip())
        key = gap.casefold()
        if key and key not in seen:
            seen.add(key)
            out.append(gap)
    return out


def join_gaps(gaps: list[str]) -> str:
    """A Gaps cell: each gap once (5 Oct test P7 showed one twice), ";" between them."""
    return GAP_SEPARATOR.join(join_list(gaps))
