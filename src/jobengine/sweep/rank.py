"""Free match score for new postings (no LLM): which new jobs are worth saving today.

The sweep keeps only the best `sweep.daily_new_limit` new jobs per day; screening (the LLM
step) then reads just those. Points, highest first:

- each owned term (Production or Hands-on skill, Active Term Map row) named in the title or
  description: +3, Production skills +1 more, at most 8 terms
- each known gap (Term Map "(none)" row) named: -2
- Target Companies: tier 1 to 4 or 6 +6, other listed companies +3
- seniority from the title: Mid +3, Unknown +1, Senior -2
- years required: 2 to 4 +2, more than 5 -8
- Polish or Dutch stated as required: -6
- posted in the last 3 days +2, last 7 days +1, older than 21 days -2
- a full description (not a snippet): +1

`match()` lists the tools a job names that you have and do not have; the sweep drops a job
whose share of your tools is below `sweep.min_skill_match` (sweep/runner.py).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from jobengine.reference import OWNED_LEVELS, PRACTICES, TOOL_NAMES, Reference, canon_term
from jobengine.sweep.models import Job
from jobengine.sweep.normalize import canon

MAX_TERMS = 8


@dataclass(frozen=True)
class Keywords:
    have: list[str]
    missing: list[str]
    reword: list[tuple[str, str]]  # (the job's word, your true skill it stands for)

    @property
    def share(self) -> int | None:
        """Percent of the named tools you have; None when the job names none."""
        total = len(self.have) + len(self.missing)
        return round(100 * len(self.have) / total) if total else None
TOP_TIERS = (1, 2, 3, 4, 6)
SENIORITY_POINTS = {"Mid": 3, "Unknown": 1, "Junior": 0, "Senior": -2, "Lead": -8}
LANGUAGE_REQUIRED = re.compile(
    r"\b(?:fluent|native|required|mandatory|must|excellent|proficient)\W+(?:\w+\W+){0,3}?"
    r"(?:polish|dutch)\b|\b(?:polish|dutch)\W+(?:\w+\W+){0,3}?"
    r"(?:required|mandatory|is a must|needed)\b"
)


# Tools and languages that jobs name, in canonical form. Those you do not own (Skills
# Inventory, Active Term Map) count against the skill match; owned ones count for it.
COMMON_TECH = frozenset(t.strip() for t in """
    java|spring|spring boot|hibernate|maven|gradle|scala|kotlin|c#|dotnet|net core|c++|
    ruby|rails|php|laravel|node js|nodejs|javascript|typescript|react|angular|vue|django|
    flask|fastapi|kafka|rabbitmq|openshift|vmware|vsphere|nutanix|hyper v|citrix|sccm|
    intune|active directory|windows server|macos|jamf|sap|salesforce|oracle|mainframe|
    cobol|tableau|power bi|splunk|dynatrace|datadog|new relic|puppet|chef|saltstack|bamboo|
    teamcity|jenkins|azure devops|bicep|arm templates|powershell|azure cli|cloudformation|
    pulumi|nomad|consul|istio|openstack|ceph|elasticsearch|mongodb|cassandra|redis|
    postgresql|mysql|sql server|snowflake|databricks|spark|hadoop|airflow|golang|rust|perl|
    selinux|servicenow|aws|azure|gcp|terraform|ansible|kubernetes|docker|helm|argo cd|
    prometheus|grafana|gitlab ci|github actions|python|bash|linux
""".split("|")) - {""}


# ATS-07 (14 Dec, Funda): "Interested? Let's go" counted as the language Go, a tool you do not
# have (75% instead of 82%). The language is "Go" or "Golang"; a small "go" only in a list
# ("python, go, java", "go/python").
_GO_VERB = re.compile(
    r"(?<![\w-])(?:"
    r"go\s*/\s*no[\s-]+go"
    r"|(?:let['\u2019]?s|ready to|good to|way to|on the|no)[\s-]+go"  # "LET'S GO", "No-Go"
    r"|go[\s-]+(?:live|lives|ahead|beyond|above|further|deeper|no-go|to-market)"
    r"|(?:(?<=^)|(?<=\n)|(?<=[.!?] ))go to"  # "Go to our careers page"
    r")(?!\w)", re.I)
# ATS-08 (14 Dec, Nord Security): "New surroundings spark new thinking" counted as Apache Spark
# (77% instead of 81%). Tools named like an everyday word: a small one only counts in a list.
_SMALL_GO = re.compile(r"(?<![\w-])(?:go|spark|spring|react|rust|chef|puppet|bamboo|flask|rails)"
                       r"(?![\w])")
_LIST_BEFORE = re.compile(r"[,/;(|\u2022]\s*$")
_LIST_AFTER = re.compile(r"\s*[/|]")
# ATS-08 review: a small tool name in a sentence still counts when the words around it make it
# one ("java and spring boot", "ruby on rails", "react and typescript", "puppet or chef",
# "experience with react"). Not for "go": "go and see" stays a verb (ATS-07).
_TOOL_TAIL = re.compile(r"\s+(?:boot|cloud|framework|mvc|batch|security|data|streaming|sql|native"
                        r"|js)(?!\w)", re.I)
_TOOL_BEFORE = re.compile(r"(?<!\w)(?:and|or|with|using|ruby on)\s+$", re.I)
_TOOL_AFTER = re.compile(r"\s+(?:and|or)\s+\w", re.I)


def job_text(text: str | None) -> str:
    """The canonical text of a posting, without the everyday words "go", "spark", "react"."""
    text = _GO_VERB.sub(" ", text or "")

    def small(match: re.Match[str]) -> str:
        before, after = match.string[:match.start()], match.string[match.end():]
        listed = _LIST_BEFORE.search(before) or _LIST_AFTER.match(after)
        if not listed and match.group(0) != "go":
            listed = _TOOL_TAIL.match(after) or _TOOL_BEFORE.search(before) or \
                _TOOL_AFTER.match(after)
        return match.group(0) if listed else " "

    return canon(_SMALL_GO.sub(small, text))


def _is_tool(key: str) -> bool:
    """A named language or product ("go", "circleci"), not a way of working ("ci cd")."""
    return (key in TOOL_NAMES or key in COMMON_TECH) and key not in PRACTICES


def _names_a_tool(text: str) -> bool:
    """SCREEN-10 (15 Dec, EY Katowice): whether your own words name a tool ("Kubernetes on
    AWS") or only a general skill ("scripting and automation", "CI/CD pipeline tooling").
    The card offers a tool name as the job's word only for the first: "EKS (your
    Kubernetes on AWS)" is the same thing, "Go (your scripting and automation)" would put
    a language you do not have in your resume."""
    words = canon_term(text).split()
    return any(_is_tool(" ".join(words[i:j])) for i in range(len(words))
               for j in range(i + 1, min(i + 4, len(words) + 1)))


def _longest(terms: list[str]) -> list[str]:
    """Named terms without those inside a longer one: "spring boot" counts once, not also as
    "spring"."""
    return sorted(t for t in terms if not any(t != o and f" {t} " in f" {o} " for o in terms))


class Ranker:
    """Scores new postings against the reference data. Build once per sweep."""

    def __init__(self, ref: Reference):
        self.ref = ref
        production = ref.skill_terms(("Production",))
        owned = ref.skill_terms(OWNED_LEVELS)
        for row in ref.term_map:
            if row.backs:
                owned.update(canon_term(t) for t in row.jd_terms)
                owned.add(canon_term(row.truthful_equivalent))
        owned.update(ref._similar)  # RESUME-14: a tool beside a skill of yours is no gap
        gaps = {canon_term(t) for row in ref.term_map if row.is_gap for t in row.jd_terms}
        self.owned = {t for t in owned if t}
        self.production = {t for t in production if t}
        self.gaps = {t for t in gaps if t and t not in self.owned}
        self.not_owned = (self.gaps | {canon_term(t) for t in COMMON_TECH}) - self.owned

    def match(self, job: Job) -> tuple[list[str], list[str]]:
        """(your tools the job names, tools it names that you do not have)."""
        return self.match_text(f"{job.role} {job.description or ''}")

    def match_text(self, text: str) -> tuple[list[str], list[str]]:
        """match() for any text, for example a saved job description."""
        text = f" {job_text(text)} "
        have = _longest([t for t in self.owned if f" {t} " in text])
        missing = _longest([t for t in self.not_owned if f" {t} " in text])
        return have, missing

    def keywords(self, text: str) -> Keywords:
        """What the /pending card shows: the skill match, the tools you lack, and the job's
        words for skills you have under another name (Active Term Map rows)."""
        have, missing = self.match_text(text)
        canon_text = f" {job_text(text)} "
        skills = self.ref.skill_terms()
        reword: dict[str, str] = {}
        for row in self.ref.term_map:
            if not row.backs:
                continue
            general = not _names_a_tool(row.truthful_equivalent)
            for term in row.jd_terms:
                key = canon_term(term)
                if general and _is_tool(key):
                    continue  # SCREEN-10: "Go" is not the job's word for your scripting
                if key and key not in skills and f" {key} " in canon_text:
                    reword.setdefault(term.strip(), row.truthful_equivalent.strip())
        return Keywords(have=have, missing=missing, reword=sorted(reword.items()))

    def score(self, job: Job, today: date) -> int:
        text = f" {job_text(job.role)} {job_text(job.description)} "
        points = 0
        named = [t for t in self.owned if f" {t} " in text][:MAX_TERMS]
        points += sum(4 if t in self.production else 3 for t in named)
        points -= 2 * sum(1 for t in self.gaps if f" {t} " in text)

        company = self.ref.company(job.company)
        if company:
            points += 6 if company.tier_number in TOP_TIERS else 3

        points += SENIORITY_POINTS.get(job.seniority, 0)
        years = job.years_required
        if years is not None:
            points += 2 if 2 <= years <= 4 else -8 if years > 5 else 0
        if LANGUAGE_REQUIRED.search(text):
            points -= 6
        if job.posted_date:
            age = (today - job.posted_date).days
            points += 2 if age <= 3 else 1 if age <= 7 else -2 if age > 21 else 0
        if job.description and not job.description_is_snippet:
            points += 1
        return points
