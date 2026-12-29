"""Texts for /followups, /status, /sources and /health (spec section 6.2)."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta
from typing import Any

from jobengine.config_store import ConfigStore
from jobengine.safety import contact_lookups
from jobengine.settings import Settings
from jobengine.sweep.runner import LAST_SUMMARY as SWEEP_SUMMARY
from jobengine.track import holiday
from jobengine.track.followup import NOTE as FOLLOWUP_NOTE
from jobengine.track.runner import TrackDeps, last_check_line

SOURCE_SECRETS = {"gmail": ("GMAIL_ALERTS_TOKEN_JSON_m02", "GMAIL_ALERTS_TOKEN_JSON_mm"),
                  "adzuna": ("ADZUNA_APP_ID",
                                                                     "ADZUNA_APP_KEY"),
                  "jooble": ("JOOBLE_API_KEY",), "nofluffjobs": (), "iamexpat": (),
                  "ats": ()}


def _day(value: Any) -> date | None:
    return value.date() if isinstance(value, datetime) else value if isinstance(value, date) \
        else None


def followup_days(deps: TrackDeps, config: ConfigStore) -> int:
    default = int(deps.s.tracking.get("followup_days", 7))
    return config.get_int("followup.days", default) or default


def unsent_drafts(contacts: list[dict[str, Any]]) -> tuple[int, int]:
    drafts = sum(1 for c in contacts if c.get("Status") == "Drafted")
    followups = sum(1 for c in contacts if c.get("Follow-up draft ID")
                    and c.get("Status") in ("Contacted", "Followed up"))
    return drafts, followups


def followups_due(contacts: list[dict[str, Any]], today: date, days: int,
                  ahead: int) -> list[tuple[date, dict[str, Any]]]:
    """Contacted people without a follow-up yet whose follow-up is due by today + ahead."""
    out = []
    for c in contacts:
        last = _day(c.get("Last contacted"))
        if c.get("Status") != "Contacted" or last is None or c.get("Follow-up draft ID"):
            continue
        if FOLLOWUP_NOTE in (c.get("Notes") or ""):
            continue
        due = last + timedelta(days=days)
        if due <= today + timedelta(days=ahead):
            out.append((due, c))
    return sorted(out, key=lambda x: x[0])


def followups_text(deps: TrackDeps, today: date) -> str:
    contacts = [v for _, v in deps.contacts.all_rows()] if deps.contacts else []
    config = deps.config()
    drafted = [c for c in contacts if c.get("Follow-up draft ID")
               and c.get("Status") in ("Contacted", "Followed up")]
    lines = ["Follow-up drafts waiting in Gmail (send them yourself):"]
    lines += [f"- {c.get('Name')} ({c.get('Company')})" for c in drafted] or ["- none"]
    lines.append("Follow-ups due now or in the next 3 days (drafted by the daily check):")
    due = followups_due(contacts, today, followup_days(deps, config), 3)
    lines += [f"- {c.get('Name')} ({c.get('Company')}): due {when.isoformat()}"
              f"{overdue(when, today)}" for when, c in due] or ["- none"]
    return "\n".join(lines)


def overdue(due: date, today: date) -> str:
    """F26-13 (7 Dec, Full test 1 F-02): 4 Nov was listed as "due now or in the next 3 days"
    on 7 Dec with no word that it was a month late."""
    late = (today - due).days
    return f" ({late} day{'s' if late != 1 else ''} overdue)" if late > 0 else ""


def _counts(values: list[dict[str, Any]]) -> str:
    counter = Counter(v.get("Status") or "empty" for v in values)
    return ", ".join(f"{k} {n}" for k, n in sorted(counter.items(), key=lambda kv: -kv[1])) \
        or "none"


def status_lines(deps: TrackDeps, today: date | None = None) -> str:
    jobs = [v for _, v in deps.jobs.query_rows()] if deps.jobs else []
    contacts = [v for _, v in deps.contacts.all_rows()] if deps.contacts else []
    drafts, followups = unsent_drafts(contacts)
    lines = [
        f"Jobs by Status: {_counts(jobs)}",
        f"Contacts by Status: {_counts(contacts)}",
        f"Drafts waiting: {drafts} cold mails, {followups} follow-ups",
        last_check_line(deps.state),
    ]
    back = holiday.active(deps.state, today or date.today())
    if back is not None:  # Phase 22 Q-06: /status shows holiday mode
        lines.append(f"🏖 Holiday mode on until {back:%a %d %b}: {holiday.STOPS}. "
                     "/resume ends it.")
    return "\n".join(lines)


def _secret_set(s: Settings, var: str) -> bool:
    from jobengine.settings import SECRET_VARS

    return bool(getattr(s, SECRET_VARS[var]))


def _mailboxes(s: Settings) -> str:
    """The alert mailboxes with a token ("mailboxes m02, mm"), or the missing names."""
    from jobengine.sweep.sources.gmail_alerts import TOKEN_NAMES, mailboxes

    names = [name for name, _ in mailboxes(s)]
    return f"mailboxes {', '.join(names)}" if names else f"missing {TOKEN_NAMES}"


def sources_text(deps: TrackDeps) -> str:
    s = deps.s
    last = deps.state.get(SWEEP_SUMMARY) or {}
    counts = last.get("sources") or {}
    lines = [f"Sweep sources (last sweep: {last.get('at') or 'never'}):"]
    for name, secrets in SOURCE_SECRETS.items():
        enabled = (s.sweep.get(name) or {}).get("enabled", True)
        if name == "gmail":
            secret = _mailboxes(s)
        elif secrets:
            secret = "secret set" if all(_secret_set(s, v) for v in secrets) else \
                f"missing {', '.join(v for v in secrets if not _secret_set(s, v))}"
        else:
            secret = "no secret needed"
        found = counts.get(name, "-")
        lines.append(f"{name}: {'enabled' if enabled else 'disabled'}, {secret}, last sweep "
                     f"{found} jobs")
    if last:
        lines.append(f"Last sweep: {last.get('new', 0)} new, {last.get('updated', 0)} updated")
    blocked, no_board = last.get("blocked_sites") or [], last.get("no_board_sites") or []
    if blocked or no_board:
        lines.append("Company sites we could not read (put their job board link in Careers "
                     "URL in Target Companies):")
        lines.extend(f"- blocked us: {name}" for name in blocked)
        lines.extend(f"- no job board found: {name}" for name in no_board)
    return "\n".join(lines)


def strategy_line(config: ConfigStore, today: date, state: Any = None, s: Any = None) -> str:
    """The digest's gate line. It reads the date the /fetch gate itself uses (F25-01, 3 Dec):
    outside prod a newer /update stamp in bot_state wins, as in /rules; prod reads Config."""
    from jobengine.sweep.gate import last_update

    updated = last_update(config, state, s)
    days = config.get_int("strategy_refresh_days")
    if updated is None or days is None:
        return "Strategy gate: /fetch is blocked (Config last_strategy_update missing)."
    left = days - (today - updated).days
    if left < 0:
        return "Strategy gate: /fetch is blocked. Run /update."
    return f"Strategy gate: /fetch stays open for {left} more days (then run /update)."


def gemini_line(s: Settings, check: Any) -> str:
    """Where the bot's Gemini calls go and whether Google answers (28 Oct)."""
    from jobengine.llm import gemini_route

    route = gemini_route(s)
    where = {"vertex": "Vertex AI, paid by your Google Cloud credit",
             "gemini api": "Gemini API"}.get(route or "", "")
    try:
        problem = check()
    except Exception as exc:  # report, never raise
        problem = f"not checked ({type(exc).__name__})"
    model = s.force_model if s.force_model and s.force_model.startswith("gemini-") else \
        next((m for m in s.stage_models.values() if m.startswith("gemini-")), "")  # AI-MIX-01
    head = ", ".join(x for x in (model, where) if x)
    return f"{head}: {'OK' if problem is None else problem}" if head else (
        "OK" if problem is None else problem)


def health_text(deps: TrackDeps) -> str:
    return "\n".join(line for line, _ok in health_checks(deps))


def _options_line(deps: TrackDeps) -> list[tuple[str, bool | None]]:
    """LOG-21 F: the select options the bot filters Job Opportunities on are all in Notion."""
    from jobengine import table_options
    from jobengine.sweep import crossmatch

    check = getattr(deps.jobs, "missing_options", None)
    if check is None:
        return []
    try:
        lacks = check(table_options.needed(crossmatch.option_boards(deps.s)))
    except Exception as exc:  # report, never raise
        return [(f"Notion options: not checked ({type(exc).__name__})", False)]
    if lacks:
        return [("Notion options: Job Opportunities lacks " + "; ".join(lacks)
                 + " (add them as options of the column)", False)]
    return [("Notion options: OK", True)]


def health_checks(deps: TrackDeps) -> list[tuple[str, bool | None]]:
    """/health line by line: True a check that passed, False a problem, None information
    (S10: the short /health names the problems and counts the rest)."""
    s = deps.s
    try:
        deps.config()
        notion: tuple[str, bool | None] = ("Notion: OK", True)
    except Exception as exc:  # report, never raise
        notion = (f"Notion: FAILED ({exc})", False)
    lines = [notion, *_options_line(deps)]
    for name in ("alerts", "sender"):
        reason = deps.token_check(name)
        lines.append((f"Gmail {name} token: {'OK' if reason is None else f'FAILED ({reason})'}",
                      reason is None))
    if not s.anthropic_api_key:
        lines.append(("Anthropic key: missing", False))
    else:
        try:
            problem = deps.key_check()
        except Exception as exc:  # report, never raise
            problem = f"not checked ({type(exc).__name__})"
        lines.append((f"Anthropic key: {'OK' if problem is None else problem}", problem is None))
        from jobengine.llm import credit_problem

        credit = credit_problem(deps.state)  # P21: the model list is free, billing is not
        if credit:
            lines.append((f"Anthropic credit: {credit}", False))
    if ((s.force_model or "").startswith("gemini-") or s.vertex_api_key
            or any(m.startswith("gemini-") for m in s.stage_models.values())):
        google = gemini_line(s, deps.gemini_check)
        lines.append((f"Google AI: {google}", google.endswith("OK")))
    if s.deepseek_api_key or any(m.startswith("deepseek-") for m in s.stage_models.values()):
        try:
            problem = deps.deepseek_check()
        except Exception as exc:  # report, never raise
            problem = f"not checked ({type(exc).__name__})"
        lines.append((f"DeepSeek: {'OK' if problem is None else problem}", problem is None))
    lines.append((last_check_line(deps.state), None))
    lines.append((f"Last sweep: {(deps.state.get(SWEEP_SUMMARY) or {}).get('at') or 'never'}",
                  None))
    lines.append((f"Environment: {s.app_env}, DRY_RUN {'on' if s.dry_run else 'off'}", None))
    lines.append((f"Contact lookups: {contact_lookups(s)}", None))
    return lines
