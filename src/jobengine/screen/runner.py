"""Screening run (spec section 3): read Unscreened rows, extract, gate, tier, write."""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from jobengine import http, textblocks
from jobengine.bot_state import BotState, FakeBotState, bot_state_for
from jobengine.config_store import ConfigStore
from jobengine.ind_register import IndRegister, load_register
from jobengine.llm import (
    FakeLLM,
    LLMAuthError,
    LLMClient,
    LLMCreditError,
    LLMError,
    LLMPausedError,
    make_llm,
)
from jobengine.notion_repo import (
    FakeJobsRepo,
    JobsRepo,
    NotionClient,
    jobs_repo_for,
    select_filter,
)
from jobengine.parallel import run_all
from jobengine.reference import Reference
from jobengine.safety import notion_write_target
from jobengine.screen import daily, visa, waiting
from jobengine.screen.extract import extract
from jobengine.screen.gates import (
    APPLIED_STATUSES,
    MAX_YEARS,
    pre_gate,
    pre_gate_no_jd,
    real_expiry,
    run_gates,
    unbacked_tools,
)
from jobengine.screen.models import (
    Extraction,
    JobRow,
    Language,
    ScreenResult,
    ScreenSummary,
    clean_gaps,
    is_education,
    join_gaps,
)
from jobengine.screen.tiering import (
    EARLY_CAREER_NOTE,
    FEW_REQUIREMENTS_NOTE,
    build_matrix,
    contract_type,
    tier,
)
from jobengine.settings import ROOT_DIR, Settings
from jobengine.sweep import fit
from jobengine.sweep.dedupe import parse_posting_ids
from jobengine.sweep.normalize import canon, experience, years_low, years_required
from jobengine.track import day_ledger

log = logging.getLogger("jobengine.screen")

FIXTURES = ROOT_DIR / "fixtures" / "screen"
FAKE_TODAY = date(2026, 10, 1)
DESCRIPTION_HEADER = "Description source:"
SNIPPET_MARK = "(snippet only)"
SECTION_PREFIX = "Screening ("
SITE_NOTE = "Company site check"  # sweep/job_links.py: a note, never part of a description
# F27-01 (7 Dec, Full test 2 B-07): what the bot writes on the page after a description is
# never part of it. The Apply pack's "Authorized to work in Ireland without sponsorship? No"
# was read as the job's "without sponsorship" and /add made MongoDB Skip: No sponsorship.
BOT_BLOCKS = (DESCRIPTION_HEADER, SECTION_PREFIX, SITE_NOTE, "Apply pack (", "Cover letter",
              "Not applied (", "Also posted at:", "Adzuna link:")
FULL_MIN_CHARS = 600
REVIEW_VERDICTS = ("Apply high", "Apply normal", "Apply low", "Needs review")
SPONSORSHIP_LABELS = {
    "stated_yes": "Stated yes",
    "stated_no": "Stated no",
    "not_mentioned": "Not mentioned",
}


class ScreenError(Exception):
    """Screening cannot run at all (for example NOTION_TOKEN is missing)."""


@dataclass
class ScreenDeps:
    """Everything screening reads from or writes to."""

    config: Callable[[], ConfigStore]
    reference: Callable[[], Reference]
    repo: JobsRepo | None  # None: no Job Opportunities target in this env
    llm: Callable[[ConfigStore], LLMClient]
    get_text: Callable[[str], str]  # for the IND register page
    write: bool = True
    notes: list[str] = field(default_factory=list)
    state: BotState | None = None  # holds the daily screening count
    # LOG-18: (company, country) -> how many of your LinkedIn connections work there and can
    # help (not junior, not known to work in another country); None: not known here.
    connections_at: Callable[[str, str], int] | None = None


def fake_deps(s: Settings, base: Path = FIXTURES, write: bool = True) -> ScreenDeps:
    """Fixture rows, descriptions, reference data, LLM answers and IND register. No network."""
    repo = None
    if notion_write_target("job_opportunities", s):
        repo = FakeJobsRepo.from_fixture(base / "job_opportunities_seed.json")
        for page_id, row in repo.rows.items():
            desc = base / "descriptions" / f"{page_id}.txt"
            if desc.exists() and not row.get("body"):
                header, _, text = desc.read_text(encoding="utf-8").partition("\n")
                row["body"] = [header, *_chunks(text.strip(), 2000, 90)]

    def get_text(url: str) -> str:
        return (ROOT_DIR / "fixtures" / "ind_register.html").read_text(encoding="utf-8")

    llm = FakeLLM()  # one client, so a batch sent by one run can be collected by the next
    return ScreenDeps(
        config=ConfigStore.fake,
        reference=Reference.fake,
        repo=repo,
        llm=lambda config: llm,
        get_text=get_text,
        write=write,
        state=FakeBotState(),
    )


def real_deps(s: Settings, write: bool = True) -> ScreenDeps:
    if not s.notion_token:
        raise ScreenError("screening cannot run: NOTION_TOKEN missing")
    client = NotionClient(s.notion_token, s)
    return ScreenDeps(
        config=lambda: ConfigStore.load(client, s),
        reference=lambda: Reference.load(client, s),
        repo=jobs_repo_for(s, client),
        llm=lambda config: make_llm(s, config),
        get_text=lambda url: http.get_text(url, s=s),
        write=write,
        state=bot_state_for(s, client),
    )


# ---------------------------------------------------------------- rows and descriptions


def _chunks(text: str, size: int, limit: int) -> list[str]:
    return textblocks.chunks(textblocks.tidy(text), size, limit)


def job_row(page_id: str, values: dict[str, Any]) -> JobRow:
    years = values.get("Years required")
    return JobRow(
        page_id=page_id,
        company=values.get("Company") or "",
        role=values.get("Role") or "",
        country=values.get("Country"),
        city=values.get("City"),
        dedupe_key=values.get("Dedupe key"),
        status=values.get("Status"),
        screen_verdict=values.get("Screen verdict"),
        years_required=years_low(years),
        expires=values.get("Expires"),
        posted_date=values.get("Posted date"),
        ghost_risk=values.get("Ghost job risk"),
        salary=values.get("Salary"),
        visa_flags=tuple(values.get("Visa flags") or ()),
        url=values.get("URL"),
        board=values.get("Board"),
        posting_ids=values.get("Posting IDs"),
        sponsorship=values.get("Sponsorship"),
        contract_type=values.get("Contract type"),
        gaps=values.get("Gaps"),
        swept_date=values.get("Swept date"),
        first_seen=values.get("First seen"),
        contacts_to_find=_whole(values.get("Contacts to find")),
    )


def _whole(value: Any) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def description(blocks: list[str], full_min: int = FULL_MIN_CHARS) -> tuple[str, str]:
    """The newest description in a page body and its kind: full, snippet or none.

    A description starts at a "Description source:" line and runs until the next one or a
    "Screening (" section. A pasted JD written after a snippet therefore wins.
    """
    start = None
    for i, text in enumerate(blocks):
        if text.startswith(DESCRIPTION_HEADER):
            start = i
    if start is None:
        return "", "none"
    parts = []
    for text in blocks[start + 1:]:
        if text.startswith(BOT_BLOCKS):
            break
        parts.append(text)
    # Blocks end at a line end since 2 Nov (textblocks.py); older pages were cut every 2000
    # characters, where a line break in the middle of a word does no harm to screening.
    # JD-03: descriptions saved with their list items stuck together are read apart.
    body = textblocks.unglue("\n".join(parts).strip())
    if not body:
        return "", "none"
    if SNIPPET_MARK in blocks[start] or len(body) < full_min or only_introduction(blocks):
        return body, "snippet"
    return body, "full"


_MATCHED = re.compile(r"^(?:Strong|Transferable|Gap) \| ")


def only_introduction(blocks: list[str]) -> bool:
    """SCREEN-20 (29 Dec, Meta): screening found no requirement at all in the newest
    description: it is only the introduction of the advert, so it counts as a short text and
    the bot keeps looking for a longer one."""
    start = max((i for i, b in enumerate(blocks) if b.startswith(DESCRIPTION_HEADER)),
                default=-1)
    after = blocks[start + 1:]
    last = max((i for i, b in enumerate(after) if b.startswith(SECTION_PREFIX)), default=None)
    if last is None:
        return False
    section = after[last + 1:]
    return (f"Note: {FEW_REQUIREMENTS_NOTE}" in section
            and not any(_MATCHED.match(b) for b in section))


def says_more(blocks: list[str], text: str | None) -> bool:
    """SCREEN-20: a text found again is written to the page only when it is longer than an
    introduction that is there already (the longest text wins, FETCH-33 C)."""
    if not only_introduction(blocks):
        return True
    return len(text or "") > MORE_THAN_INTRO * len(description(blocks, 0)[0])


MORE_THAN_INTRO = 1.2


# ---------------------------------------------------------------- what gets written


# SCREEN-21 (29 Dec): a language the advert only lists ("Języki: Polski, Angielski"), without a
# level: asked for, but no reason to skip the job; you read it yourself.
LISTED = "listed"
LISTED_NOTE = "the advert lists {} among its languages, without a level: read it yourself"


def add_listed_languages(ext: Extraction, jd: str) -> str:
    """Put the languages of the advert's own list in `ext`. Returns the note for a language
    you do not speak ("" when there is none)."""
    asked = []
    for name, (level, line) in fit.listed_languages(jd).items():
        mine = [x for x in ext.languages if x.language.strip().lower() == name.lower()]
        if level == "":
            for x in mine:  # the AI's "mandatory" from the bare line says no more than the line
                if x.level == "mandatory" and canon(x.quote) == canon(line):
                    x.level = LISTED
        if not mine:
            ext.languages.append(Language(language=name, quote=line, level={
                "optional": "preferred", "strong": "mandatory"}.get(level, LISTED)))
        if name != "English" and any(
                x.level == LISTED for x in ext.languages if x.language.lower() == name.lower()):
            asked.append(name)
    return LISTED_NOTE.format(" and ".join(asked)) if asked else ""


def language_required(ext: Extraction) -> str:
    langs = [(lang.language.strip().lower(), lang.level) for lang in ext.languages]
    for name, label in (("polish", "Polish"), ("dutch", "Dutch")):
        if (name, "mandatory") in langs or (name, LISTED) in langs:
            return label
    for name, label in (("polish", "Polish preferred"), ("dutch", "Dutch preferred")):
        if (name, "preferred") in langs:
            return label
    if any(name == "english" for name, _ in langs):
        return "English"
    return "Other" if langs else "Unknown"


def tool_terms(ext: Extraction) -> list[str]:
    terms: list[str] = []
    for req in ext.mandatory_requirements:
        if req.kind == "tool":
            terms.extend(t for t in (req.terms or [req.text]) if t not in terms)
    return terms


def body_section(result: ScreenResult, today: date) -> list[str]:
    lines = [f"Screening (V16, {today.isoformat()})"]
    for item in result.matrix:
        lines.append(f"{item.strength} | {item.text} | {item.backing or 'none'}")
    ext = result.extraction
    if ext and ext.specific_details:
        lines.append("Specific details: " + " ; ".join(ext.specific_details))
    verdict = result.verdict
    if result.skip_reason:
        verdict += f" ({result.skip_reason})"
    lines.append(f"Verdict: {verdict}")
    lines.extend(f"Note: {note}" for note in result.notes)
    return lines


def years_update(row: JobRow, jd: str, full: bool = False) -> dict[str, Any]:
    """{"Years required": ...} when the description asks for more years than the cell says
    (the cell may come from a snippet that showed only the smaller requirement).

    P25 (F25-31, 5 Dec): from the full job page the posted value replaces the cell whenever
    it differs, lower too: the Lufthansa snippet said "4+ years", the full page "2-4+ years",
    and the cell kept "4+ years" because 2 is not above 4. A snippet still only raises it."""
    years = years_required(jd)
    if years is None or row.years_required == years:
        return {}
    if not full and row.years_required is not None and years < row.years_required:
        return {}
    return {"Years required": experience(jd) or f"{years} years"}


# LOG-18 (25 Nov, your rules): how many contacts a job gets. Notion Config
# contacts.find.apply_high / apply_low / with_connections win over these.
CONTACTS_TO_FIND = {"Apply high": 3, "Apply low": 2}
WITH_CONNECTIONS = 1


def find_numbers(config: Any, s: Settings) -> dict[str, int] | None:
    """The "Contacts to find" numbers in force ({"apply_high", "apply_low",
    "with_connections"}), or None when Config contacts.find.on is off (contacts.per_job
    then). /rules shows them too (3 Dec)."""
    base = (s.contacts or {}).get("find") or {}
    switch = config.get("contacts.find.on") if config is not None else None
    # YAML reads the key `on:` as the boolean True (3 Dec), so `on: false` in base.yaml was
    # never seen; both spellings count.
    default = base.get("on", base.get(True, True))
    if str(switch if switch not in (None, "") else default).strip().lower() in (
            "false", "off", "no", "0"):
        return None

    def number(key: str, default: int) -> int:
        value = config.get(f"contacts.find.{key}") if config is not None else None
        try:
            return max(1, int(value if value not in (None, "") else base.get(key, default)))
        except (TypeError, ValueError):
            return default

    return {"apply_high": number("apply_high", CONTACTS_TO_FIND["Apply high"]),
            "apply_low": number("apply_low", CONTACTS_TO_FIND["Apply low"]),
            "with_connections": number("with_connections", WITH_CONNECTIONS)}


def contacts_to_find(config: Any, s: Settings, verdict: str, row: JobRow,
                     connections_at: Callable[[str, str], int] | None) -> int | None:
    """The "Contacts to find" number screening writes: 3 for Apply high, 2 for Apply low, 1
    when your connections work there (referrals do the rest). None: leave the column as it
    is (a Skip, or a number you set yourself)."""
    if row.contacts_to_find is not None or verdict not in CONTACTS_TO_FIND:
        return None
    numbers = find_numbers(config, s)
    if numbers is None:
        return None  # off: every job uses Config contacts.per_job, as before

    if connections_at is not None:
        try:
            known = connections_at(row.company, row.country or "")
        except Exception:  # the number by verdict then
            log.info("connections not read for %s", row.company, exc_info=True)
            known = 0
        if known:
            return numbers["with_connections"]
    return numbers["apply_high" if verdict == "Apply high" else "apply_low"]


SCREEN_FLAGS = frozenset({visa.ON_IND, visa.NOT_ON_IND, visa.SALARY_LOW, visa.IE_LOWER_BAND,
                          visa.SPONSORSHIP_STATED})


def plan_props(
    result: ScreenResult, row: JobRow, status_from: tuple[str, ...] = ("New",),
    ref: Reference | None = None,
) -> dict[str, Any]:
    """Section 8 properties. Status becomes Screened only when it is in `status_from`."""
    ext = result.extraction or Extraction()
    props: dict[str, Any] = {"Screen verdict": result.verdict}
    if row.status in status_from or row.status is None:
        props["Status"] = "Screened"
    if result.skip_reason:
        props["Skip reason"] = result.skip_reason
    elif result.verdict != "Skip":
        # SCREEN-18 (23 Dec): a job screened again keeps no old Skip reason ("" clears it;
        # notion_repo leaves a None out of the write)
        props["Skip reason"] = ""
    props["Language required"] = language_required(ext)
    props["Contract type"] = contract_type(row.country, ext)
    props["Sponsorship"] = SPONSORSHIP_LABELS.get(ext.sponsorship_value, "Not mentioned")
    if ext.work_mode.value in ("Remote", "Hybrid", "Office"):
        props["Work mode"] = ext.work_mode.value
    expires = real_expiry(row, ext.expires_date)  # SCREEN-14: never before it was posted
    if expires:
        props["Expires"] = expires
    elif row.expires and not real_expiry(row, row.expires):
        props["Expires"] = ""  # an older screen's "expiry" before the posted date: cleared
    if not row.salary and ext.salary_text.value:
        props["Salary"] = str(ext.salary_text.value)
    if row.years_required is None and ext.years is not None:
        props["Years required"] = f"{ext.years}+ years"  # the minimum the LLM read
    # SCREEN-03 (9 Dec, Air Apps): a re-screen kept "Sponsorship stated" from the old screen
    # (Sponsorship "Not mentioned" now). The flags screening decides are replaced at each
    # screen; the others (an agency flag from /fetch, one you set) are kept.
    kept = [f for f in row.visa_flags if f not in SCREEN_FLAGS]
    merged = kept + [f for f in result.visa_flags if f not in kept]
    if merged != list(row.visa_flags):
        props["Visa flags"] = merged
    terms = tool_terms(ext)
    if terms:
        props["Tech stack"] = terms
    # SCREEN-07 (Nasdaq): when no gap was a skill the raw text was kept, a degree too.
    raw = [g for g in result.gaps if not is_education(g)]
    # SCREEN-13: a gap a requirement you match strongly names goes (MLOps)
    skills = clean_gaps(result.gaps, [m.text for m in result.matrix if m.strength == "Strong"])
    if ref is not None and skills:
        # SCREEN-11 (16 Dec, Riot Games): "Site Reliability Engineering (SRE)" was a gap while
        # the same card said "Use their word: SRE (your ...)". A gap you have goes.
        from jobengine.screen.desk import owned_gap

        skills = [g for g in skills if not owned_gap(ref, g)]
        raw = [] if not skills else raw
    gaps = join_gaps(skills or raw)  # P9: skills, short
    if gaps:
        props["Gaps"] = gaps
    elif row.gaps:  # SCREEN-02 (9 Dec, Dot Collective): a gate Skip kept the old Gaps
        props["Gaps"] = ""
    return props


# ---------------------------------------------------------------- the run


@dataclass
class _Run:
    s: Settings
    deps: ScreenDeps
    today: date
    config: ConfigStore
    ref: Reference
    llm: LLMClient
    applied: list[JobRow]
    _register: IndRegister | None = None
    _register_tried: bool = False
    # Rows are screened on several threads: the IND register is loaded once.
    _lock: threading.Lock = field(default_factory=threading.Lock)
    notes: list[str] = field(default_factory=list)

    def register(self) -> IndRegister | None:
        with self._lock:
            return self._load_register()

    def _load_register(self) -> IndRegister | None:
        if not self._register_tried:
            self._register_tried = True
            url = self.config.get("ind_register.url")
            try:
                if not url:
                    raise ValueError("Config ind_register.url is missing")
                self._register = load_register(url, self.deps.get_text)
                self._register.add_aliases(self.config.get("ind_register.aliases"))
                log.info("IND register: %d organisations", len(self._register.names))
            except (http.HttpError, ValueError) as exc:
                log.warning("IND register unavailable: %s", exc)
                self.notes.append("IND register unavailable")
        return self._register

    def needs_register(self, row: JobRow) -> bool:
        if row.country != "Netherlands":
            return False
        company = self.ref.company(row.company)
        return not (company and company.ind_sponsor in ("Verified", "Not listed"))

    def screen(self, row: JobRow, status_from: tuple[str, ...]) -> ScreenResult:
        prepared = self.prepare(row, status_from)
        if isinstance(prepared, ScreenResult):
            return prepared
        ext, dropped = extract(self.llm, title=row.role, company=row.company,
                               country=row.country or "", jd=prepared.jd, key=row.page_id,
                               full=prepared.kind == "full")
        return self.finish(row, prepared, ext, dropped, status_from)

    def prepare(self, row: JobRow, status_from: tuple[str, ...]) -> ScreenResult | Prepared:
        """Everything before the LLM: read the description and run the free checks. A
        ScreenResult means the row is done (no description yet, or skipped for free)."""
        repo = self.deps.repo
        assert repo is not None
        full_min = int(self.s.screening.get("full_min_chars", FULL_MIN_CHARS))
        jd, kind = description(repo.read_body(row.page_id), full_min)
        limit = int(self.s.screening.get("max_years_required", MAX_YEARS))
        remote_ok = bool(self.s.sweep.get("remote_jobs", True))
        if kind == "none":  # the checks that need no description still skip it for free
            early = pre_gate_no_jd(row, limit, remote_ok)
            if early is None:
                return ScreenResult(page_id=row.page_id, verdict="Unscreened",
                                    description_kind=kind, llm_used=False)
            years_fix: dict[str, Any] = {}
        elif kind == "snippet" and snippet_waits(self.config):
            # P6 / F25-29 (4 Dec, your choice Y-4 a): a job with only a snippet (Adzuna's
            # 300 characters) was screened on it and mostly landed in Needs review. It now
            # waits for /jd like a job with no description; the free checks still skip it.
            years_fix = years_update(row, jd)
            early = pre_gate(row, years_required(jd), limit, jd, remote_ok)
            if early is None:
                # F27-02 (7 Dec, Full test 2 C-03): no AI is asked for a job that waits for
                # /jd; it counted against the daily limit at every /screen (54 of 50).
                return ScreenResult(page_id=row.page_id, verdict="Unscreened",
                                    description_kind=kind, llm_used=False)
        else:
            years_fix = years_update(row, jd, full=kind == "full")
            early = pre_gate(row, years_required(jd), limit, jd, remote_ok)
        if early:  # skipped for free, no tokens spent
            result = ScreenResult(page_id=row.page_id, verdict="Skip", skip_reason=early.reason,
                                  description_kind=kind, llm_used=False,
                                  notes=[f"gate {early.gate}: {early.detail} (no AI used)"])
            if self.deps.write:
                # SCREEN-04 (9 Dec retest): "Visa flags" too, so a free skip clears the flags
                # an older screen decided (Air Apps kept "Sponsorship stated" after SCREEN-03).
                planned = plan_props(result, row, status_from, self.ref)
                props = {key: value for key, value in planned.items()
                         if key in ("Screen verdict", "Status", "Skip reason", "Gaps",
                                    "Visa flags")} \
                    | years_fix
                repo.update(row.page_id, props)
                repo.append_body(row.page_id, body_section(result, self.today))
                day_ledger.count(f"screened.{result.verdict}")
            return result
        return Prepared(jd=jd, kind=kind, years_fix=years_fix, limit=limit)

    def finish(
        self, row: JobRow, prepared: Prepared, ext: Extraction, dropped: list[str],
        status_from: tuple[str, ...],
    ) -> ScreenResult:
        """Everything after the LLM: gates, tier, and the Notion writes."""
        repo = self.deps.repo
        assert repo is not None
        if dropped:
            log.info("%s: dropped %d unquoted values: %s", row.page_id, len(dropped),
                     ", ".join(dropped))
        listed = add_listed_languages(ext, prepared.jd)
        matrix = build_matrix(ext, self.ref)
        result = ScreenResult(page_id=row.page_id, verdict="Skip", matrix=matrix,
                              extraction=ext, description_kind=prepared.kind,
                              tech_terms=tool_terms(ext))
        hit = run_gates(row, ext, self.ref, self.applied, self.today, prepared.limit,
                        tech_skips=bool(self.s.screening.get("tech_mismatch_skips", False)),
                        remote_ok=bool(self.s.sweep.get("remote_jobs", True)))
        if hit:
            result.skip_reason = hit.reason
            result.gaps = list(hit.gaps) or [m.text for m in matrix if m.strength == "Gap"]
            result.notes.append(f"gate {hit.gate}: {hit.detail}")
            if visa.is_agency(row.company, ext, self.config):  # marked even when skipped
                result.visa_flags = [visa.agency_flag(row.country)]
        else:
            register = self.register() if self.needs_register(row) else None
            checks = visa.visa_checks(row, ext, self.ref, self.config, register, self.s)
            flags = checks.flags
            low = visa.below_minimum(self.s, row.country, ext.salary_text.value, self.config)
            tiering = tier(row, ext, self.ref, matrix, flags, prepared.kind,
                           salary_too_low=low is not None and low[0] == visa.TOP)
            result.verdict = "Needs review" if listed else tiering.verdict  # SCREEN-21
            result.notes += [listed] if listed else []
            result.bottom = tiering.bottom
            result.employer = tiering.employer
            result.visa_flags = flags + [f for f in tiering.flags if f not in flags]
            result.gaps = [m.text for m in matrix if m.strength == "Gap"]
            named = " | ".join(result.gaps).lower()
            missing = [t for t in unbacked_tools(ext, self.ref) if t.lower() not in named]
            result.gaps.extend(missing)  # required tools you do not have: gaps, not a skip
            result.notes.extend(checks.notes)
            result.notes.extend(tiering.notes)
        if (not hit and prepared.kind == "full" and not matrix and snippet_waits(self.config)
                and not ext.mandatory_requirements and not ext.nice_to_have):
            return self._introduction(row, result, prepared)
        if self.deps.write:
            found = contacts_to_find(self.config, self.s, result.verdict, row,
                                     self.deps.connections_at)
            extra = {"Contacts to find": found} if found else {}
            repo.update(row.page_id,
                        plan_props(result, row, status_from, self.ref) | prepared.years_fix | extra)
            repo.append_body(row.page_id, body_section(result, self.today))
            day_ledger.count(f"screened.{result.verdict}")
        return result

    def _introduction(self, row: JobRow, result: ScreenResult,
                      prepared: Prepared) -> ScreenResult:
        """SCREEN-20: no requirement in the text, also when the AI was asked again: the job
        waits for a longer text like a job with a snippet (your choice, P6 / Y-4 a)."""
        result.verdict, result.description_kind = "Unscreened", "snippet"
        if FEW_REQUIREMENTS_NOTE not in result.notes:
            result.notes.append(FEW_REQUIREMENTS_NOTE)
        if self.deps.write and self.deps.repo is not None:
            if prepared.years_fix:
                self.deps.repo.update(row.page_id, dict(prepared.years_fix))
            self.deps.repo.append_body(row.page_id, body_section(result, self.today))
            from jobengine.sweep import jd_rate

            waiting.not_described(self.deps.state, row.page_id, self.today)
            jd_rate.mark_without(self.deps.state, row.page_id, self.today)
        log.info("%s: no requirements in its description, it waits for a longer one",
                 row.page_id)
        return result


@dataclass(frozen=True)
class Prepared:
    """A row that passed the free checks and waits for the LLM."""

    jd: str
    kind: str
    years_fix: dict[str, Any]
    limit: int


def _start(s: Settings, deps: ScreenDeps, today: date) -> _Run:
    config = deps.config()
    try:
        llm = deps.llm(config)
    except LLMError as exc:
        raise ScreenError(str(exc)) from None
    assert deps.repo is not None
    applied = [job_row(pid, v) for pid, v in
               deps.repo.query_rows(select_filter("Status", *sorted(APPLIED_STATUSES)))]
    return _Run(s, deps, today, config, deps.reference(), llm, applied)


BATCH_STATE_KEY = "screen.batch"  # screen/batch.py: the batch that waits to be collected


def _batch_rows(deps: ScreenDeps) -> set[str]:
    pending = deps.state.get(BATCH_STATE_KEY) if deps.state is not None else None
    return set((pending or {}).get("rows") or [])


# Which Unscreened jobs /screen takes (6 Nov): the ones today's /fetch found (by default),
# the last 7 days, or all of them. The autopilot and the batch always take all.
SCOPES = ("today", "week", "all")
SCOPE_ALL = "all"
WEEK_DAYS = 7


def found_on(row: JobRow) -> date | None:
    """The day a /fetch last found the job (Swept date), else None."""
    return row.swept_date if isinstance(row.swept_date, date) else None


def in_scope(row: JobRow, scope: str, today: date | None) -> bool:
    if scope == SCOPE_ALL or today is None:
        return True
    day = found_on(row)
    if day is None:
        return False
    if scope == "today":
        return day >= today
    return day > today - timedelta(days=WEEK_DAYS)


def scope_text(scope: str) -> str:
    return {"today": "found today", "week": "found in the last 7 days"}.get(scope, "")


def unscreened_rows(deps: ScreenDeps, today: date | None = None,
                    scope: str = SCOPE_ALL) -> list[JobRow]:
    """Unscreened rows without the rows of a waiting batch: today's best new jobs first (the
    /fetch match score, sweep/best.py), then the others newest posting first. `scope` keeps
    only the jobs a /fetch found today or in the last 7 days (SCOPES)."""
    from jobengine.sweep import best

    assert deps.repo is not None
    waiting = _batch_rows(deps)
    rows = [job_row(pid, v) for pid, v in
            deps.repo.query_rows(select_filter("Screen verdict", "Unscreened"))
            if pid not in waiting and v.get("Status") != "Expired"]  # S5: too old
    # FETCH-28: a job that got its full text later than the day it was found is taken by every
    # /screen, whatever its scope.
    full = described(deps.state)
    rows = [r for r in rows if r.page_id in full or in_scope(r, scope, today)]
    ranked = best.scores(deps.state, today) if today else {}
    rows.sort(key=lambda r: r.posted_date or date.min, reverse=True)
    rows.sort(key=lambda r: ranked.get(r.page_id.replace("-", ""), float("-inf")),
              reverse=True)  # stable: equal scores keep the newest first
    return rows


def _label(row: JobRow) -> str:
    return f"{row.company}, {row.role}"


# SCREEN-17 (23 Dec): jobs gate 8 skipped as Fully remote from a quote that may only have
# named a remote option or a benefit (CMT.AI, Dublin) are screened once more, once: they go
# back to Unscreened and to the front of this /screen, whatever its scope. A job whose City
# is Remote is left alone (its board said so; that check needs no AI).
REMOTE_RESCREEN_KEY = "screen.remote_rescreen"  # bot_state: {"done": true}


def remote_rescreen(deps: ScreenDeps) -> list[JobRow]:
    """Once: the Screened rows skipped as Fully remote, set back to Unscreened."""
    assert deps.repo is not None
    if not deps.write or deps.state is None or (deps.state.get(REMOTE_RESCREEN_KEY) or {}).get(
            "done"):
        return []
    out = []
    for pid, values in deps.repo.query_rows(select_filter("Skip reason", fit.FULLY_REMOTE)):
        if values.get("Status") != "Screened" or values.get("Screen verdict") != "Skip" \
                or str(values.get("City") or "") == "Remote":
            continue
        # SCREEN-18: "" clears the select; None was left out of the write by notion_repo
        deps.repo.update(pid, {"Screen verdict": "Unscreened", "Skip reason": ""})
        out.append(job_row(pid, {**values, "Screen verdict": "Unscreened", "Skip reason": ""}))
    deps.state.set(REMOTE_RESCREEN_KEY, {"done": True})
    if out:
        log.info("SCREEN-17: %d jobs skipped as Fully remote are screened again", len(out))
    return out


# SCREEN-18 (23 Dec): the jobs SCREEN-17 screened again (Leaseweb, Dot Collective, two of
# CMT.AI) got their new verdict but kept "Fully remote" as Skip reason: cleared once.
SKIP_REASON_CLEAN_KEY = "screen.skip_reason_clean"  # bot_state: {"done": true}


def _clean_up(step: Callable[[], Any]) -> Any:
    """LOG-21 F (29 Dec): a one-time clean-up never stops the screening. In the new prod table
    Notion refused its filter (no option "Fully remote") and nothing was screened. It is tried
    again at the next /screen."""
    try:
        return step()
    except http.HttpError as exc:
        log.warning("a clean-up before the screening was left out: %s", exc)
        return None


def clean_skip_reasons(deps: ScreenDeps) -> int:
    """Once: an old Skip reason on a job whose verdict is no longer Skip is cleared."""
    assert deps.repo is not None
    if not deps.write or deps.state is None or (deps.state.get(SKIP_REASON_CLEAN_KEY) or {}).get(
            "done"):
        return 0
    cleaned = 0
    for pid, values in deps.repo.query_rows(select_filter("Skip reason", fit.FULLY_REMOTE)):
        if values.get("Screen verdict") in ("Skip", "Unscreened", None, ""):
            continue
        deps.repo.update(pid, {"Skip reason": ""})
        cleaned += 1
    deps.state.set(SKIP_REASON_CLEAN_KEY, {"done": True})
    if cleaned:
        log.info("SCREEN-18: the old Skip reason cleared on %d screened jobs", cleaned)
    return cleaned


# SCREEN-22 (31 Dec): the jobs that wait in /pending were screened before the rules for
# residents, graduates and starters. They are read once more with these free rules only (no AI):
# the other rules had their say, and a job you brought back yourself is not skipped again.
FREE_AGAIN_KEY = "screen.free_again"  # bot_state: {"done": "SCREEN-22"}
FREE_AGAIN = "SCREEN-22"


def free_rules_again(s: Settings, deps: ScreenDeps, today: date) -> list[str]:
    """Once: what changed among the waiting jobs, for the summary."""
    assert deps.repo is not None
    if not deps.write or deps.state is None or (deps.state.get(FREE_AGAIN_KEY) or {}).get(
            "done") == FREE_AGAIN:
        return []
    skipped, reviewed = [], []
    full_min = int(s.screening.get("full_min_chars", FULL_MIN_CHARS))
    for row in pending_rows(deps.repo):
        jd, _kind = description(deps.repo.read_body(row.page_id), full_min)
        label = (fit.RESIDENTS if fit.residents_only(jd, row.country)
                 else fit.GRADUATES if fit.graduates_only(jd) else "")
        if label:
            result = ScreenResult(page_id=row.page_id, verdict="Skip",
                                  skip_reason=fit.skip_reason(label), llm_used=False,
                                  notes=[f"{label} (read again with the new free rules, no AI "
                                         "used)"])
            deps.repo.update(row.page_id, {"Screen verdict": "Skip",
                                           "Skip reason": result.skip_reason})
            skipped.append(_label(row))
        elif fit.early_career(row.role) and row.screen_verdict != "Needs review":
            result = ScreenResult(page_id=row.page_id, verdict="Needs review", llm_used=False,
                                  notes=[EARLY_CAREER_NOTE])
            deps.repo.update(row.page_id, {"Screen verdict": "Needs review"})
            reviewed.append(_label(row))
        else:
            continue
        deps.repo.append_body(row.page_id, [
            f"Screening check ({today.isoformat()}): {result.verdict}. {result.notes[0]}"])
    deps.state.set(FREE_AGAIN_KEY, {"done": FREE_AGAIN})
    return [f"New free rules, waiting jobs now {what}: {'; '.join(names)}"
            for what, names in (("Skip", skipped), ("Needs review", reviewed)) if names]


# FETCH-50 (31 Dec): the rows a job site passed on before the bot knew the site (JSON Resume and
# MexicoDev, both LINKIT's Platform Engineer). Each is read once: a copy of a saved job is skipped
# with a note, else the row gets its real employer.
SITE_ROWS_KEY = "screen.job_site_rows"  # bot_state: {"read": [page ids]}


def real_employers(s: Settings, deps: ScreenDeps, today: date) -> list[str]:
    """The waiting jobs whose Company is a job site, for the summary."""
    from jobengine.sweep import normalize

    assert deps.repo is not None
    if not deps.write or deps.state is None:
        return []
    rules = normalize.Rules.from_config(s.sweep)
    read = list((deps.state.get(SITE_ROWS_KEY) or {}).get("read") or [])
    out, before = [], len(read)
    for row in pending_rows(deps.repo):
        if row.page_id in read or not normalize.is_job_site(
                normalize.canon_company(row.company), rules):
            continue
        read.append(row.page_id)
        text = "\n".join(deps.repo.read_body(row.page_id))
        employer = normalize.employer_in_text(text, row.role, rules)
        if not employer:
            continue
        same = [(pid, v) for pid, v in deps.repo.query_rows(
                    {"property": "Company", "title": {"contains": employer}})
                if pid != row.page_id and v.get("Country") == row.country
                and normalize.near_company(str(v.get("Company")), employer)
                and (normalize.canon_title(str(v.get("Role"))) == normalize.canon_title(row.role)
                     or normalize.one_of_the_titles(row.role, str(v.get("Role"))))]
        if len(same) == 1:
            label = f"{same[0][1].get('Company')}, {same[0][1].get('Role')}"
            deps.repo.update(row.page_id, {"Screen verdict": "Skip", "Skip reason": "Other"})
            note = (f"{row.company} is a job board, not the employer: the same job as the row "
                    f"\"{label}\". Skipped here; the other row keeps the job.")
            out.append(f"{row.company} is a copy of {label}: skipped")
        else:
            deps.repo.update(row.page_id, {"Company": employer, "Dedupe key": normalize.dedupe_key(
                employer, row.role, row.city, row.country or "")})
            note = f"{row.company} is a job board, not the employer: the text names {employer}."
            out.append(f"{row.company} is {employer}: {row.role}")
        deps.repo.append_body(row.page_id, [f"Employer check ({today.isoformat()}): {note}"])
    if len(read) > before:
        deps.state.set(SITE_ROWS_KEY, {"read": read[-200:]})
    return out


def screen_pending(
    s: Settings, deps: ScreenDeps, today: date, progress: Callable[[str], None] | None = None,
    limit: int | None = None, scope: str = SCOPE_ALL,
) -> ScreenSummary:
    """Screen Unscreened rows, newest posting first, up to the daily limit.

    `limit` (the CLI --limit) caps this run instead of what is left of today's limit.
    `scope` (SCOPES): only the jobs found today or in the last 7 days; /screen's default
    is today."""
    summary = ScreenSummary(waiting_scope=WAITING_SCOPE.get(scope, ""))
    if deps.repo is None:
        summary.errors.append("DRY RUN: no Job Opportunities target here, nothing screened")
        return summary
    used = daily.used_today(deps.state, today)
    room = limit if limit is not None else max(0, daily.daily_limit(s) - used)
    again: list[JobRow] = _clean_up(lambda: remote_rescreen(deps)) or []
    _clean_up(lambda: clean_skip_reasons(deps))
    summary.errors += _clean_up(lambda: free_rules_again(s, deps, today)) or []
    summary.errors += _clean_up(lambda: real_employers(s, deps, today)) or []
    every = unscreened_rows(deps, today)
    first = {r.page_id for r in again}
    full = described(deps.state)
    rows = again + [r for r in every if r.page_id not in first
                    and (r.page_id in full or in_scope(r, scope, today))]
    # FETCH-01 (9 Dec): "24 older jobs: /screen week", then /screen week and /screen all
    # screened 0: the older rows were waiting for a description. Only rows a run can screen
    # are offered.
    noted = set(waiting.noted(deps.state))
    taken = {r.page_id for r in rows}
    # SCREEN-08 (14 Dec, full test): "78 older jobs not screened" while /status said 23 to
    # screen: the note also counted LinkedIn and Adzuna jobs that wait for /jd. It counts
    # what /status counts now.
    outside = sum(1 for r in every if r.page_id not in taken and r.page_id not in noted
                  and not waits_for_jd(r, noted))
    if outside:
        summary.errors.append(_outside_note(scope, outside))
    in_batch = len(_batch_rows(deps))
    if in_batch:
        summary.errors.append(f"{in_batch} jobs wait in a half-price batch: /screen collect "
                              "saves them.")
    log.info("%d Unscreened rows, screening at most %d", len(rows), room)
    if room <= 0:
        summary.errors.append(_limit_note(s, used, len(rows), limit))
        return summary
    run = _start(s, deps, today)
    sent = 0  # rows that went to the LLM
    done = 0
    stopped = no_credit = False
    screened = 0  # rows with a result
    workers = max(1, int(s.screening.get("workers", 4)))

    def one(row: JobRow) -> tuple[ScreenResult | None, Exception | None]:
        try:
            return run.screen(row, ("New",)), None
        except (LLMError, http.HttpError) as exc:
            return None, exc

    try:
        pos = 0
        while pos < len(rows) and sent < room and not stopped:
            # One job first (a refused key then costs one call), then `workers` at a time,
            # never more than what is left of today's limit.
            size = 1 if sent == 0 else min(workers, room - sent)
            batch = rows[pos:pos + size]
            pos += len(batch)
            for row, (result, exc) in zip(batch, run_all(one, batch, workers), strict=True):
                done += 1
                if progress and done % 10 == 0:
                    # SCREEN-08: "120 of 44 jobs checked": 44 was what was left of the daily
                    # limit, which counts AI calls only; a free skip or a job that waits for
                    # /jd uses none. The total is the jobs this run looks at.
                    # SCREEN-15 (21 Dec): "(1 of 37 AI screenings)" read as if 36 more were
                    # coming; 37 was only what is left of today's AI limit.
                    progress(f"Screening: {done} of {len(rows)} jobs checked, {sent} sent to "
                             f"the AI so far ({room - sent} left of today's AI limit)")
                # Every other job would fail the same way (a refused key, the month's cap,
                # no credit: P21, one line instead of one error per job).
                if isinstance(exc, LLMCreditError):
                    no_credit = True
                if isinstance(exc, (LLMAuthError, LLMPausedError, LLMCreditError)):
                    if not stopped and not isinstance(exc, LLMCreditError):
                        summary.errors.append(f"Screening stopped: {exc}")
                    stopped = True
                    continue
                if exc is not None or result is None:
                    summary.errors.append(f"Could not screen {_label(row)}: {exc}")
                    continue
                if result.llm_used:  # only rows the AI was asked about count (F27-02)
                    sent += 1
                if result.verdict == "Unscreened":
                    summary.waiting_for_jd += 1
                summary.add(result)
                screened += 1
    finally:
        if deps.write and sent:
            daily.record(deps.state, today, used + sent)
    if no_credit:
        left = len(rows) - screened
        summary.errors.insert(0, f"AI screening stopped: no Anthropic credit, {left} jobs left "
                                 "Unscreened. Add credit in Plans and Billing "
                                 "(console.anthropic.com), then /screen again.")
    if done < len(rows) and not stopped:
        summary.errors.append(_limit_note(s, used + sent, len(rows) - done, limit))
    summary.usage_line = _usage_line(run)
    summary.errors.extend(dict.fromkeys(run.notes))
    if not deps.write:
        summary.errors.append("--no-write: nothing was written")
    return summary


# A Notion page link: notion.so/..., app.notion.com/p/..., www.notion.so/<title>-<32 hex>.
NOTION_PAGE = re.compile(r"https?://(?:[\w-]+\.)?notion\.(?:so|site|com)/\S*?"
                         r"([0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-"
                         r"[0-9a-f]{12})(?![0-9a-f])", re.I)


def find_row(repo: JobsRepo, ref: str) -> JobRow | None:
    """A row by page ID, URL, posting ID (for example linkedin:4012345678), or the job's own
    Notion link."""
    ref = ref.strip()
    notion = NOTION_PAGE.search(ref) if "notion." in ref else None
    if notion:  # the job's own Notion link (Phase 19 A-04, 3 Nov)
        raw = notion.group(1).lower().replace("-", "")
        page_id = f"{raw[:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:]}"
        values = repo.get_values(page_id)
        return job_row(page_id, values) if values else None
    if ref.startswith("http"):
        where = {"property": "URL", "url": {"equals": ref}}
    elif ":" in ref:
        where = {"property": "Posting IDs", "rich_text": {"contains": ref}}
    else:
        values = repo.get_values(ref)
        return job_row(ref, values) if values else None
    for pid, values in repo.query_rows(where):
        if ref.startswith("http") or ref in parse_posting_ids(values.get("Posting IDs")):
            return job_row(pid, values)
    if ref.startswith("http"):
        # The same link with or without tracking parts (utm_..., trk) is the same job
        # (Phase 12 P12-01, 28 Oct: an Adzuna link matched only with its utm part).
        from urllib.parse import urlsplit

        from jobengine.mail.fill import job_link, same_job_key

        wanted = job_link(ref)
        parts = urlsplit(wanted)
        base = f"{parts.netloc}{parts.path}".rstrip("/")
        if wanted and base:
            near = {"property": "URL", "url": {"contains": base}}
            for pid, values in repo.query_rows(near):
                # P8: a trailing slash or a referral code does not make another job either
                if same_job_key(str(values.get("URL") or "")) == same_job_key(ref):
                    return job_row(pid, values)
        # F26-05 (7 Dec, Full test 1 B-06): /fetch replaced the row's Adzuna link with the
        # NoFluffJobs one (a better link), so the Adzuna link no longer found the job. The
        # row keeps the posting ID of every board it came from.
        for posting in link_posting_refs(ref):
            found = find_row(repo, posting)
            if found is not None:
                return found
    return None


ADZUNA_AD = re.compile(r"adzuna\.[a-z.]+/(?:details|land/ad)/(\d+)", re.I)
GREENHOUSE_JOB = re.compile(r"(?:[?&]gh_jid=|greenhouse\.io/[^/?#]+/jobs/)(\d+)", re.I)


def link_posting_refs(url: str) -> list[str]:
    """The posting IDs a job link names ("adzuna:5914998945", "linkedin:4012345678",
    "ats:8349259" for a Greenhouse job), as the sweep saves them in Posting IDs. A LinkedIn
    job that came in an alert mail has "gmail:4012345678" there (JD-01, 14 Dec)."""
    from jobengine.screen.jd_capture import linkedin_posting_id

    refs = [f"adzuna:{m.group(1)}" for m in [ADZUNA_AD.search(url)] if m]
    refs += [f"ats:{m.group(1)}" for m in [GREENHOUSE_JOB.search(url)] if m]
    linkedin = linkedin_posting_id(url)
    if linkedin:
        refs += [linkedin, f"gmail:{linkedin.partition(':')[2]}"]
    return refs


def _outside_note(scope: str, outside: int) -> str:
    wider = "/screen week or /screen all" if scope == "today" else "/screen all"
    return (f"Only the jobs {scope_text(scope)}: {outside} older Unscreened "
            f"job{'s' if outside != 1 else ''} not taken ({wider} for those).")


def _limit_note(s: Settings, used: int, left: int, limit: int | None) -> str:
    cap = (f"this run's limit of {limit}" if limit is not None
           else f"daily limit {daily.daily_limit(s)}")
    return (f"{cap} reached ({used} screened today): {left} Unscreened rows wait for the "
            "next run. /screen <url> screens one job now.")


def screen_one(s: Settings, deps: ScreenDeps, today: date, ref: str) -> ScreenSummary:
    """Re-screen one row whatever its verdict. Status becomes Screened only from New or
    Screened, so a row past Screened never moves backwards."""
    summary = ScreenSummary(waiting_scope="")
    if deps.repo is None:
        summary.errors.append("DRY RUN: no Job Opportunities target here, nothing screened")
        return summary
    row = find_row(deps.repo, ref)
    if row is None:
        summary.errors.append(f"No Job Opportunities row found for {ref}")
        return summary
    run = _start(s, deps, today)
    try:
        result = run.screen(row, ("New", "Screened"))
    except LLMCreditError:  # F26-13 (C-02): one line, not the API's raw text
        summary.errors.append(f"Could not screen {_label(row)}: no Anthropic credit. Add "
                              "credit in Plans and Billing (console.anthropic.com), then "
                              "send it again.")
        return summary
    except (LLMError, http.HttpError) as exc:
        summary.errors.append(f"Could not screen {_label(row)}: {exc}")
        return summary
    # Your ask: counted, never blocked.
    if deps.write and result.llm_used:
        daily.record(deps.state, today, daily.used_today(deps.state, today) + 1)
    if result.verdict == "Unscreened":
        summary.waiting_for_jd += 1
    summary.add(result)
    summary.usage_line = _usage_line(run)
    summary.errors.extend(dict.fromkeys(run.notes))
    if not deps.write:
        summary.errors.append("--no-write: nothing was written")
    return summary


def _usage_line(run: _Run) -> str | None:
    usage = getattr(run.llm, "usage", None)
    return usage.line() if usage is not None else None


def snippet_waits(config: Any) -> bool:
    """Notion Config screening.snippet_waits (default on): snippet-only jobs wait for /jd
    instead of being screened on the snippet (P6, your choice of 4 Dec)."""
    value = config.get("screening.snippet_waits") if config is not None else None
    return str(value or "true").strip().lower() not in ("false", "off", "no", "0")


def snippet_only_url(url: str | None) -> bool:
    """The job's link is still Adzuna's: its description is Adzuna's snippet (the direct-link
    step replaces the link when it finds the company's own page)."""
    from urllib.parse import urlsplit

    return "adzuna." in (urlsplit(url or "").hostname or "").lower()


def pending_rows(repo: JobsRepo) -> list[JobRow]:
    """Rows waiting for your decision: Status Screened and an Apply or Needs review verdict."""
    rows = repo.query_rows({"and": [select_filter("Status", "Screened"),
                                    select_filter("Screen verdict", *REVIEW_VERDICTS)]})
    return [job_row(pid, v) for pid, v in rows]


@dataclass(frozen=True)
class WorkCounts:
    """F26-02 (7 Dec, Full test 1): /next said "312 waiting" to screen and /stats "Unscreened
    328" while /status had New 70, and the jobs waiting for a description were 6, 7, 16 or 17
    depending on the command. One count each, used by every command, with the same words."""

    to_screen: int  # what /screen all screens: Unscreened, not Expired, with a description
    waiting_jd: int  # waiting_for_jd: no description the bot can read, all days
    ready: int  # pending_rows: screened, waiting for your Approve or Skip

    def line(self) -> str:
        return (f"To do: {self.to_screen} to screen (/screen all), {self.waiting_jd} waiting "
                f"for a description (/jd, all days), {self.ready} ready in /pending")


def work_counts(repo: JobsRepo, state: Any = None) -> WorkCounts:
    waiting = {r.page_id for r in waiting_for_jd(repo, state)}
    # FETCH-01 (9 Dec): /status said "4 to screen" and /screen all screened 0: rows a
    # screening run found without a description (noted, any Status) are not "to screen".
    skip = (waiting | set(waiting_noted(state))) - described(state)
    to_screen = sum(1 for pid, v in repo.query_rows(select_filter("Screen verdict", "Unscreened"))
                    if v.get("Status") != "Expired" and pid not in skip)
    return WorkCounts(to_screen, len(waiting), len(pending_rows(repo)))


WAITING_SCOPE = {"today": "found today", "week": "found this week", "all": "all days"}
# Expired, Declined ... no longer wait for /jd. F27-08 (7 Dec, Full test 2 retest): /add on a
# job with only a snippet sets Status Approved while it stays Unscreened; /screen offered
# those 4 jobs at every run ("4 (over the limit)", then "0 screened") because /jd counted only
# New rows. An Approved or Screened row without a description waits for /jd too.
WAITING_STATUSES = (None, "", "New", "Approved", "Screened")


def waiting_noted(state: Any) -> dict[str, str]:
    return waiting.noted(state) if state is not None else {}


def described(state: Any) -> set[str]:
    return waiting.described(state) if state is not None else set()


def waits_for_jd(row: JobRow, noted: set[str] | dict[str, str],
                 full: set[str] | frozenset[str] = frozenset()) -> bool:
    """The row waits for /jd (see waiting_for_jd): one rule for /status and /screen. Never a
    row whose page holds a full description (`full`, FETCH-28)."""
    url = str(row.url or "")
    return row.status in WAITING_STATUSES and row.page_id not in full and (
        (row.board == "LinkedIn" and "linkedin." in url) or row.page_id in noted
        or snippet_only_url(row.url))


def waiting_for_jd(repo: JobsRepo, state: Any = None) -> list[JobRow]:
    """Unscreened rows that wait for /jd: LinkedIn rows (LinkedIn is never fetched) and,
    with `state`, rows whose page gave no description (screen/waiting.py: Pracuj.pl and
    other sites that block the bot). LinkedIn first, then by board."""
    if state is None:
        rows = repo.query_rows({"and": [select_filter("Screen verdict", "Unscreened"),
                                        select_filter("Board", "LinkedIn")]})
        return [job_row(pid, v) for pid, v in rows]
    known, full = waiting.noted_and_described(state)
    # 5 Nov: a LinkedIn row whose own link on the company's site was found (sweep/job_links)
    # has its description: it no longer waits for /jd. LOG-03 (24 Nov): only a New row waits;
    # the 202 jobs set Expired that morning (S5) were still counted (266 against /jd's 50).
    rows = [row for row in (job_row(pid, v) for pid, v in
                            repo.query_rows(select_filter("Screen verdict", "Unscreened")))
            if waits_for_jd(row, known, full)]  # P6: Adzuna snippets too
    return sorted(rows, key=lambda r: (r.board != "LinkedIn", r.board or ""))
