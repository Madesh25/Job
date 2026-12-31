"""Gates (spec section 5): evaluated in V16 order, the first one that fires skips the row."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from jobengine.reference import Reference, is_general
from jobengine.screen.models import Extraction, JobRow
from jobengine.sweep import fit
from jobengine.sweep.normalize import (
    OFFICE_WORDS,
    canon,
    canon_company,
    canon_title,
    senior_in_text,
)

MAX_YEARS = 4  # screening.max_years_required overrides it
SENIOR_TITLE = re.compile(r"\b(lead|principal|head of|staff|vp|vice president)\b")
SENIOR_WORD = re.compile(r"\b(senior|sr)\b")
SKIP_LANGUAGES = {
    "polish": "Polish required",
    "polski": "Polish required",
    "dutch": "Dutch required",
    "nederlands": "Dutch required",
}
APPLIED_STATUSES = frozenset(
    {"Applied", "Followed up", "Replied", "Screening", "Interview", "Offer", "Rejected"}
)


@dataclass(frozen=True)
class GateHit:
    gate: int
    reason: str  # a Job Opportunities "Skip reason" option
    detail: str
    gaps: tuple[str, ...] = ()


def _years_hit(years: int, limit: int) -> GateHit:
    reason = "Experience >5 yrs" if years > 5 else "Seniority"
    return GateHit(1, reason, f"{years} years required, your limit is {limit}")


def _stated_years(*values: int | None) -> int | None:
    found = [v for v in values if v is not None]
    return max(found) if found else None


def pre_gate(row: JobRow, jd_years: int | None, limit: int = MAX_YEARS,
             jd: str | None = None, remote_ok: bool = True) -> GateHit | None:
    """The checks that need no LLM: the title, the years in Notion or in the description
    text, and the language and contract checks the sweep uses (sweep/fit.py). A row that
    fails them is skipped without spending tokens."""
    title = canon(row.role)
    match = SENIOR_TITLE.search(title)
    if match:
        return GateHit(1, "Seniority", f"title says {match.group(1)}")
    years = _stated_years(row.years_required, jd_years)
    if years is not None and years > limit:
        return _years_hit(years, limit)
    if years is None and SENIOR_WORD.search(title):
        return GateHit(1, "Seniority", "Senior title and no years stated")
    if years is None and senior_in_text(jd):
        return GateHit(1, "Seniority", "the description calls the role senior, no years stated")
    if not remote_ok and (row.city or "") == "Remote":
        return GateHit(8, fit.skip_reason(fit.FULLY_REMOTE),
                       "remote job, you want office or hybrid")
    label = fit.cannot_take(row.country, jd, row.salary, row.role, remote_ok)
    if label:
        gate = (3 if label in (fit.B2B_ONLY, fit.FREELANCE_ONLY)
                else 1 if label == fit.GRADUATES
                else 7 if label in (fit.NO_SPONSORSHIP, fit.RESIDENTS)
                else 8 if label == fit.FULLY_REMOTE else 2)
        return GateHit(gate, fit.skip_reason(label), label)
    abroad = fit.onsite_abroad(jd, row.country, row.city)
    if abroad:  # SCREEN-02: the description places the on-site job in another country
        return GateHit(2, fit.skip_reason(fit.LOCATION),
                       f"on site in {abroad}, not {row.city or row.country}")
    return None


def pre_gate_no_jd(row: JobRow, limit: int = MAX_YEARS,
                   remote_ok: bool = True) -> GateHit | None:
    """The free checks a row without a description can already fail: the title, the years
    in Notion and a City of "Remote" (Phase 22 Q-15, 8 Nov: a Remote job waited for /jd
    instead of being skipped). Everything else waits for the description."""
    match = SENIOR_TITLE.search(canon(row.role))
    if match:
        return GateHit(1, "Seniority", f"title says {match.group(1)}")
    years = _stated_years(row.years_required, None)
    if years is not None and years > limit:
        return _years_hit(years, limit)
    if not remote_ok and (row.city or "") == "Remote":
        return GateHit(8, fit.skip_reason(fit.FULLY_REMOTE),
                       "remote job, you want office or hybrid")
    return None


def gate_seniority(row: JobRow, ext: Extraction, limit: int = MAX_YEARS) -> GateHit | None:
    match = SENIOR_TITLE.search(canon(row.role))
    if match:
        return GateHit(1, "Seniority", f"title says {match.group(1)}")
    years = _stated_years(row.years_required, ext.years)
    if years is not None and years > limit:
        return _years_hit(years, limit)
    # The AI's lead or principal reading only decides when the posting states no years:
    # "3+ years" and "lead technical projects" is a job in your range.
    flag = ext.seniority_title_flag.value
    if years is None and flag in ("lead", "principal"):
        return GateHit(1, "Seniority", f"description says {flag}")
    return None


# SCREEN-17 (23 Dec, CMT.AI in Dublin): "Flexible scheduling and work from home policy
# depending on role and responsibilities" (a benefit) skipped an office job as Fully remote.
# Gate 8 now needs a quote that says the job itself is remote.
REMOTE_JOB = re.compile(
    r"(?<!not )(?<!not a )\b(?:fully|completely|entirely|100 ?%?|full time)[ -]*remote\b"
    r"|\bremote[ -]only\b"
    r"|(?<!not )(?<!not a )\bremote (?:position|role|job|opportunity|contract|vacancy)\b"
    r"|\b(?:this|the) (?:role|position|job) is (?:a )?(?:fully )?remote\b"
    r"|\bwork(?:ing)? (?:fully )?remote(?:ly)? from anywhere\b"
    r"|^(?:(?:location|work mode|workplace|work type|work model) )?remote(?: \w+){0,3}$"
    r"|\b100 ?%? ?zdaln|\bw pe[lł]ni zdaln|\bvolledig (?:remote|op afstand)\b")
NOT_REMOTE = re.compile(r"\bnot (?:an? )?(?:fully |completely |100 )?remote\b")
# A remote option, a policy or a benefit is not a remote job: the job is judged.
REMOTE_OPTION = re.compile(
    r"\b(?:polic(?:y|ies)|flexib\w*|options?|optional|possib\w*|depend\w*|days? (?:a|per) "
    r"week|occasional\w*|partly|partial\w*|up to|benefits?|allowance|can work|may work)\b")


def gate_remote(ext: Extraction, remote_ok: bool = True) -> GateHit | None:
    """Phase 23 2-05 (8 Nov): the AI read "Remote" as the work mode from the description
    (quoted), but the row kept going (Inviso, Look4IT on Adzuna). A quote that also names
    hybrid or an office keeps the job. SCREEN-17 (23 Dec): so does a quote that does not say
    the job is remote, or names a policy, an option or a benefit; the quote is in the note."""
    if remote_ok or ext.work_mode.value != "Remote":
        return None
    said = " ".join(str(ext.work_mode.quote or "").split())
    quote = canon(said)
    if any(f" {word} " in f" {quote} " for word in OFFICE_WORDS):
        return None
    if REMOTE_OPTION.search(quote) or NOT_REMOTE.search(quote) or not REMOTE_JOB.search(quote):
        return None
    return GateHit(8, fit.skip_reason(fit.FULLY_REMOTE),
                   f'remote job ("{said[:100]}"), you want office or hybrid')


def gate_language(ext: Extraction) -> GateHit | None:
    for lang in ext.languages:
        if lang.level != "mandatory":
            continue
        reason = SKIP_LANGUAGES.get(canon(lang.language).split(" ")[0] if lang.language else "")
        if reason:
            return GateHit(2, reason, f"{lang.language} is mandatory")
    return None


def gate_b2b_only(row: JobRow, ext: Extraction) -> GateHit | None:
    if row.country == "Poland" and ext.contract_values == {"B2B"}:
        return GateHit(3, "B2B only", "only a B2B contract is offered")
    return None


def unbacked_tools(ext: Extraction, ref: Reference) -> list[str]:
    """Terms of mandatory tool requirements the screening table marks Gap (tiering.matrix_item:
    the reference data, your best skill of a kind, the certification and Kubernetes Operator
    rules). General phrases ("build tooling", "CI/CD pipelines") name no tool and never count.
    AI-MIX-08 (8 Dec): only ref.lookup was asked here, so the table said "Strong | major
    public cloud providers | AWS" while Gaps listed "public cloud providers"."""
    from jobengine.screen.tiering import matrix_item

    missing: list[str] = []
    for req in ext.mandatory_requirements:
        if req.kind != "tool":
            continue
        terms = [t for t in (req.terms or [req.text]) if not is_general(t)]
        if not terms:
            continue
        if matrix_item(req, ref, True).strength == "Gap":
            missing.extend(t for t in terms if t not in missing)
    return missing


def gate_tech(ext: Extraction, ref: Reference) -> GateHit | None:
    missing = unbacked_tools(ext, ref)
    if missing:
        return GateHit(4, "Tech mismatch", "not backed: " + ", ".join(missing), tuple(missing))
    return None


def gate_already_applied(row: JobRow, others: Iterable[JobRow]) -> GateHit | None:
    company, role = canon_company(row.company), canon_title(row.role)
    for other in others:
        if other.page_id == row.page_id or other.status not in APPLIED_STATUSES:
            continue
        same_key = bool(row.dedupe_key) and other.dedupe_key == row.dedupe_key
        same_job = canon_company(other.company) == company and canon_title(other.role) == role
        if same_key or same_job:
            return GateHit(5, "Already applied", f"status {other.status} on another row")
    return None


def real_expiry(row: JobRow, expires: date | None) -> date | None:
    """The expiry date, or None when it is on or before the day the job was posted or first
    found (SCREEN-14: "Published: 18.12.2026" read as the closing date of a job posted on
    19 Dec)."""
    if expires is None:
        return None
    posted = [d for d in (row.posted_date, row.first_seen) if isinstance(d, date)]
    return None if any(expires <= d for d in posted) else expires


def gate_expired(row: JobRow, ext: Extraction, today: date) -> GateHit | None:
    for expires in (real_expiry(row, ext.expires_date), real_expiry(row, row.expires)):
        if expires is not None and expires < today:
            return GateHit(6, "Expired", f"expired {expires.isoformat()}")
    return None


def run_gates(
    row: JobRow, ext: Extraction, ref: Reference, others: Iterable[JobRow], today: date,
    max_years: int = MAX_YEARS, tech_skips: bool = True, remote_ok: bool = True,
) -> GateHit | None:
    """The first gate that fires, in V16 order, or None when the row survives. With
    `tech_skips` False (screening.tech_mismatch_skips, your decision of 1 Oct) a required
    tool you do not have never skips the job: it is listed in Gaps for you to judge."""
    return (
        gate_seniority(row, ext, max_years)
        or gate_remote(ext, remote_ok)
        or gate_language(ext)
        or gate_b2b_only(row, ext)
        or (gate_tech(ext, ref) if tech_skips else None)
        or gate_already_applied(row, others)
        or gate_expired(row, ext, today)
    )
