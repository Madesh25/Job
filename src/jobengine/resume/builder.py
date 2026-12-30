"""Build, preview, finalise (spec sections 2, 7 and 8).

build_resume: plan (LLM, stage tailor) -> integrity gate (with retries) -> fit -> render ->
Resume Log row (one per revision, plan in its body) -> Job Status "Resume built".
finalise: re-render from the stored plan of the approved row, save the PDF (Drive, or out/ in
DRY_RUN), tick Approved. mark_applied: Status "Applied" from "Resume built" only.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from jobengine import http
from jobengine.config_store import ConfigStore
from jobengine.drive_client import Drive, DriveError, FakeDrive, GoogleDrive
from jobengine.llm import FakeLLM, LLMClient, LLMError, make_llm
from jobengine.notion_repo import (
    FakeJobsRepo,
    FakeResumeLogRepo,
    JobsRepo,
    NotionClient,
    ResumeLogRepo,
    find_by_ref,
    jobs_repo_for,
    page_ref,
    resume_log_for,
)
from jobengine.reference import PROVIDERS, Reference
from jobengine.resume import bullet_words, gate
from jobengine.resume.master import (
    MasterError,
    fake_blocks,
    fetch_blocks,
    load_master,
    profile_from_config,
    render_html,
)
from jobengine.resume.models import MasterResume, Plan, PlanRow
from jobengine.resume.plan import JobContext, PlanError, make_plan, parse_plan
from jobengine.resume.render import (
    FitError,
    Measurer,
    RenderError,
    check_measure,
    filename,
    fit,
    measure_html,
    missing_rows,
    render_pdf,
)
from jobengine.resume.sections import SectionError, SectionPlan, SectionRow, fake_rows, load_rows
from jobengine.safety import drive_write_allowed
from jobengine.screen.runner import description
from jobengine.settings import ROOT_DIR, Settings
from jobengine.strategy import tips as tips_mod
from jobengine.strategy.tips import AdoptedTip
from jobengine.sweep.normalize import canon, canon_company

log = logging.getLogger("jobengine.resume")

FIXTURES = ROOT_DIR / "fixtures" / "resume"
BUILDABLE_VERDICTS = ("Apply high", "Apply normal", "Apply low", "Needs review")
BUILDABLE_STATUSES = ("Approved", "Resume built")
CAPTION_MAX = 1024
REFUSED_HINT = ("If you do have it, add it to Skills Inventory (Hands-on or Production) or as an "
                "Active Term Map row, then send the instruction again. Or tap Add anyway to list "
                "it in the skills section and learn it before the interview.")
FORCE_NOTE = (" (The candidate confirms: list the skills named in this request in the most "
              "fitting Technical Skills row even though Skills Inventory and Term Map do not back "
              "them yet; they will learn them before the interview. Never put them in the "
              "experience bullets. Do not refuse this.)")
RULES_FAILED = (
    "Resume could not be built within the rules: {errors}. The job stays Approved; tap "
    "Try again or reply with a correction."
)
APPLY_TEXT = "Resume approved and saved. Apply here: {url}"
# Resume Log `File` of an approved PDF that Google Drive refused, saved in out/ instead (the
# mails attach it from there, mail/drafter.resume_pdf).
LOCAL_PREFIX = "ON THIS COMPUTER: "
DRIVE_FAILED = ("Not saved to Google Drive: {error}\nSaved on this computer instead ({path}); "
                "the mails attach it from there.")
NEWER_TEXT = "A newer revision exists"


@dataclass
class ResumeDeps:
    s: Settings
    config: Callable[[], ConfigStore]
    reference: Callable[[], Reference]
    jobs: JobsRepo | None
    resume_log: ResumeLogRepo | None
    blocks: Callable[[], list[dict[str, Any]]]  # the Resume Build Spec page
    sections: Callable[[], list[SectionRow]]
    llm: Callable[[ConfigStore], LLMClient]
    drive: Callable[[], Drive]
    measure: Measurer = measure_html
    render: Callable[[str], bytes] = render_pdf
    out_dir: Path = ROOT_DIR / "out"
    today: Callable[[], date] = date.today
    write: bool = True  # False: --no-write, render only
    # Adopted strategy tips (strategy/tips.py): Resume and ATS ones go to the tailoring AI.
    tips: Callable[[], list[AdoptedTip]] = lambda: []


@dataclass
class BuildOutcome:
    status: str  # built | existing | refused | failed | correction_refused
    message: str
    job_id: str
    company: str = ""
    role: str = ""
    revision: int | None = None
    log_id: str | None = None
    pdf: bytes | None = None
    filename: str | None = None
    caption: str | None = None
    plan: Plan | None = None
    fill: float | None = None
    changes: list[str] = field(default_factory=list)
    model: str | None = None  # the model that wrote the plan (None: a test client)

    @property
    def ok(self) -> bool:
        return self.status in ("built", "existing")


@dataclass
class FinaliseOutcome:
    status: str  # approved | newer | failed
    message: str
    job_id: str | None = None
    job_url: str | None = None
    file: str | None = None
    latest: BuildOutcome | None = None
    pdf: bytes | None = None  # the approved PDF (the cover letter is written from its text)
    already: bool = False  # approved before (a second tap): nothing is sent again


def short_ref(log_id: str) -> str:
    return "RL-" + page_ref(log_id)


def hex_id(page_id: str) -> str:
    return page_id.replace("-", "")


def notion_id(value: str) -> str:
    """A page ID from a button (32 hex characters) back in the hyphenated UUID form."""
    v = value.strip().lower()
    if re.fullmatch(r"[0-9a-f]{32}", v):
        return f"{v[:8]}-{v[8:12]}-{v[12:16]}-{v[16:20]}-{v[20:]}"
    return value.strip()


# ---------------------------------------------------------------- deps


def fake_deps(
    s: Settings,
    jobs: JobsRepo | None = None,
    out_dir: Path | None = None,
    write: bool = True,
) -> ResumeDeps:
    """Fixtures for Notion, the LLM (unknown keys give the unchanged plan) and Drive."""
    if jobs is None:
        jobs = FakeJobsRepo.from_fixture(FIXTURES / "job_opportunities_seed.json")
    drive = FakeDrive()
    return ResumeDeps(
        s=s,
        config=ConfigStore.fake,
        reference=Reference.fake,
        jobs=jobs,
        resume_log=FakeResumeLogRepo(),
        blocks=fake_blocks,
        sections=fake_rows,
        llm=lambda config: FakeLLM(default={}),
        drive=lambda: drive,
        out_dir=out_dir or ROOT_DIR / "out",
        write=write,
    )


def real_deps(s: Settings, write: bool = True) -> ResumeDeps:
    if not s.notion_token:
        raise MasterError("resume builder cannot run: NOTION_TOKEN missing")
    client = NotionClient(s.notion_token, s)
    page = s.notion_pages.get("resume_build_spec", "")
    return ResumeDeps(
        s=s,
        config=lambda: ConfigStore.load(client, s),
        reference=lambda: Reference.load(client, s),
        jobs=jobs_repo_for(s, client),
        resume_log=resume_log_for(s, client),
        blocks=lambda: fetch_blocks(client, page),
        sections=lambda: load_rows(client, s),
        llm=lambda config: make_llm(s, config),
        drive=lambda: GoogleDrive.from_settings(s),
        write=write,
        tips=lambda: load_tips(s, client),
    )


def load_tips(s: Settings, client: NotionClient) -> list[AdoptedTip]:
    """The adopted strategy tips, or none when the Strategy table cannot be read."""
    from jobengine.notion_repo import page_values, strategy_repo_for

    try:  # the same tables /rules reads: Strategy, plus the DEV copy you adopt tips in
        read_id = s.notion_read.get("strategy", "")
        rows = [(p["id"], page_values(p)) for p in client.query(read_id)] if read_id else []
        repo = strategy_repo_for(s, client)
        if repo is not None and repo.data_source_id != read_id:
            rows += repo.all_rows()
        return tips_mod.adopted(rows)
    except Exception as exc:  # tips are extra: never stop a resume over them
        log.warning("strategy tips not read: %s", exc)
        return []


# ---------------------------------------------------------------- helpers


def _setting(deps: ResumeDeps, config: ConfigStore, key: str, default: float) -> float:
    value = config.get(f"resume.{key}")
    try:
        return float(value) if value else float(deps.s.resume.get(key, default))
    except ValueError:
        return float(deps.s.resume.get(key, default))


def specific_details(body: list[str]) -> list[str]:
    for line in reversed(body):
        if line.startswith("Specific details:"):
            return [d.strip() for d in line.split(":", 1)[1].split(";") if d.strip()]
    return []


def _job_context(page_id: str, values: dict[str, Any], body: list[str]) -> JobContext:
    jd, _ = description(body, full_min=0)
    return JobContext(
        page_id=page_id, company=values.get("Company") or "", role=values.get("Role") or "",
        country=values.get("Country"), jd=jd, specific_details=specific_details(body),
        gaps=values.get("Gaps"),
    )


def _sorted_rows(deps: ResumeDeps, job_id: str) -> list[tuple[str, dict[str, Any]]]:
    assert deps.resume_log is not None
    rows = deps.resume_log.rows_for_job(job_id)
    return sorted(rows, key=lambda r: int(r[1].get("Revision") or 0))


def stored_plan(deps: ResumeDeps, log_id: str, master: MasterResume) -> Plan:
    assert deps.resume_log is not None
    for text in deps.resume_log.read_body(log_id):
        if text.lstrip().startswith("{"):
            return parse_plan(json.loads(text), master)
    raise PlanError("the Resume Log row has no stored plan")


def _file_name(deps: ResumeDeps, config: ConfigStore, job_id: str, values: dict[str, Any]) -> str:
    template = config.get("resume.filename")
    company, role = values.get("Company") or "", values.get("Role") or ""
    if deps.resume_log is not None and deps.jobs is not None:
        mine = canon_company(company)
        for _, row in deps.resume_log.approved_rows():
            for other in row.get("Job") or []:
                if hex_id(other) == hex_id(job_id):
                    continue
                other_values = deps.jobs.get_values(other) or {}
                if canon_company(other_values.get("Company")) == mine:
                    return filename(template, company, role)
    return filename(template, company)


def _skill_lines(skills: list[str]) -> list[str]:
    removed = [s[1:] for s in skills if s.startswith("-")]
    added = [s[1:] for s in skills if s.startswith("+")]
    renamed = [s for s in skills if " -> " in s]
    moved = [s for s in skills if s not in renamed and (s.endswith(" to main table")
                                                       or s.endswith(" to Also worked with"))]
    lines = []
    for name, items, sep in (("Removed", removed, ", "), ("Added", added, ", "),
                             ("Renamed", renamed, "; "), ("Moved", moved, "; ")):
        if items:
            lines.append(f"- {name}: {sep.join(items)}")
    return lines


def added_skills(previous: Plan, ctx: Any) -> list[str]:
    """The skills items the last version added to the master's tables: yours (in Skills
    Inventory) or forced by your "Add anyway"."""
    master_items = {gate.item_key(i) for i in ctx.master.all_items()}
    forced = {gate.item_key(f) for f in previous.forced_skills}
    return [i for r in previous.skills_main + previous.skills_also for i in r.items
            if gate.item_key(i) not in master_items and r.label != gate.FAMILIAR
            and (ctx.reference.lookup(i) or gate.item_key(i) in forced)]


def owned_removed(existing: str | None, reference: Any, forced: list[str]) -> str:
    """The job's Gaps without the skill names that are in your Skills Inventory now (you
    added CDK with "Add skills": it is no longer a gap). Sentences and forced skills stay."""
    from jobengine.screen.models import join_gaps, split_gaps

    keep_forced = {f.casefold() for f in forced}
    return join_gaps([g for g in split_gaps(existing)
                      if g.casefold() in keep_forced or len(g.split()) > 4
                      or not reference.lookup(g)])


def unowned_gaps(gaps: list[str], reference: Reference) -> list[str]:
    """F26-09 (7 Dec, Full test 1 B-08): the resume said "Not in your skills: Golang (modern
    programming language requirement; candidate has Python and Bash)" while your Skills
    Inventory has Go (/keywords: "you have it"): the AI's comment in brackets kept the look-up
    from finding it. Each gap is looked up by its skill name (Golang is Go) and left out when
    you have it. F26-10: only skill names are shown, the AI's comment gone, and a line that
    names no skill ("Experience working with systems in production") is not a gap."""
    from jobengine.screen.models import clean_gaps

    return [skill for skill in clean_gaps(gaps) if not reference.lookup(skill)]


def merge_gaps(existing: str | None, new: list[str]) -> str:
    """The job's Gaps text with the resume's reported gaps added once (case-insensitive)."""
    from jobengine.screen.models import join_gaps, split_gaps

    return join_gaps([*split_gaps(existing), *new])


def order_changes(previous: Plan | None, plan: Plan) -> list[str]:
    """F27-04 (7 Dec, Full test 2 D-10): "put Kubernetes first in the skills" gave version 2
    with "Skills: no changes": a new order is no change against the master. What moved since
    the last version, in a few words ("Kubernetes first in Containers")."""
    if previous is None:
        return []
    out: list[str] = []
    for table, old_rows in ((plan.skills_main, previous.skills_main),
                            (plan.skills_also, previous.skills_also)):
        labels = [r.label.casefold() for r in table]
        old_labels = [r.label.casefold() for r in old_rows]
        if labels and old_labels and labels != old_labels and set(labels) == set(old_labels):
            out.append(f"{table[0].label} row first")
        before = {r.label.casefold(): r for r in old_rows}
        for row in table:
            old = before.get(row.label.casefold())
            if old is None or not row.items or list(row.items) == list(old.items):
                continue
            if row.items[0] != (old.items[0] if old.items else None):
                out.append(f"{row.items[0]} first in {row.label}")
            elif set(row.items) == set(old.items):
                out.append(f"{row.label} reordered")
    return out


def caption(
    revision: int, values: dict[str, Any], fill: float, changes: gate.Changes, plan: Plan,
    log_id: str | None, fill_min: float = 88, fill_max: float = 96, usage: str | None = None,
    since: list[str] | None = None,
) -> str:
    """The preview caption in plain sections (Telegram allows 1024 characters). `usage` is
    the "AI used: ..." line of the build."""
    head = [
        f"Resume for {values.get('Company')}, {values.get('Role')} (version {revision})",
        f"One page, {fill:.1f}% full (the target is {fill_min:g} to {fill_max:g}%)",
    ]
    skills = _skill_lines(changes.skills)
    if changes.familiar:  # RESUME-14
        skills.insert(0, f"- {gate.familiar_line(changes.familiar)}")
    if since:  # F27-04: what your correction moved since the last version
        skills.append(f"- Since version {revision - 1}: {'; '.join(since)}")
    skills = skills or ["- no changes"]
    words = ("no words added" if not changes.words else
             f"{changes.words} word{'s' if changes.words != 1 else ''} added in "
             f"{changes.bullets} bullet{'s' if changes.bullets != 1 else ''}")
    bullets = [f"- {note}" for note in changes.bullet_notes]
    tail = []
    forced = {f.casefold() for f in plan.forced_skills}
    if plan.forced_skills:
        tail.append("Added at your request (learn it before the interview): "
                    + ", ".join(plan.forced_skills))
    gaps = [g for g in plan.gaps_reported if g.casefold() not in forced]
    if gaps:
        tail.append("Not in your skills (saved to the job's Gaps, see /gaps): " + ", ".join(gaps))
    tail += [line for line in changes.lines if line.startswith("Left out")]
    if log_id:
        tail.append(f"Ref {short_ref(log_id)}")
    if usage:
        tail.append(usage)
    tail.append("Reply to this message to change something, or tap a button.")

    def text(detail: list[str], cut: bool) -> str:
        more = [CUT_NOTE] if cut else []
        return "\n".join([*head, "", "Skills", *skills, "", f"Experience: {words}", *detail,
                          *more, "", *tail])

    # RESUME-07 (14 Dec, McKesson): "using Terraform" was added to a bullet about your work and
    # the preview only said "full list in Resume Log". The skills give way first.
    return _fit_caption(text(bullets, False).split("\n"), CAPTION_MAX)[:CAPTION_MAX]


CUT_NOTE = "- ... (full list in Resume Log)"


def _fit_caption(lines: list[str], limit: int) -> str:
    """The caption within `limit`: the skills changes are cut first, from their end, then the
    experience changes, each with the note where the full list is."""
    lines = list(lines)

    def size() -> int:
        return len("\n".join(lines))

    def section(name: str) -> list[int]:
        """The "- " lines under `name`, without the note."""
        start = next((i for i, line in enumerate(lines) if line.startswith(name)), None)
        out: list[int] = []
        for i in range(len(lines) if start is None else start + 1, len(lines)):
            if not lines[i].startswith("- "):
                break
            if lines[i] != CUT_NOTE:
                out.append(i)
        return out

    for name in ("Skills", "Experience: "):
        while size() > limit and (cut := section(name)):
            at = cut[-1]
            if lines[at + 1:at + 2] == [CUT_NOTE]:
                del lines[at]
            else:
                lines[at] = CUT_NOTE
    return "\n".join(lines)


LABEL_ROOM = 16  # "[DEV] " or "[LOCAL] " goes before the caption when it is sent


def with_lines(text: str, extra: list[str]) -> str:
    """ATS-05 (14 Dec, Nasdaq): the preview's `extra` lines (ATS check, Resume match) right
    under its first line, always. They were left out without a word when the list of changes
    was long; now that list gives way, from its end, and the Ref line stays."""
    first, *rest = text.split("\n")
    limit = CAPTION_MAX - LABEL_ROOM
    lines = _fit_caption([first, *extra, *rest], limit).split("\n")

    def size() -> int:
        return len("\n".join(lines))

    over = size() - limit
    if over > 0:  # one very long line ("Not in your skills ..."): shorten that one
        keep = {first, *extra}
        long = max((i for i, line in enumerate(lines) if line not in keep),
                   key=lambda i: len(lines[i]), default=None)
        if long is not None:
            lines[long] = lines[long][:max(0, len(lines[long]) - over - 4)] + " ..."
    return "\n".join(lines)[:CAPTION_MAX]


def body_blocks(plan: Plan, changes: gate.Changes) -> list[tuple[str, ...]]:
    blocks: list[tuple[str, ...]] = [
        ("heading_2", "Plan"),
        ("code", json.dumps(plan.to_json(), indent=1, ensure_ascii=False), "json"),
        ("heading_2", "Changes"),
    ]
    blocks += [("paragraph", line) for line in changes.lines or ["no changes"]]
    blocks += [("heading_2", "Gaps reported"),
               ("paragraph", ", ".join(plan.gaps_reported) or "none")]
    return blocks


@dataclass
class _Context:
    config: ConfigStore
    reference: Reference
    master: MasterResume
    sections: SectionPlan
    values: dict[str, Any]
    fill_min: float
    fill_max: float


def _context(deps: ResumeDeps, job_id: str, values: dict[str, Any]) -> _Context:
    from jobengine.resume import header
    from jobengine.resume.sections import resolve

    config = deps.config()
    master = header.for_job(load_master(deps.blocks(), config), deps.s, config, values)
    sections = resolve(deps.sections(), values.get("Country"), config)
    return _Context(
        config=config, reference=deps.reference(), master=master, sections=sections,
        values=values, fill_min=_setting(deps, config, "fill_min", 88),
        fill_max=_setting(deps, config, "fill_max", 96),
    )


def connector_words(deps: ResumeDeps, config: ConfigStore) -> list[str]:
    """Config resume.gate.connector_words, else the settings default (comma or space list)."""
    raw = config.get("resume.gate.connector_words") or deps.s.resume.get("connector_words")
    words = [w for w in re.split(r"[,\s]+", str(raw or "")) if w]
    return words or sorted(gate.CONNECTOR_WORDS)


def _gate(
    deps: ResumeDeps, ctx: _Context, plan: Plan, allowed: bullet_words.Allowed | None,
) -> list[str]:
    """`allowed`: the words you allowed per bullet (RESUME-11). None for a resume you already
    saw and approve: its words are your decision, only the other rules are checked again."""
    return gate.check(
        ctx.master, plan, ctx.reference, sections=ctx.sections,
        connectors=connector_words(deps, ctx.config),
        max_per_bullet=int(deps.s.resume.get("max_words_per_bullet", 8)),
        max_total=int(deps.s.resume.get("max_words_total", 25)),
        allowed=allowed,
    )


def _render_checked(deps: ResumeDeps, ctx: _Context, plan: Plan) -> tuple[str, bytes, float]:
    """Render a final plan and run the Build Spec checks. Raises RenderError."""
    html = render_html(ctx.master, plan, ctx.sections)
    pdf = deps.render(html)
    m = deps.measure(html)
    errors = check_measure(m, profile_from_config(ctx.config), ctx.fill_min, ctx.fill_max)
    if errors:
        raise RenderError("; ".join(errors))
    return html, pdf, m.fill


def _save_local(deps: ResumeDeps, name: str, pdf: bytes) -> Path:
    deps.out_dir.mkdir(parents=True, exist_ok=True)
    path = deps.out_dir / name
    path.write_bytes(pdf)
    return path


# The out folder is shared with Windows in Docker. On 7 Oct writing the approved PDF there
# waited for ever (the stack stopped in open()), so Approve resume never answered and even
# /restart hung. The copy is only a convenience (the PDF is already in Telegram): it is
# written on its own thread, never over an existing file, and given LOCAL_SAVE_SECONDS.
LOCAL_SAVE_SECONDS = 15.0
STUCK_SAVES: list[str] = []  # files whose save never finished (telegram_bot /restart reads it)


def free_name(folder: Path, name: str) -> str:
    """`name`, or `<stem>_2.pdf`, `_3` ... when a file of that name is already there (it may
    be open in a PDF viewer, which can block a write over it)."""
    stem, dot, ext = name.rpartition(".")
    stem, dot = (stem, dot) if dot else (name, "")
    candidate, n = name, 1
    while (folder / candidate).exists():
        n += 1
        candidate = f"{stem}_{n}{dot}{ext}"
    return candidate


def save_local_bounded(deps: ResumeDeps, name: str, pdf: bytes,
                       seconds: float | None = None) -> tuple[Path | None, str]:
    """(path, "") when saved within `seconds` (LOCAL_SAVE_SECONDS), else (None, why).
    Never raises."""
    import threading

    seconds = LOCAL_SAVE_SECONDS if seconds is None else seconds

    done: list[Path] = []
    failed: list[str] = []

    def write() -> None:
        try:
            deps.out_dir.mkdir(parents=True, exist_ok=True)
            done.append(_save_local(deps, free_name(deps.out_dir, name), pdf))
        except OSError as exc:
            failed.append(str(exc))

    worker = threading.Thread(target=write, name="resume-local-save", daemon=True)
    worker.start()
    worker.join(seconds)
    if done:
        return done[0], ""
    if failed:
        return None, f"could not save it to the out folder ({failed[0]})"
    STUCK_SAVES.append(name)
    log.warning("saving %s to the out folder did not finish in %.0f s; going on without it "
                "(is the folder or the file open in another program?)", name, seconds)
    return None, f"the out folder did not answer in {seconds:.0f} s"


# ---------------------------------------------------------------- build


def _load_job(deps: ResumeDeps, job_id: str) -> tuple[dict[str, Any] | None, str | None]:
    if deps.jobs is None:
        return None, "DRY RUN: no Job Opportunities target here, nothing built."
    values = deps.jobs.get_values(job_id)
    if not values:
        return None, f"No Job Opportunities row {job_id}."
    verdict, status = values.get("Screen verdict"), values.get("Status")
    if verdict not in BUILDABLE_VERDICTS:
        return None, f"No resume for this job: its verdict is {verdict or 'unknown'}."
    if status not in BUILDABLE_STATUSES:
        return None, (f"No resume for this job: its Status is {status or 'empty'}, a resume is "
                      "built only after you approve it in /pending.")
    return values, None


def preview_existing(deps: ResumeDeps, job_id: str) -> BuildOutcome | None:
    """The latest revision for a job, re-rendered from its stored plan, or None."""
    values, refused = _load_job(deps, job_id)
    if deps.resume_log is None or values is None:
        return None
    rows = _sorted_rows(deps, job_id)
    if not rows:
        return None
    log_id, row = rows[-1]
    ctx = _context(deps, job_id, values)
    plan = stored_plan(deps, log_id, ctx.master)
    html, pdf, fill = _render_checked(deps, ctx, plan)
    # A skill in your Skills Inventory is never a gap (Phase 19 A-02: CloudFormation and
    # Datadog were "added" and "not in your skills" in the same preview).
    plan.gaps_reported = unowned_gaps(plan.gaps_reported, ctx.reference)
    changes = gate.summarise(ctx.master, plan)
    revision = int(row.get("Revision") or 1)
    name = (row.get("Resume name") or "").rsplit(" r", 1)[0]
    return BuildOutcome(
        status="existing", message="Latest resume preview.", job_id=job_id,
        company=values.get("Company") or "", role=values.get("Role") or "", revision=revision,
        log_id=log_id, pdf=pdf, filename=name, plan=plan, fill=fill, changes=changes.lines,
        caption=caption(revision, values, fill, changes, plan, log_id, ctx.fill_min,
                        ctx.fill_max),
    )


def build_resume(
    deps: ResumeDeps,
    job_id: str,
    *,
    correction: str | None = None,
    force: bool = False,
    force_terms: list[str] | None = None,
    keywords: list[str] | None = None,
) -> BuildOutcome:
    """Build the next revision. `keywords` (ATS-01): the job's keywords you have (Skills
    Inventory), put in the skills tables when the plan left them out, so the first version
    already names them; a keyword nothing backs is never added. Without `force` (the first
    Approve), an existing build is shown again instead of building another one.

    `force_terms` is your "Add anyway": [] lists the skills named in `correction` although
    they are not backed; named terms are also added to the skills table if the plan left them
    out. Forced skills go in the skills tables only, never in the experience bullets."""
    job_id = notion_id(job_id)
    values, refused = _load_job(deps, job_id)
    if values is None:
        return BuildOutcome(status="refused", message=refused or "", job_id=job_id)
    company, role = values.get("Company") or "", values.get("Role") or ""

    def failed(message: str) -> BuildOutcome:
        log.warning("resume for %s failed: %s", job_id, message)
        return BuildOutcome(status="failed", message=message, job_id=job_id, company=company,
                            role=role)

    try:
        existing = _sorted_rows(deps, job_id) if deps.resume_log is not None else []
        if existing and not force:
            latest = preview_existing(deps, job_id)
            if latest:
                return latest
        ctx = _context(deps, job_id, values)
    except (MasterError, SectionError, PlanError, RenderError) as exc:
        return failed(str(exc))
    except http.HttpError as exc:
        return failed(f"Notion could not be read: {exc}")

    revision = (int(existing[-1][1].get("Revision") or 0) if existing else 0) + 1
    max_revisions = int(_setting(deps, ctx.config, "max_revisions", 5))
    if revision > max_revisions:
        return BuildOutcome(
            status="refused", job_id=job_id, company=company, role=role,
            message=(f"This job already has {max_revisions} revisions. Fix the rules (Skills "
                     "Inventory, Term Map) or skip the job."))

    body = deps.jobs.read_body(job_id) if deps.jobs else []
    job = _job_context(job_id, values, body)
    if not job.jd:
        return failed("No job description on the job page. Paste it with /jd first.")
    previous = None
    if existing:
        try:
            previous = stored_plan(deps, existing[-1][0], ctx.master)
        except PlanError:
            previous = None
    if force_terms is not None and previous is not None:
        # Phase 19 A-03 (3 Nov): "Add skills" after "Add 8 keywords" lost the 8. A rebuild
        # you asked for keeps what the last version added to your skills tables.
        force_terms = list(dict.fromkeys([*force_terms, *added_skills(previous, ctx)]))

    # RESUME-11: a word goes into a bullet only when the bullet's own text backs it, or when
    # you said so: in Config, in an earlier correction for this job, or in this one.
    allowed = bullet_words.merge(
        bullet_words.from_config(ctx.config.get("resume.bullet_tools")
                                 or deps.s.resume.get("bullet_tools"), ctx.master),
        previous.bullet_words if previous is not None else {},
        bullet_words.from_correction(correction, ctx.master, ctx.reference)
        if force_terms is None else {})
    earlier = None
    if previous is not None:  # a version from before the rule: the AI must not copy its words
        earlier = previous.model_copy(deep=True)
        earlier.bullet_edits = [
            e for e in previous.bullet_edits
            if not gate.bullet_errors(
                ctx.master, previous.model_copy(update={"bullet_edits": [e]}), ctx.reference,
                connector_words(deps, ctx.config), allowed=allowed)]

    try:
        llm = deps.llm(ctx.config)
    except LLMError as exc:
        return failed(str(exc))
    retries = int(deps.s.resume.get("gate_retries", 2))
    errors: list[str] = []
    plan: Plan | None = None
    restored: dict[str, list[str]] = {}
    singles: dict[str, list[str]] = {}
    resume_tips = tips_mod.pick(deps.tips(), tips_mod.RESUME, values.get("Country"))
    for attempt in range(retries + 1):
        key = f"{job_id}-r{revision}" + (f"-a{attempt}" if attempt else "")
        try:
            plan = make_plan(llm, ctx.master, job, ctx.reference,
                             correction=(correction or "") + FORCE_NOTE
                             if force_terms is not None else correction,
                             previous=plan or earlier, errors=errors or None, key=key,
                             tips=resume_tips, job_terms=bullet_words.for_the_job(
                                 ctx.master, keywords, ctx.reference, allowed))
        except (LLMError, PlanError) as exc:
            return failed(str(exc))
        plain_names(plan, ctx.master)
        short_labels(plan)
        if not correction or force_terms is not None:  # your own words may take a tool out
            keep_tools(plan, ctx.master, ctx.reference)
        # An "Add skills" tap writes its own correction; only your words can leave a row out.
        restored = restore_rows(plan, ctx.master, correction if force_terms is None else None)
        if not correction:  # a version you change keeps its order
            lead_cloud(plan, job.jd)
        if keywords:
            place_keywords(plan, ctx.reference, keywords)
            plain_names(plan, ctx.master)  # RESUME-13: a keyword added with its long name
        if force_terms is not None:
            plan.correction_refused = None
            force_skills(plan, ctx.master, ctx.reference, correction or "", force_terms)
        rehome(plan, ctx.master, ctx.reference)
        tidy_rows(plan, ctx.master)
        singles = restore_items(plan, ctx.master, correction if force_terms is None else None,
                                previous if correction or force_terms is not None else None)
        if not correction:
            keep_main(plan, ctx.master, keywords or [])
        if plan.correction_refused and not correction:
            # Nothing was asked: on a retry the model sometimes explains its own earlier
            # attempt here. That is not a refusal; the rule check below decides.
            log.info("ignored a refused correction without a correction: %s",
                     plan.correction_refused)
            plan.correction_refused = None
        if plan.correction_refused:
            return BuildOutcome(status="correction_refused", job_id=job_id, company=company,
                                role=role, message=f"Correction not applied: "
                                                   f"{plan.correction_refused}\n{REFUSED_HINT}")
        set_familiar(plan, ctx.master, ctx.reference, job, correction)
        errors = _gate(deps, ctx, plan, allowed)
        if not errors:
            break
        log.info("gate errors (attempt %d): %s", attempt + 1, errors)
        if all(gate.NOT_THERE in e for e in errors):
            break  # RESUME-11: those edits are left out below, no second AI call for them
    left_out: list[str] = []
    if errors and plan is not None:
        # Keep what passed, leave out only what broke a rule (no extra LLM call).
        forced = list(plan.forced_skills)

        def keep_forced(p: Plan) -> list[str]:
            if not correction:
                lead_cloud(p, job.jd)
                keep_main(p, ctx.master, keywords or [])
            if keywords:  # ATS-01: the job's keywords you have, again
                place_keywords(p, ctx.reference, keywords)
                plain_names(p, ctx.master)
            if forced:  # the master's skills tables are back: list the forced skills again
                force_skills(p, ctx.master, ctx.reference, correction or "", forced)
            set_familiar(p, ctx.master, ctx.reference, job, correction)
            return _gate(deps, ctx, p, allowed)

        plan, errors, left_out = salvage(plan, errors, ctx.master, keep_forced)
        if not errors:
            log.info("resume built without the edits that broke a rule: %s", left_out)
    if errors or plan is None:
        return failed(RULES_FAILED.format(errors="; ".join(errors)))

    try:
        fitted = fit(ctx.master, plan, ctx.sections, deps.measure, ctx.fill_min, ctx.fill_max,
                     restored=merged_rows(restored, singles),
                     needed=rows_naming(plan, keywords or []) - set(singles),
                     full_labels=wants_full_words(resume_tips))
        plan = fitted.plan
        plan.bullet_words = bullet_words.used(
            ctx.master, ((e.id, e.text) for e in plan.bullet_edits), allowed)
        errors = _gate(deps, ctx, plan, allowed)
        if errors:
            return failed(RULES_FAILED.format(errors="; ".join(errors)))
        _html, pdf, fill = _render_checked(deps, ctx, plan)
    except FitError as exc:
        return failed(RULES_FAILED.format(errors=str(exc)))
    except RenderError as exc:
        return failed(str(exc))

    # A skill in your Skills Inventory is never a gap (Phase 19 A-02: CloudFormation and
    # Datadog were "added" and "not in your skills" in the same preview).
    plan.gaps_reported = unowned_gaps(plan.gaps_reported, ctx.reference)
    changes = gate.summarise(ctx.master, plan)
    if left_out:
        changes.lines.append("Left out (broke a rule): " + "; ".join(left_out))
    name = _file_name(deps, ctx.config, job_id, values)
    log_id = None
    if deps.write and deps.resume_log is not None:
        evidence = ctx.reference.evidence_for(
            [m.jd_term for m in plan.term_mappings] + [m.used_as for m in plan.term_mappings])
        log_id = deps.resume_log.create({
            "Resume name": f"{name} r{revision}",
            "Date": deps.today(),
            "Job": [job_id],
            "Skills focus": plan.focus.skills,
            "Experience focus": plan.focus.experience,
            "Summary focus": "unchanged",
            "Diff score": changes.diff_score,
            "Page fill": f"{fill:.1f}%",
            "Engine version": f"V16 gm:{ctx.master.version}",
            "Evidence used": evidence,
            "Approved": False,
            "Revision": revision,
        }, body_blocks(plan, changes))
        update: dict[str, Any] = {"Resume": [*(values.get("Resume") or []), log_id]}
        # Forced skills are the ones to learn first, so they stay in Gaps too.
        gaps = merge_gaps(owned_removed(values.get("Gaps"), ctx.reference, plan.forced_skills),
                          [*plan.gaps_reported, *plan.forced_skills])
        if gaps != (values.get("Gaps") or ""):
            update["Gaps"] = gaps  # so /gaps can list what to learn next
        if values.get("Status") in BUILDABLE_STATUSES:
            update["Status"] = "Resume built"
        assert deps.jobs is not None
        deps.jobs.update(job_id, update)
    else:
        path = _save_local(deps, f"{name[:-4]}_r{revision}.pdf", pdf)
        log.info("--no-write: preview saved to %s", path)
    from jobengine.track import day_ledger

    day_ledger.count("resumes")
    return BuildOutcome(
        status="built", message="Resume built.", job_id=job_id, company=company, role=role,
        revision=revision, log_id=log_id, pdf=pdf, filename=name, plan=plan, fill=fill,
        changes=changes.lines,
        caption=caption(revision, values, fill, changes, plan, log_id, ctx.fill_min,
                        ctx.fill_max, usage=_usage_line(llm),
                        since=order_changes(previous, plan) if correction else None),
        model=_model_of(llm),
    )


def _model_of(llm: Any) -> str | None:
    """The resume model of a ModelRouter (the "Rebuild with Claude" button needs it)."""
    from jobengine.resume.plan import STAGE

    model = getattr(llm, "model", None)
    return model(STAGE) if callable(model) else None


def with_claude(deps: ResumeDeps) -> ResumeDeps:
    """The same deps with the resume written by Claude (Config model.resume_rebuild, else
    haiku) instead of the Config model.resume."""
    from dataclasses import replace

    from jobengine.llm import rebuild_model
    from jobengine.resume.plan import STAGE

    def llm(config: ConfigStore) -> LLMClient:
        client = deps.llm(config)
        overrides = getattr(client, "overrides", None)
        if isinstance(overrides, dict):
            overrides[STAGE] = rebuild_model(config)
        return client

    return replace(deps, llm=llm)


def _usage_line(llm: Any) -> str | None:
    usage = getattr(llm, "usage", None)
    return usage.line() if usage is not None else None


# ---------------------------------------------------------------- forced skills


# ATS-01 (9 Dec, final test: ATS 45% on EY, 64% on Online Payment Platform, with "Add
# keywords" offered after the build): the first version names the job's keywords you have.
MAX_KEYWORDS = 10


def place_keywords(plan: Plan, reference: Reference, keywords: list[str]) -> list[str]:
    """Put each of the job's keywords you have (backed by your Skills Inventory or Term Map)
    that the plan left out in the skills row it belongs to. Returns the ones added."""
    added: list[str] = []
    for term in dict.fromkeys(k.strip() for k in keywords if k and k.strip()):
        if len(added) >= MAX_KEYWORDS or not plan.skills_main:
            break
        if not reference.owns_word(term):
            continue  # never a skill you do not have, nor an unticked Term Map word
        present = any(gate.item_key(i) == gate.item_key(term)
                      for r in plan.skills_main + plan.skills_also for i in r.items)
        if present or _shown_as_label(plan, term) or already_shown(plan, term):
            continue
        _place(plan, term, reference)
        added.append(term)
    return added


# RESUME-06 (14 Dec, Funda): the AI wrote skills as the owned terms list does ("AWS EC2, AWS
# VPC, ...", "On-call / incident response (Production)"); your own short names came back next to
# them, so the AWS row said everything twice, and your level stood in the resume.
_LEVEL = re.compile(r"\s*\((?:production|hands-on|learning)\)\s*$", re.I)


# RESUME-13 (29 Dec, Kaizo): the adopted tip "write CI/CD and IaC in full once" was followed in 2
# of 3 resumes, and there the long labels pushed a row off the page. The code does it now: the
# labels are short while the page is fitted, and render.fit writes the full words where they
# fit without taking anything out.
FULL_WORDS_TIP = re.compile(r"continuous (?:integration|delivery)|\(iac\)|full (?:words?|forms?|"
                            r"names?|terms?)|spell\w* out|abbreviation|acronym", re.I)
# RESUME-15 (30 Dec, Kaizo version 3): "CI/CD (Continuous Integration / Continuous Delivery)
# Pipelines" has a word behind the brackets; it stayed long, and the full page lost six tools.
_LONG_LABEL = re.compile(r"\s*\((?:continuous integration[^)]*|iac)\)", re.I)


def wants_full_words(tips: list[str]) -> bool:
    """You adopted the tip about writing CI/CD and Infrastructure as Code in full."""
    return any(FULL_WORDS_TIP.search(t) for t in tips)


def short_labels(plan: Plan) -> None:
    for row in plan.skills_main + plan.skills_also:
        row.label = " ".join(_LONG_LABEL.sub("", row.label).split()) or row.label


NOT_FAMILIAR = re.compile(r"\b(?:remove|drop|delete|without|no|leave out|take out)\b[^.;]*"
                          r"\bfamiliar\b", re.I)


def set_familiar(plan: Plan, master: MasterResume, reference: Reference, job: Any,
                 correction: str | None = None) -> None:
    """RESUME-14 (your rule of 29 Dec): the job's tools that are similar to a skill the resume
    shows, in one row "Familiar with" under "Also worked with", at most 4. The words stay
    "Familiar with": no job in your resume used them, so they leave every other row (not one
    from your Golden Master, nor one you added yourself)."""
    from jobengine.apply.cover import _names

    keep = {gate.item_key(i) for i in (*master.all_items(), *plan.forced_skills)}
    for rows in (plan.skills_main, plan.skills_also):
        for row in rows:
            row.items[:] = [i for i in row.items if gate.item_key(i) in keep
                            or reference.similar_tool(i) is None]
        rows[:] = [r for r in rows if r.items and r.label != gate.FAMILIAR]
    shown = "\n".join([*(f"{r.label}: {', '.join(r.items)}"
                         for r in plan.skills_main + plan.skills_also),
                       *(b.text for b in master.bullets)])
    listed = {gate.item_key(i) for r in plan.skills_main + plan.skills_also for i in r.items}
    tools = []
    for name in reference.similar_in(job.jd, job.role):
        found = reference.similar_tool(name)
        if found is not None and gate.item_key(name) not in listed and _names(
                _LEVEL.sub("", found[1].name), shown):
            tools.append(name)
    if tools and not NOT_FAMILIAR.search(correction or ""):
        plan.skills_also.append(PlanRow(label=gate.FAMILIAR, items=tools[:gate.MAX_FAMILIAR]))


def keep_tools(plan: Plan, master: MasterResume, reference: Reference) -> None:
    """RESUME-13 (Kaizo): "provisioned with Terraform" became "provisioned with Infrastructure
    as Code", and the job asks for both. A tool a bullet of your Golden Master names stays in
    it: next to the wider word, else the bullet stays as you wrote it."""
    names = {part.strip() for name in [*master.all_items(), *(s.name for s in reference.skills)]
             for part in re.split(r" / |[(),]", _LEVEL.sub("", name))}
    tools = {n for n in names if len(n) > 1 and any(ch.isupper() for ch in n)}

    def named(tool: str, text: str) -> bool:
        return bool(re.search(rf"(?<![\w-]){re.escape(tool)}(?![\w-])", text, re.I))

    kept = []
    for edit in plan.bullet_edits:
        bullet = master.bullet(edit.id)
        lost = [t for t in tools if bullet is not None and named(t, bullet.text)
                and not named(t, edit.text)]
        if {t.casefold() for t in lost} == {"terraform"}:
            edit.text, n = re.subn(r"\b(infrastructure[ -]as[ -]code|IaC)\b(?!\s*\()",
                                   r"\1 (Terraform)", edit.text, count=1, flags=re.I)
            if n:
                lost = []
        if lost:
            log.info("resume: %s keeps its own text, the edit took out %s", edit.id,
                     ", ".join(sorted(lost)))
            continue
        kept.append(edit)
    plan.bullet_edits = kept


def _start_of(part: str, home: Any) -> str | None:
    """RESUME-08 (14 Dec, Westinghouse): "GitLab CI" stood next to "GitLab CI/CD" and
    "Kubernetes (kubeadm)" next to "kubeadm self-managed clusters": the start of one item of
    your row `home` is that item. A cloud's name alone ("Azure") is not."""
    row = _words(home.label)
    inner = _inner(part)
    if inner and _words(part.partition("(")[0]) <= row:
        part = inner
    if _words(part) <= row | set(PROVIDERS):
        return None
    start = f"{canon(part)} "
    hits = [own for own in home.items if f"{canon(own)} ".startswith(start)]
    return hits[0] if len(hits) == 1 else None


def plain_names(plan: Plan, master: MasterResume) -> None:
    """Write the skills as your Golden Master does: without the level, and a Skills Inventory
    name for an item of the same row ("AWS ELB / Auto Scaling") as that item ("ELB, Auto
    Scaling"). A name that says more than your item stays."""
    originals = master.skills_main + master.skills_also
    mine = {gate.item_key(i) for i in master.all_items()}

    def yours(item: str, label: str) -> list[str]:
        if gate.item_key(item) in mine:
            return [item]
        home = next((o for o in originals if o.label.casefold() in label.casefold()), None)
        if home is None:
            return [item]
        names: dict[str, str] = {}
        for own in home.items:
            names[canon(own)] = own
            names.setdefault(canon(own.partition("(")[0]), own)  # "Linux (RHEL / Ubuntu)"
        row = _words(home.label)
        found = []
        for part in item.split(" / "):
            inner = _inner(part)
            if inner and _words(part.partition("(")[0]) <= row:
                part = inner  # "Kubernetes (EKS)" in the Kubernetes row
            first, _, rest = part.partition(" ")
            if rest and canon(part) not in names and canon(first) in PROVIDERS \
                    and canon(first) in row:
                part = rest  # "AWS EC2" in "Cloud (AWS)"
            own = names.get(canon(part)) or _start_of(part, home)
            if own is None:
                return [item]
            found.append(own)
        return found

    for row in plan.skills_main + plan.skills_also:
        items: list[str] = []
        for item in row.items:
            for name in yours(_LEVEL.sub("", item), row.label):
                if gate.item_key(name) not in {gate.item_key(i) for i in items}:
                    items.append(name)
        row.items[:] = items


# RESUME-01 (10 Dec, a resume per country): the skills table said "Linux (RHEL / Ubuntu),
# ..., Linux", "Cloud (AWS): EC2, VPC, IAM, ..., AWS, AWS IAM, AWS VPC" and put "Azure (VNet,
# Azure Monitor)" in the CI/CD row next to the Azure row: a keyword went in under its Skills
# Inventory name although the table already showed it in short form.
# RESUME-03 (14 Dec, full test): the AI may leave rows out, and Nasdaq lost Cloud (GCP),
# StepStone and Motorola Cloud (GCP) and Databases, Booking.com GitOps & Registry and every
# database but Oracle. Your rows come back; fit() takes them out again only for lack of room.
def restore_rows(plan: Plan, master: MasterResume, correction: str | None = None,
                 ) -> dict[str, list[str]]:
    """Put back the Golden Master rows the plan left out, and the items of a row it cut to
    less than half. A row your correction names ("remove the Databases row") stays as the
    plan has it. Returns row label -> the items put back."""
    asked = _words(correction or "")
    have = {gate.item_key(i) for r in plan.skills_main + plan.skills_also for i in r.items}
    out: dict[str, list[str]] = {}

    def lost(label: str, items: Any) -> list[str]:
        if asked & _words(label) or any(_words(i) and _words(i) <= asked for i in items):
            return []
        return [i for i in items if gate.item_key(i) not in have]

    def same(label: str) -> Any | None:  # "CI/CD Pipelines" is the "CI/CD" row
        rows = plan.skills_main + plan.skills_also
        return next((r for r in rows if r.label.casefold() == label.casefold()), None) or next(
            (r for r in rows if label.casefold() in r.label.casefold()), None)

    for original in master.skills_main + master.skills_also:
        row = same(original.label)
        if row is None:
            continue
        back = lost(original.label, original.items)
        if 2 * len(back) > len(original.items):
            row.items += back
            out[row.label] = back
    for table, index, row in missing_rows(master, plan):
        back = lost(row.label, row.items)
        if back and same(row.label) is None:
            target = plan.skills_main if table == "main" else plan.skills_also
            row.items = list(back)
            target.insert(min(index, len(target)), row)
            out[row.label] = back
    return out


# RESUME-04 (14 Dec, resume test): the AI also leaves out single skills of a row it keeps: EY
# lost kubeadm, Windows Server, Oracle and MS SQL, IMC Trading Azure DevOps Pipelines, although
# Just Eat Takeaway's page held every skill.
def restore_items(plan: Plan, master: MasterResume, correction: str | None = None,
                  previous: Plan | None = None) -> dict[str, list[str]]:
    """Put back, at the end of its row, each Golden Master skill the plan left out of a row it
    has. A skill the table still shows ("IAM" in "AWS IAM") is not said again, a row or skill
    your correction names stays as the plan has it, and with `previous` (a version you change)
    a skill that version did not show either stays out. Returns row label -> the skills put
    back; fit() takes them out first when the page has no room."""
    asked = _words(correction or "")
    rows = plan.skills_main + plan.skills_also
    originals = master.skills_main + master.skills_also
    out: dict[str, list[str]] = {}
    for original in originals:
        row = next((r for r in rows if r.label.casefold() == original.label.casefold()), None) \
            or next((r for r in rows if gate.identify_row(r, originals) is original), None)
        if row is None or asked & _words(original.label):
            continue
        lost = [i for i in original.items if not already_shown(plan, i)
                and (previous is None or already_shown(previous, i))]
        if not lost or any(_words(i) and _words(i) <= asked for i in original.items):
            continue
        # RESUME-10 (14 Dec): the plan left GitLab CI/CD out, the job's keyword "GitLab CI"
        # went in, and your own name came back next to it. Your name takes its place.
        own_items = {gate.item_key(i) for i in original.items}
        for n, item in enumerate(row.items):
            own = None if gate.item_key(item) in own_items else _start_of(item, original)
            if own in lost:
                row.items[n] = own
                lost.remove(own)
        if not lost:
            continue
        row.items += lost
        out[row.label] = [*out.get(row.label, []), *lost]
    return out


def merged_rows(restored: dict[str, list[str]], singles: dict[str, list[str]],
                ) -> dict[str, list[str]]:
    """What fit() may take out again, the single skills last: it starts from the end."""
    out = {label: list(items) for label, items in restored.items() if label not in singles}
    out.update({label: [*restored.get(label, []), *items] for label, items in singles.items()})
    return out


# RESUME-09 (14 Dec, resume tests): Funda looks for a Site Reliability Engineer and Prometheus,
# Grafana and on-call stood last, under "Also worked with"; PwC asks for Linux first of all and
# got it there too.
def keep_main(plan: Plan, master: MasterResume, keywords: list[str]) -> None:
    """A main row of your Golden Master that names one of the job's keywords stays in the main
    table, at its end when the plan moved it down. "Also worked with" keeps at least a row."""
    asked = rows_naming(plan, keywords)
    for original in master.skills_main:
        row = next((r for r in plan.skills_also
                    if original.label.casefold() in r.label.casefold()), None)
        if row is not None and row.label in asked and len(plan.skills_also) > 1:
            plan.skills_also.remove(row)
            plan.skills_main.append(row)


def rows_naming(plan: Plan, keywords: list[str]) -> set[str]:
    """The labels of the skills rows that name one of the job's keywords."""
    from jobengine.apply import cover

    return {row.label for row in plan.skills_main + plan.skills_also
            if any(cover._names(k, f"{row.label}: {', '.join(row.items)}") for k in keywords)}


def already_shown(plan: Plan, term: str, skip: tuple[int, int] | None = None) -> bool:
    """The skills table already shows `term`, and each name in it ("Kubernetes (AKS)":
    Kubernetes and AKS), as the ATS check finds them, so leaving it out never lowers the score
    nor loses a skill. `skip`: (row, item) not to count."""
    from jobengine.apply import cover

    rows = plan.skills_main + plan.skills_also
    texts: list[str] = []
    for r, row in enumerate(rows):
        items = [item for i, item in enumerate(row.items) if (r, i) != skip]
        texts.append(f"{row.label}: {', '.join(items)}")
    text = "\n".join(texts)
    # RESUME-03: "CI/CD pipelines" is shown by "CI/CD" (its short form is enough), while
    # "Kubernetes (AKS)" needs both names.
    head, _, inner = term.partition("(")
    names = [p.strip(" )") for p in inner.split(",") if p.strip(" )")]
    return cover._named(term, text) or (cover._names(head.strip(), text)
                                        and all(cover._named(n, text) for n in names))


def force_skills(
    plan: Plan, master: MasterResume, reference: Reference, request: str, terms: list[str],
) -> None:
    """Mark as forced the new, unbacked skills items you named in `request`, and add each of
    `terms` that the plan left out to the last main skills row."""
    master_items = {gate.item_key(i) for i in master.all_items()}
    wanted = f" {canon(request)} "
    forced: list[str] = [
        item for row in plan.skills_main + plan.skills_also for item in row.items
        if gate.item_key(item) not in master_items and not reference.lookup(item)
        and f" {canon(item)} " in wanted
    ]
    for term in terms:
        term = term.strip()
        if not term:
            continue
        present = [i for r in plan.skills_main + plan.skills_also for i in r.items
                   if gate.item_key(i) == gate.item_key(term)]
        if not present and _shown_as_label(plan, term):
            continue  # "CI/CD pipelines" is the "CI/CD Pipelines" row itself
        if not present and plan.skills_main:
            _place(plan, term, reference)
            present = [term]
        forced += [i for i in present if gate.item_key(i) not in master_items
                   and not reference.lookup(i)]
    plan.forced_skills = list(dict.fromkeys(forced))


# Phase 23 4-03 (8 Nov): an added keyword went to the last row (Systems & Scripting) although
# it belongs to another one ("Kubernetes (AKS)" next to the Kubernetes items, "CI/CD
# pipelines" is the CI/CD Pipelines row), and the plan moved Azure under GitOps & Registry.
_WORD = re.compile(r"[a-z0-9+#]+")
_SMALL = {"and", "or", "the", "of", "with", "in", "on", "for"}


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(canon(text)) if w not in _SMALL}


def _inner(term: str) -> str | None:
    """"Kubernetes (AKS)" -> "AKS"."""
    match = re.search(r"\(([^()]+)\)\s*$", term)
    return match.group(1).strip() if match else None


def _shown_as_label(plan: Plan, term: str) -> bool:
    key = canon(term)
    return any(canon(r.label) == key for r in plan.skills_main + plan.skills_also)


def _place(plan: Plan, term: str, reference: Reference) -> None:
    """Put an added skill in the row it belongs to: in place of its short form ("AKS" ->
    "Kubernetes (AKS)"), else the row with an item or a label sharing a word with it, else
    the row named like its Skills Inventory category, else the last row."""
    rows = plan.skills_main
    # RESUME-01: "AWS IAM" takes the place of "IAM" in "Cloud (AWS)" rather than repeating it
    # at the end of the row.
    words = _words(term)
    for row in rows:
        for n, item in enumerate(row.items):
            if _words(item) and _words(item) < words <= _words(row.label) | _words(item):
                row.items[n] = term
                return
    inner = _inner(term)
    if inner:
        for row in rows:
            for n, item in enumerate(row.items):
                if gate.item_key(item) == gate.item_key(inner):
                    row.items[n] = term
                    return
    (_row_for(plan, term, reference) or _any_row(rows)).items.append(term)


# ATS-04 (14 Dec, full test): the rows a Skills Inventory category belongs to when its name is
# not in their label ("Dremio, Hadoop" of IMC Trading stood under Systems & Scripting).
CATEGORY_ROWS = {"Data": {"databases", "database", "data"}, "Databases": {"database", "data"},
                 "Monitoring": {"observability"}, "Containers": {"kubernetes"},
                 "IaC": {"infrastructure"}, "OS/Virtualisation": {"systems"}}


# RESUME-13 (Kaizo): Kafka is a Data skill of yours, and it stood under Databases. A tool that
# moves or schedules data is no database: it goes to Systems & Scripting.
NOT_DATABASES = frozenset({"kafka", "airflow", "rabbitmq", "activemq", "flink", "nifi", "kinesis",
                           "pulsar", "dagster", "prefect", "celery", "pubsub", "sqs"})


def _in_databases(row: Any, item: str) -> bool:
    return bool(_words(item) & NOT_DATABASES) and bool(
        _words(row.label) & {"database", "databases"})


def _any_row(rows: list[Any]) -> Any:
    """The row for a skill with no row of its own: Systems & Scripting, else the last one."""
    return next((r for r in rows if {"systems", "scripting"} <= _words(r.label)), rows[-1])


# RESUME-05 (14 Dec, resume test): State Street runs on Microsoft Azure; its resume led with
# Cloud (GCP) and Cloud (AWS) and kept Azure under "Also worked with".
CLOUD_NAMES = {"azure": r"\bazure\b(?!\s+(?:devops|pipelines?|boards|repos|artifacts)\b)",
               "aws": r"\baws\b|\bamazon web services\b",
               "gcp": r"\bgcp\b|\bgoogle cloud\b"}


def main_cloud(jd: str) -> str | None:
    """The cloud the job names most ("azure"), or None when it names none, or two as often
    ("AWS, Azure or Google Cloud"). Azure DevOps is a CI/CD tool, not the cloud."""
    counts = {p: len(re.findall(pattern, jd, re.I)) for p, pattern in CLOUD_NAMES.items()}
    most = max(counts.values())
    named = [p for p, n in counts.items() if n == most]
    return named[0] if most and len(named) == 1 else None


def lead_cloud(plan: Plan, jd: str) -> None:
    """The skills row of the job's main cloud comes before your other clouds, in the main
    table. Only the order changes, no skill is added; without such a row nothing changes."""
    cloud = main_cloud(jd)
    if cloud is None:
        return

    def is_cloud(row: Any, names: set[str]) -> bool:
        label = _words(row.label)
        return bool(label & names) and label <= {"cloud", "microsoft", *PROVIDERS}

    table = next((t for t in (plan.skills_main, plan.skills_also)
                  if any(is_cloud(r, {cloud}) for r in t)), None)
    if table is None or (table is plan.skills_also and len(table) < 2):
        return  # "Also worked with" keeps at least one row
    row = next(r for r in table if is_cloud(r, {cloud}))
    others = [i for i, r in enumerate(plan.skills_main)
              if r is not row and is_cloud(r, set(PROVIDERS))]
    if table is plan.skills_main and (not others or plan.skills_main.index(row) < others[0]):
        return
    table.remove(row)
    plan.skills_main.insert(others[0] if others else len(plan.skills_main), row)


def _other_provider(row: Any, words: set[str]) -> bool:
    """GCP has no place in "Cloud (AWS)"."""
    asked, label = words & set(PROVIDERS), _words(row.label) & set(PROVIDERS)
    return bool(asked and label and not asked & label)


def _row_for(plan: Plan, term: str, reference: Reference) -> Any | None:
    """The row an added skill belongs to, or None when no row is the one."""
    words = _words(term)
    rows = [r for r in plan.skills_main if not _other_provider(r, words)]
    row = _kind_row(rows, term, reference)
    if row is not None:  # ATS-03: "Container orchestration" next to your Kubernetes
        return row
    skill = next((s for s in reference.skills if gate.item_key(s.name) == gate.item_key(term)),
                 None)
    name = (skill.category or "") if skill is not None else ""
    category = _words(name) | CATEGORY_ROWS.get(name, set())
    if words & NOT_DATABASES:
        category = {"systems"}
    also = [r for r in plan.skills_also if not _other_provider(r, words)]
    for test, where in (
            (lambda r: any(words & _words(i) for i in r.items if i != term), rows),
            (lambda r: bool(words & _words(r.label)), rows + also),
            (lambda r: bool(category & _words(r.label)), rows + also)):
        row = next((r for r in where if test(r)), None)
        if row is not None:
            return row
    return None


def rehome(plan: Plan, master: MasterResume, reference: Reference) -> None:
    """ATS-04: a skill the AI added to Systems & Scripting, or to another cloud's row, goes to
    the row it belongs to when the table has one. Golden Master items and the skills you asked
    for stay (tidy_rows sees to the first)."""
    if not plan.skills_main:
        return
    mine = {gate.item_key(i) for i in master.all_items()} | \
        {gate.item_key(f) for f in plan.forced_skills}
    general = _any_row(plan.skills_main)
    for row in plan.skills_main + plan.skills_also:
        for item in list(row.items):
            if gate.item_key(item) in mine or len(row.items) < 2 or not (
                    row is general or _other_provider(row, _words(item))
                    or _in_databases(row, item)):
                continue
            target = _row_for(plan, item, reference) if not _in_databases(row, item) else general
            if target is not None and target is not row:
                row.items.remove(item)
                target.items.append(item)


def _kind_row(rows: list[Any], term: str, reference: Reference) -> Any | None:
    """The row with most of your skills of the kind `term` names ("container orchestration":
    the row of Kubernetes, Helm, Docker), or None when it names no kind."""
    from jobengine.reference import CATEGORY_OF, term_keys

    kind = next((CATEGORY_OF[k] for k in term_keys(term) if k in CATEGORY_OF), None)
    # ATS-04 (14 Dec): the Term Map has rows for "container orchestration" and "configuration
    # management" too, so they went to the last row. Only a skill of that name has its own row.
    backing = reference.lookup(term)
    if kind is None or (backing is not None and backing.kind == "skill"):
        return None
    category = {s.name: s.category for s in reference.skills}

    def count(row: Any) -> int:
        found = (reference.lookup(item) for item in row.items)
        return sum(1 for b in found if b is not None and b.kind == "skill"
                   and category.get(b.name) == kind)

    best = max(rows, key=count, default=None)
    return best if best is not None and count(best) else None


def tidy_rows(plan: Plan, master: MasterResume) -> None:
    """A skill from your Golden Master stays in its Golden Master row when the plan has that
    row (Azure back under Cloud), and an item shown twice is kept once."""
    home = {gate.item_key(i): r.label for r in master.skills_main + master.skills_also
            for i in r.items}
    rows = plan.skills_main + plan.skills_also
    by_label = {gate.item_key(r.label): r for r in rows}
    for row in rows:
        for item in list(row.items):
            label = home.get(gate.item_key(item))
            target = by_label.get(gate.item_key(label)) if label else None
            if target is not None and target is not row and len(row.items) > 2:
                row.items.remove(item)  # never empties a row (the rules need items in it)
                if all(gate.item_key(i) != gate.item_key(item) for i in target.items):
                    target.items.append(item)
    seen: set[str] = set()
    for row in rows:
        kept = []
        for item in row.items:
            if gate.item_key(item) not in seen:
                seen.add(gate.item_key(item))
                kept.append(item)
        row.items[:] = kept
    # RESUME-01: an added item the rest of the table already shows goes (the model adds them
    # too); a Golden Master item, a skill you asked for and a row's last item stay.
    mine = {gate.item_key(i) for i in master.all_items()} | \
        {gate.item_key(f) for f in plan.forced_skills}
    for r, row in enumerate(rows):
        for item in list(row.items):
            if len(row.items) > 1 and gate.item_key(item) not in mine \
                    and already_shown(plan, item, skip=(r, row.items.index(item))):
                row.items.remove(item)


# ---------------------------------------------------------------- salvage

BULLET_ERROR = re.compile(r"^(j\d+b\d+):")


SKILL_ITEM_ERROR = re.compile(
    r"^skills: (['\"])(.+)\1 (?:is a known gap|is only a Learning|is not backed|appears twice)")
SKILL_LABEL_ERROR = re.compile(r"^skills: label (['\"])(.+?)\1 ")


def _salvage_skills(plan: Plan, errors: list[str], master: MasterResume,
                    check: Callable[[Plan], list[str]]) -> tuple[Plan, str]:
    """P7 / F25-20 (4 Dec, ABN AMRO): one skills rule broken dropped every skills change, so
    the Azure job led with AWS and GCP. Now, in this order, the first that passes the rules:
    (1) the plan's table without the items and labels that broke a rule; (2) the master's rows
    in the plan's order; (3) the master's table as it is. The note names the rule."""
    from jobengine.resume import gate

    why = errors[0].removeprefix("skills: ")
    bad_items = {gate.item_key(m.group(2)) for e in errors if (m := SKILL_ITEM_ERROR.match(e))}
    bad_labels = {m.group(2).casefold() for e in errors if (m := SKILL_LABEL_ERROR.match(e))}
    originals = master.skills_main + master.skills_also

    def repaired(rows: list[Any]) -> list[Any]:
        out, seen = [], set()
        for row in rows:
            row = row.model_copy(deep=True)
            if row.label.casefold() in bad_labels:
                original = gate.identify_row(row, originals)
                if original is not None:
                    row.label = original.label
            items = []
            for item in row.items:
                key = gate.item_key(item)
                if key in bad_items and key not in {gate.item_key(i) for i in master.all_items()}:
                    continue
                if key in seen:
                    continue
                seen.add(key)
                items.append(item)
            row.items = items
            if items:
                out.append(row)
        return out

    first = plan.model_copy(deep=True)
    first.skills_main, first.skills_also = repaired(plan.skills_main), repaired(plan.skills_also)
    if not any(e.startswith("skills:") for e in check(first)):
        return first, f"skills items that broke a rule ({why})"

    unchanged = Plan.unchanged(master)

    def in_plan_order(master_rows: list[Any], plan_rows: list[Any]) -> list[Any]:
        place: dict[str, int] = {}
        for i, row in enumerate(plan_rows):
            original = gate.identify_row(row, originals)
            if original is not None:
                place.setdefault(original.label.casefold(), i)
        return sorted(master_rows, key=lambda r: place.get(r.label.casefold(), len(plan_rows)))

    second = plan.model_copy(deep=True)
    second.skills_main = in_plan_order(unchanged.skills_main, plan.skills_main)
    second.skills_also = in_plan_order(unchanged.skills_also, plan.skills_also)
    if not any(e.startswith("skills:") for e in check(second)):
        return second, f"skills changes except the row order ({why})"
    third = plan.model_copy(deep=True)
    third.skills_main, third.skills_also = unchanged.skills_main, unchanged.skills_also
    return third, f"skills changes ({why})"


def salvage(
    plan: Plan, errors: list[str], master: MasterResume, check: Callable[[Plan], list[str]],
) -> tuple[Plan, list[str], list[str]]:
    """After the retries: drop only the parts of the plan that broke a rule.

    1. Skills errors: use the master's skills tables as they are.
    2. Bullet errors: drop the edits of those bullets; keep the others.
    3. Still failing (for example too many words in total): drop every bullet edit.
    Returns the plan, its remaining errors and what was left out."""
    left_out: list[str] = []
    fixed = plan.model_copy(deep=True)
    skill_errors = [e for e in errors if e.startswith("skills:")]
    if skill_errors:
        fixed, note = _salvage_skills(fixed, skill_errors, master, check)
        left_out.append(note)
    bad = {m.group(1) for e in errors if (m := BULLET_ERROR.match(e))}
    if bad:
        fixed.bullet_edits = [e for e in fixed.bullet_edits if e.id not in bad]
        left_out.append("edits to " + ", ".join(sorted(bad)))
    remaining = check(fixed)
    if remaining and fixed.bullet_edits:
        fixed.bullet_edits = []
        left_out.append("all bullet edits")
        remaining = check(fixed)
    return fixed, remaining, left_out


# ---------------------------------------------------------------- finalise and applied


def on_resume_approved(job_page_id: str, resume_log_page_id: str) -> None:
    """Hook for Module 05 (contact lookup). For now it only logs."""
    log.info("resume approved: job %s, resume log %s", job_page_id, resume_log_page_id)


def versions(deps: ResumeDeps, job_id: str) -> list[tuple[str, int]]:
    """(log id, version number) of the job's resumes, the oldest first."""
    if deps.resume_log is None:
        return []
    return [(pid, int(row.get("Revision") or 0)) for pid, row in _sorted_rows(deps, job_id)]


def version_pdf(deps: ResumeDeps, job_id: str, log_id: str) -> bytes:
    """An older version, rendered again from its stored plan."""
    values, refused = _load_job(deps, job_id)
    if values is None:
        raise PlanError(refused or "the job is not there")
    ctx = _context(deps, job_id, values)
    return _render_checked(deps, ctx, stored_plan(deps, log_id, ctx.master))[1]


def bring_back(deps: ResumeDeps, log_id: str) -> tuple[str, int]:
    """RESUME-15: an older version becomes the newest one, with the same plan and no AI call: a
    new Resume Log row, so everything that looks at the newest version finds it. Returns
    (the job's id, the older version's number). A second tap adds no second row."""
    log_id = notion_id(log_id)
    row = deps.resume_log.get(log_id) if deps.resume_log is not None else None
    if not row or not row.get("Job"):
        raise PlanError("that resume is no longer in Resume Log")
    job_id, number = notion_id(row["Job"][0]), int(row.get("Revision") or 0)
    values, refused = _load_job(deps, job_id)
    if values is None:
        raise PlanError(refused or "the job is not there")
    rows = _sorted_rows(deps, job_id)
    ctx = _context(deps, job_id, values)
    plan, newest = stored_plan(deps, log_id, ctx.master), rows[-1]
    if hex_id(newest[0]) == hex_id(log_id) or stored_plan(
            deps, newest[0], ctx.master).to_json() == plan.to_json():
        return job_id, number
    if not deps.write:
        raise PlanError("the Resume Log is not written here")
    revision = int(newest[1].get("Revision") or 0) + 1
    name = str(row.get("Resume name") or "resume.pdf").rsplit(" r", 1)[0]
    kept = {k: row[k] for k in ("Skills focus", "Experience focus", "Summary focus",
                                "Diff score", "Page fill", "Engine version", "Evidence used")
            if row.get(k)}
    new_id = deps.resume_log.create({
        **kept, "Resume name": f"{name} r{revision}", "Date": deps.today(), "Job": [job_id],
        "Approved": False, "Revision": revision},
        body_blocks(plan, gate.summarise(ctx.master, plan)))
    assert deps.jobs is not None
    deps.jobs.update(job_id, {"Resume": [*(values.get("Resume") or []), new_id]})
    log.info("resume of %s: version %d is back as version %d", job_id, number, revision)
    return job_id, number


def finalise(deps: ResumeDeps, log_id: str) -> FinaliseOutcome:
    log_id = notion_id(log_id)
    if deps.resume_log is None or deps.jobs is None:
        return FinaliseOutcome(status="failed", message="DRY RUN: no Resume Log target here.")
    row = deps.resume_log.get(log_id)
    if not row or not row.get("Job"):
        return FinaliseOutcome(status="failed", message="That resume is no longer in Resume Log.")
    job_id = row["Job"][0]
    rows = _sorted_rows(deps, job_id)
    latest_id = rows[-1][0] if rows else log_id
    if hex_id(latest_id) != hex_id(log_id):
        try:
            latest = preview_existing(deps, job_id)
        except (MasterError, SectionError, PlanError, RenderError) as exc:
            return FinaliseOutcome(status="failed", message=str(exc), job_id=job_id)
        return FinaliseOutcome(status="newer", message=NEWER_TEXT, job_id=job_id, latest=latest)
    values = deps.jobs.get_values(job_id) or {}
    url = values.get("URL") or "(no URL on the job)"
    if row.get("Approved"):
        return FinaliseOutcome(status="approved", job_id=job_id, job_url=url, file=row.get("File"),
                               message=APPLY_TEXT.format(url=url), already=True)
    # Each step is logged with its time: Approve resume once hung with nothing in the log.
    started = time.monotonic()
    try:
        log.info("approve resume %s: reading the job and the plan", log_id)
        ctx = _context(deps, job_id, values)
        plan = stored_plan(deps, log_id, ctx.master)
        errors = _gate(deps, ctx, plan, None)
        if errors:
            return FinaliseOutcome(status="failed", job_id=job_id,
                                   message=RULES_FAILED.format(errors="; ".join(errors)))
        log.info("approve resume %s: rendering the final PDF (%.1f s so far)", log_id,
                 time.monotonic() - started)
        _html, pdf, _fill = _render_checked(deps, ctx, plan)
        log.info("approve resume %s: PDF rendered and checked (%.1f s so far)", log_id,
                 time.monotonic() - started)
    except (MasterError, SectionError, PlanError, RenderError) as exc:
        return FinaliseOutcome(status="failed", message=str(exc), job_id=job_id)
    name = (row.get("Resume name") or "resume.pdf").rsplit(" r", 1)[0]
    note = ""
    if drive_write_allowed(deps.s):
        try:
            file_value = deps.drive().upload_pdf(name, pdf)
        except DriveError as exc:
            # 26 Oct: the Drive API was off and Approve resume stopped with nothing sent. The
            # approval goes on with a copy in out/.
            log.warning("approve resume %s: Drive refused the PDF: %s", log_id, exc)
            path, why = save_local_bounded(deps, name, pdf)
            if path is None:
                return FinaliseOutcome(status="failed", message=f"{exc}\nAlso {why}.",
                                       job_id=job_id)
            rel = Path(path.relative_to(ROOT_DIR) if path.is_relative_to(ROOT_DIR) else path)
            file_value = LOCAL_PREFIX + rel.as_posix()
            note = DRIVE_FAILED.format(error=exc, path=rel.as_posix()) + "\n"
    else:
        log.info("approve resume %s: saving the PDF to the out folder", log_id)
        path, why = save_local_bounded(deps, name, pdf)
        if path is None:
            file_value = f"DRY RUN: not saved locally ({why}); the PDF is in Telegram"
            log.warning("DRY RUN: would upload %s to Drive; local copy skipped: %s", name, why)
        else:
            rel = path.relative_to(ROOT_DIR) if path.is_relative_to(ROOT_DIR) else path
            file_value = f"DRY RUN: {Path(rel).as_posix()}"
            log.warning("DRY RUN: would upload %s to Drive, saved to %s instead", name, rel)
    deps.resume_log.update(log_id, {"Approved": True, "File": file_value})
    if values.get("Status") == "Approved":  # F26-01: an approved resume means Resume built
        deps.jobs.update(job_id, {"Status": "Resume built"})
    log.info("approve resume %s: saved and marked approved (%.1f s)", log_id,
             time.monotonic() - started)
    on_resume_approved(job_id, log_id)
    return FinaliseOutcome(status="approved", job_id=job_id, job_url=url, file=file_value,
                           message=note + APPLY_TEXT.format(url=url), pdf=pdf)


def has_approved_resume(deps: ResumeDeps, job_id: str) -> bool:
    if deps.resume_log is None:
        return False
    return any(v.get("Approved") for _, v in deps.resume_log.rows_for_job(job_id))


def mark_applied(deps: ResumeDeps, job_id: str) -> str:
    """"I applied": Status Applied, from Resume built, or from Approved when the job has an
    approved resume (F26-01, 7 Dec: /add on a row with a resume set it back to Approved, and
    I applied answered "Already handled (Status is Approved)")."""
    job_id = notion_id(job_id)
    if deps.jobs is None:
        return "DRY RUN: no Job Opportunities target here."
    values = deps.jobs.get_values(job_id)
    if not values:
        return "That job is no longer in Job Opportunities."
    status = values.get("Status")
    if status == "Approved" and not has_approved_resume(deps, job_id):
        return "No approved resume for this job yet: tap Approve resume under it first."
    if status not in ("Resume built", "Approved"):
        return f"Already handled (Status is {status or 'empty'})."
    today = deps.today()
    deps.jobs.update(job_id, {"Status": "Applied", "Applied date": today,
                              "Last activity date": today})
    job = f"{values.get('Company')}, {values.get('Role')}"
    return f"Marked as applied on {today.isoformat()}: {job}."


def find_log_by_ref(deps: ResumeDeps, ref: str) -> str | None:
    """The Resume Log page for "RL-xxxxxxxx" (notion_repo.page_ref)."""
    match = re.search(r"RL-([0-9a-f]{8})", ref)
    if not match or deps.resume_log is None:
        return None
    return find_by_ref([pid for pid, _ in deps.resume_log.all_rows()], match.group(1))


def job_for_log(deps: ResumeDeps, log_id: str) -> str | None:
    row = deps.resume_log.get(log_id) if deps.resume_log else None
    return (row.get("Job") or [None])[0] if row else None

