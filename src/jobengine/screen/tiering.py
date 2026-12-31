"""Survivors (spec section 6): evidence matrix, tier and rank."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from jobengine.reference import Backing, Reference, term_keys
from jobengine.screen import visa
from jobengine.screen.gates import unbacked_tools
from jobengine.screen.models import Extraction, JobRow, MatrixItem, Requirement
from jobengine.sweep import fit

TIERS = ("Needs review", "Apply low", "Apply normal", "Apply high")  # lowest first
LARGE_TIERS = frozenset({1, 2, 3, 4, 6})
SNIPPET_NOTE = "snippet only, paste the full JD with /jd"
# 20 Nov audit: Rabobank's "DevOps Engineer SaaS Security & Integration" was Apply high and
# four Netflix rows Apply low with no requirement found in their text (Google's copy, a team
# introduction only): no requirements meant no gaps, so the best tier. Fewer than
# MIN_REQUIREMENTS named (skills and requirements, requirement_count) is no evidence of a
# fit: you read it yourself.
MIN_REQUIREMENTS = 2
EARLY_CAREER_NOTE = "a programme for starters by its title, check first if you may apply"
SALARY_TOP_NOTE = "the whole posted salary is below the visa minimum: a candidate for Skip"
FEW_REQUIREMENTS_NOTE = "no requirements found in the description, read it yourself"
# Freshest first (28 Oct, your OK): the first applicants get the most replies, so a job
# posted today or in the FRESH_DAYS before ranks above an older one of the same tier.
FRESH_DAYS = 2
FRESH_BOOST = 3  # as much as stated sponsorship
WEEK_BOOST = 1  # posted 3 to 7 days ago


# AI-MIX-06 (8 Dec, MongoDB on DeepSeek): "Kubernetes certifications" was Strong from
# Kubernetes (AKS) experience. A certification requirement is backed only by a certification.
CERTIFICATION = re.compile(r"\bcertif|\bcertified\b|\bcertificate", re.I)
CERT_NAME = re.compile(r"\bcertif|\b(?:az|ai|dp|sc|pl|ms|md)-\d{3}\b|\bck(?:a|ad|s)\b|"
                       r"\bassociate\b|\bprofessional\b|\bpractitioner\b|\bspecialty\b", re.I)


# AI-MIX-08 (8 Dec, MongoDB on DeepSeek): "Kubernetes development experience for custom
# components" and "building Kubernetes Operators or extending the Kubernetes APIs" were
# Strong from Kubernetes (AKS). Running clusters is not building Operators (Haiku made both
# gaps): such a requirement is backed only by a skill or row that names that work.
K8S_WORDS = re.compile(r"\bkubernetes\b|\bk8s\b", re.I)
K8S_BUILD = re.compile(
    r"\boperators?\b|\bcontrollers?\b|\bcustom (?:resources?|components?|controllers?)\b|"
    r"\bcrds?\b|\binternals\b|\bkubernetes apis?\b|\bextending (?:the )?kubernetes\b|"
    r"\bclient-go\b|\bkubebuilder\b|\boperator sdk\b", re.I)


def is_k8s_building(req: Requirement) -> bool:
    text = " ".join([req.text or "", *req.terms])
    return bool(K8S_WORDS.search(text) and K8S_BUILD.search(text))


def is_certification(req: Requirement) -> bool:
    return req.kind == "certification" or bool(CERTIFICATION.search(req.text or ""))


# Programming languages: a Term Map adjacency ("scripting and automation" for Go) is never
# Strong for one (your row: "Never claim Go itself"). A platform row such as Amazon EKS ->
# "Kubernetes on AWS" stays Strong.
LANGUAGES = frozenset({"go", "golang", "java", "python", "ruby", "rust", "c", "c++", "c#",
                       "csharp", "javascript", "typescript", "scala", "kotlin", "groovy", "php",
                       "perl", "swift", "elixir", "haskell", "clojure", "dotnet", ".net"})


def is_language(term: str) -> bool:
    return any(key in LANGUAGES for key in term_keys(term))


def names_term(term: str, backing: Backing) -> bool:
    """True when a Term Map row's truthful equivalent names the term itself ("Kubernetes
    (AKS)" for Kubernetes), False for an adjacency ("scripting and automation" for Golang,
    whose row says never claim Go itself)."""
    if backing.kind != "term_map":
        return True
    named = {w for key in term_keys(backing.name) for w in key.split()}
    return any(w in named for key in term_keys(term) for w in key.split())


def _strength(backings: list[Backing]) -> tuple[str, Backing | None]:
    for backing in backings:
        if backing.kind == "term_map" or backing.level == "Production":
            return "Strong", backing
    for backing in backings:
        if backing.level == "Hands-on" or backing.kind == "similar":  # RESUME-14
            return "Transferable", backing
    return "Gap", None


def matrix_item(req: Requirement, ref: Reference, mandatory: bool) -> MatrixItem:
    terms = req.terms or [req.text]
    found = [(t, b) for t, b in ((t, ref.lookup(t)) for t in terms) if b is not None]
    certification = is_certification(req)
    if certification:  # AI-MIX-06: experience is not a certification
        found = [(t, b) for t, b in found if CERT_NAME.search(b.name or "")]
    building = is_k8s_building(req)
    if building:  # AI-MIX-08: running clusters is not building Operators
        found = [(t, b) for t, b in found if K8S_BUILD.search(b.name or "")]
    backings = [b for _t, b in found]
    if not backings and not certification and not building:
        # "Scripting language": your best skill of that kind (20 Nov audit)
        backings = [b for b in (ref.category_backing(t) for t in [*terms, req.text])
                    if b is not None][:1]
    strength, backing = _strength(backings)
    if strength == "Strong" and backing is not None and any(
            is_language(t) and not names_term(t, b) for t, b in found if b is backing):
        # AI-MIX-06 (8 Dec): "We mostly use Golang" was Strong from the Term Map row
        # "scripting and automation". A language backed by an adjacency is Transferable.
        strength = "Transferable"
    named = [t for t in req.terms if t.strip()]
    backed = sum(1 for t in named if ref.lookup(t) is not None)
    if strength == "Strong" and len(named) >= 2 and 2 * backed < len(named):
        # P9 / F25-25 (4 Dec, Dell SRE Network): "DDI (DNS, DHCP and IPAM), such as Infoblox"
        # was "strong" on one of its five tools. Strong needs at least half the named tools.
        strength = "Transferable"
    return MatrixItem(strength=strength, text=req.text, backing=backing.name if backing else None,
                      mandatory=mandatory, kind=req.kind)


def build_matrix(ext: Extraction, ref: Reference) -> list[MatrixItem]:
    return [matrix_item(r, ref, True) for r in ext.mandatory_requirements] + [
        matrix_item(r, ref, False) for r in ext.nice_to_have
    ]


# 20 Nov audit: Motorola's three "could have" items (RabbitMQ, Spring Boot/Angular,
# Wireshark) alone made a strong DevOps fit Needs review. A nice-to-have you lack weighs half
# a mandatory gap.
NICE_GAP_WEIGHT = 0.5


def requirement_count(ext: Extraction) -> int:
    """Skills and requirements the description names: "Docker, Kubernetes and Azure" is 3."""
    return sum(max(1, len(r.terms)) for r in [*ext.mandatory_requirements, *ext.nice_to_have])


def gap_count(matrix: list[MatrixItem]) -> float:
    """Gaps across mandatory non-tool requirements (1 each) and nice-to-haves (half each);
    mandatory tools are counted by tier() from unbacked_tools, one gap per tool you lack."""
    return sum(
        1 if item.mandatory else NICE_GAP_WEIGHT for item in matrix
        if item.strength == "Gap" and not (item.mandatory and item.kind == "tool")
    )


def contract_type(country: str | None, ext: Extraction) -> str:
    """Job Opportunities "Contract type": UoP, B2B, Both or Unknown (Poland only)."""
    if country != "Poland":
        return "Unknown"
    values = ext.contract_values
    uop, b2b = "UoP" in values, "B2B" in values
    if uop and b2b:
        return "Both"
    return "UoP" if uop else "B2B" if b2b else "Unknown"


def permanent_contract(country: str | None, ext: Extraction) -> bool:
    if country == "Poland":
        return contract_type(country, ext) in ("UoP", "Both")
    values = ext.contract_values
    return "permanent" in values or "contract" not in values


def employer_size(row: JobRow, ext: Extraction, ref: Reference, flags: list[str]) -> str:
    """Config employer.size_rules: large, weak or normal."""
    company = ref.company(row.company)
    if (company and company.tier_number in LARGE_TIERS) or visa.ON_IND in flags:
        return "large"
    if (company is None and ext.sponsorship_value != "stated_yes") or (
        visa.AGENCY_IE in flags or visa.NOT_ON_IND in flags
    ):
        return "weak"
    return "normal"


def _up(tier: str) -> str:
    return TIERS[min(TIERS.index(tier) + 1, len(TIERS) - 1)] if tier != "Needs review" else tier


def _cap(tier: str, cap: str) -> str:
    return tier if TIERS.index(tier) <= TIERS.index(cap) else cap


@dataclass(frozen=True)
class Tiering:
    verdict: str
    bottom: bool
    employer: str
    gap_count: float
    flags: tuple[str, ...]  # flags added by tiering (Sponsorship stated)
    notes: tuple[str, ...]


def tier(
    row: JobRow,
    ext: Extraction,
    ref: Reference,
    matrix: list[MatrixItem],
    flags: list[str],
    description_kind: str,
    salary_too_low: bool = False,
) -> Tiering:
    """Section 6.2: base tier from gaps, employer and contract, then the three adjustments."""
    # A required tool you do not have is a gap (gate 4 no longer skips it, 1 Oct).
    gaps = gap_count(matrix) + len(unbacked_tools(ext, ref))
    employer = employer_size(row, ext, ref, flags)
    if gaps == 0 and employer == "large" and permanent_contract(row.country, ext):
        verdict = "Apply high"
    elif gaps <= 1:
        verdict = "Apply normal"
    elif gaps <= 2:
        verdict = "Apply low"
    else:
        verdict = "Needs review"

    added: list[str] = []
    notes: list[str] = []
    if ext.sponsorship_value == "stated_yes":
        verdict = _up(verdict)
        added.append(visa.SPONSORSHIP_STATED)
    if employer == "weak":
        verdict = _cap(verdict, "Apply low")
    bottom = False
    if ext.sponsorship_value == "stated_no" or visa.NOT_ON_IND in flags or visa.AGENCY_IE in flags:
        # "Set Apply low": a Needs review row stays Needs review, it is never promoted.
        verdict = _cap(verdict, "Apply low")
        bottom = True
    if description_kind == "snippet":
        verdict = "Needs review"
        notes.append(SNIPPET_NOTE)
    elif requirement_count(ext) < MIN_REQUIREMENTS:
        verdict = "Needs review"
        notes.append(FEW_REQUIREMENTS_NOTE)
    if fit.early_career(row.role):  # SCREEN-22: never Apply high
        verdict = "Needs review"
        notes.append(EARLY_CAREER_NOTE)
    if salary_too_low:  # its top is below the visa minimum: no permit on that pay
        verdict = "Needs review"
        notes.append(SALARY_TOP_NOTE)
    return Tiering(verdict, bottom, employer, gaps, tuple(added), tuple(notes))


def is_bottom(row: JobRow) -> bool:
    """Rows that structurally cannot sponsor rank last within their tier."""
    return row.sponsorship == "Stated no" or bool(
        {visa.NOT_ON_IND, visa.AGENCY_IE} & set(row.visa_flags)
    )


def days_old(row: JobRow, today: date) -> int | None:
    """Days since the job was posted (None: the date is unknown or in the future)."""
    if row.posted_date is None:
        return None
    age = (today - row.posted_date).days
    return age if age >= 0 else None


def fresh(row: JobRow, today: date) -> bool:
    age = days_old(row, today)
    return age is not None and age <= FRESH_DAYS


def rank_key(
    row: JobRow,
    ref: Reference,
    today: date,
    *,
    verdict: str | None = None,
    bottom: bool | None = None,
    ext: Extraction | None = None,
) -> tuple[int, int, int]:
    """Sort key for /pending and the autopilot, highest first (use with reverse=True): the
    tier first, then the score (a fresh job gets FRESH_BOOST). Reads the written row;
    `verdict`, `bottom` and `ext` override it right after screening."""
    verdict = verdict or row.screen_verdict or ""
    bottom = is_bottom(row) if bottom is None else bottom
    score = 0
    years = row.years_required if row.years_required is not None else (ext.years if ext else None)
    if years is None:
        score += 1
    elif 2 <= years <= 4:
        score += 3
    elif years == 5:
        score -= 2
    sponsored = ext.sponsorship_value == "stated_yes" if ext else row.sponsorship == "Stated yes"
    if sponsored:
        score += 3
    company = ref.company(row.company)
    if company and company.tier_number in LARGE_TIERS:
        score += 2
    score += {"High": -5, "Medium": -2}.get(row.ghost_risk or "", 0)
    age = days_old(row, today)
    if age is not None and age <= FRESH_DAYS:
        score += FRESH_BOOST
    elif age is not None and age <= 7:
        score += WEEK_BOOST
    tier_index = TIERS.index(verdict) if verdict in TIERS else -1
    return (tier_index, 0 if bottom else 1, score)
