"""The select options the bot filters Job Opportunities on (LOG-21 F, 29 Dec).

Notion answers HTTP 400 to a filter on an option the column does not have. The new prod table
had no Skip reason "Fully remote", so every /screen there ended at its first filter. /health now
compares the options the code filters on with the ones in Notion, not only that Notion answers.
An option the bot writes is made by Notion itself, so only the filters count here."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any


def needed(boards: Iterable[str] = ()) -> dict[str, tuple[str, ...]]:
    """Column -> the options a filter in the code names. `boards`: the alert boards of the
    settings (crossmatch.waiting_boards), whose rows the look-ups ask for."""
    from jobengine.contacts import leftover
    from jobengine.screen import gates
    from jobengine.screen.runner import REVIEW_VERDICTS
    from jobengine.sweep import fit, freehire, job_links
    from jobengine.track import apply_today, expired_check, screen_check

    def once(*groups: Iterable[str]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(name for group in groups for name in group))

    return {
        "Status": once(("New", "Screened", "Applied", apply_today.READY),
                       job_links.OPEN_STATUSES, expired_check.OPEN_STATUSES,
                       expired_check.FETCH_STATUSES, leftover.OPEN_STATUSES,
                       sorted(gates.APPLIED_STATUSES)),
        "Screen verdict": once(("Unscreened",), REVIEW_VERDICTS, screen_check.VERDICTS),
        "Skip reason": (fit.FULLY_REMOTE,),
        "Country": tuple(freehire.COUNTRY_CODES),
        "Board": once(boards),
    }


def missing(schema: Mapping[str, Any],
            wanted: Mapping[str, tuple[str, ...]] | None = None) -> list[str]:
    """"Skip reason: Fully remote" for each option Notion does not have. A column that is not
    a select is named alone."""
    out = []
    columns = schema.get("properties") or {}
    for column, options in (wanted or needed()).items():
        prop = columns.get(column) or {}
        if "select" not in prop:
            out.append(f"{column} (no such select column)")
            continue
        have = {o.get("name") for o in (prop.get("select") or {}).get("options") or []}
        out += [f"{column}: {name}" for name in options if name not in have]
    return out
