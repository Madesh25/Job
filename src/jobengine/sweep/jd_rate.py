"""FETCH-26 parts A and B (24 Dec, your go-live rule): at least 90% of the new jobs need a
correct description. Every /fetch (the afternoon check too) says how far it is:

    Descriptions: 37 of 89 new jobs. Last 7 days: 42%. Go-live needs 90%.

and /jd lists as many waiting jobs as are needed to reach 90%, best first, each with its
link, so you can answer with a company link (FETCH-21).

The count: the new jobs each /fetch saved (they passed every scope rule, so they are jobs for
you), by the day they were found. A job counts as described once its page holds a full
description (screening.full_min_chars). The jobs still without one are kept by page id and
read again at the next /fetch (at most RECHECK pages), because the look-up, a copy board or
your /jd can fill them later. A job deleted from Notion, or skipped as not for you before it
got a description, leaves the count. Days older than DAYS are dropped.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Iterable
from datetime import date, timedelta
from typing import Any

log = logging.getLogger("jobengine.sweep")

KEY = "jd_rate"  # bot_state: {"days": {"2026-12-24": {"full": 3, "without": ["<page id>"]}}}
GOAL = 0.9
DAYS = 7
# 2, FETCH-33 A: the bot's own notes are no part of a description (see recount). 3, SCREEN-20:
# an introduction without requirements is not a full description. 4, FETCH-45 B: each day is
# counted from its own rows (see recount).
RULE = 4
RECOUNT = 200  # pages read by that count in one /fetch; the other days follow at the next
RECHECK = 60  # pages read again per /fetch, the newest days first
MAX_LIST = 30  # /jd never lists more than this many at once


def _days(state: Any) -> dict[str, dict[str, Any]]:
    saved = (state.get(KEY) if state is not None else None) or {}
    return {day: {"full": int(v.get("full") or 0), "without": list(v.get("without") or [])}
            for day, v in (saved.get("days") or {}).items() if isinstance(v, dict)}


def _window(days: dict[str, dict[str, Any]], today: date) -> dict[str, dict[str, Any]]:
    first = (today - timedelta(days=DAYS - 1)).isoformat()
    return {day: v for day, v in days.items() if first <= day <= today.isoformat()}


def _save(state: Any, days: dict[str, dict[str, Any]], rule: int | None = None) -> None:
    if state is not None:
        saved = state.get(KEY) or {}
        more = {k: saved[k] for k in ("recounting", "recounted") if k in saved and not rule}
        rule = rule or saved.get("rule")
        state.set(KEY, {"days": days, **({"rule": rule} if rule else {}), **more})


def _same(a: str, b: str) -> bool:
    return a.replace("-", "") == b.replace("-", "")


def record(state: Any, today: date, full: int, without: Iterable[str]) -> None:
    """This /fetch's new jobs: `full` with a description, `without` (page ids) without."""
    days = _window(_days(state), today)
    day = days.setdefault(today.isoformat(), {"full": 0, "without": []})
    day["full"] += full
    day["without"] = list(dict.fromkeys([*day["without"], *without]))
    _save(state, days)


def recheck(state: Any, today: date, has_full: Callable[[str], bool | None],
            limit: int = RECHECK) -> int:
    """Read the jobs still without a description again: `has_full(page_id)` is True (it has
    one now), False (still none) or None (gone from Notion, or skipped as not for you).
    The newest days first, at most `limit` pages. The number that got one."""
    days = _window(_days(state), today)
    found = read = 0
    for day in sorted(days, reverse=True):
        kept = []
        for page_id in days[day]["without"]:
            if read >= limit:
                kept.append(page_id)
                continue
            read += 1
            try:
                now = has_full(page_id)
            except Exception as exc:  # Notion did not answer: read again next time
                log.info("description of %s not read again: %s", page_id, exc)
                kept.append(page_id)
                continue
            if now:
                days[day]["full"] += 1
                found += 1
            elif now is False:
                kept.append(page_id)
        days[day]["without"] = kept
    _save(state, days)
    return found


def recount(state: Any, today: date, new_rows: Callable[[str], Iterable[str]],
            has_full: Callable[[str], bool | None]) -> set[str]:
    """Once after RULE goes up, each saved day is counted again from its own rows, the newest
    day first. `new_rows(day)`: page ids of the jobs found that day; `has_full` as in recheck.

    FETCH-45 B (prod, 29 Dec: "9% (8 of 86)" while 34 had a description): the count before
    took 1 from "full" for each row without a description, also for rows that were never in the
    count. A day is never corrected by subtracting now. A day with a page that did not answer
    keeps its numbers. Returns the days counted in this run: today's holds this run's new jobs
    already, so they are not recorded once more."""
    saved = (state.get(KEY) if state is not None else None) or {}
    if state is None or saved.get("rule") == RULE:
        return set()
    days = _window(_days(state), today)
    done = set(saved.get("recounted") or []) if saved.get("recounting") == RULE else set()
    counted: set[str] = set()
    read = 0
    for day in sorted(days, reverse=True):
        if day in done:
            continue
        rows = list(new_rows(day))
        if read and read + len(rows) > RECOUNT:
            break
        read += len(rows)
        done.add(day)
        full, without = 0, []
        try:
            for page_id in rows:
                now = has_full(page_id)
                if now:
                    full += 1
                elif now is False:
                    without.append(page_id)
        except Exception as exc:
            log.info("the jobs of %s were not counted again: %s", day, exc)
            continue
        if rows:
            days[day] = {"full": full, "without": without}
            counted.add(day)
    if done >= set(days):
        _save(state, days, RULE)
    else:
        state.set(KEY, {"days": days, "rule": saved.get("rule"), "recounting": RULE,
                        "recounted": sorted(done)})
    return counted


def mark_without(state: Any, page_id: str, today: date) -> None:
    """SCREEN-20: a job counted as described has only an introduction. It is counted on the
    newest day that has a described job (the day it was found is not saved for one job)."""
    days = _window(_days(state), today)
    if any(_same(p, page_id) for v in days.values() for p in v["without"]):
        return
    for day in sorted(days, reverse=True):
        if days[day]["full"]:
            days[day]["full"] -= 1
            days[day]["without"].append(page_id)
            _save(state, days)
            return


def mark_full(state: Any, page_id: str) -> None:
    """A description was saved by hand (/jd): the job counts as described at once."""
    days = _days(state)
    for value in days.values():
        if any(_same(p, page_id) for p in value["without"]):
            value["without"] = [p for p in value["without"] if not _same(p, page_id)]
            value["full"] += 1
            _save(state, days)
            return


def counts(state: Any, today: date) -> tuple[int, int]:
    """(described, all) new jobs of the last DAYS days."""
    days = _window(_days(state), today)
    full = sum(v["full"] for v in days.values())
    return full, full + sum(len(v["without"]) for v in days.values())


def percent(full: int, total: int) -> int:
    return math.floor(100 * full / total) if total else 0


def needed(full: int, total: int, goal: float = GOAL) -> int:
    """How many more described jobs reach the goal."""
    return max(0, math.ceil(goal * total - full - 1e-9)) if total else 0


def line(new_full: int, new_checked: int, full7: int, total7: int) -> str:
    """The /fetch line: this run's new jobs, then the last 7 days against the 90% line."""
    head = f"Descriptions: {new_full} of {new_checked} new jobs."
    if not total7:
        return f"{head} Go-live needs {round(GOAL * 100)}%."
    rate = percent(full7, total7)
    more = needed(full7, total7)
    tail = (f" {more} more with a description reach it (/jd lists them)." if more
            else " The go-live line is reached.")
    return (f"{head} Last {DAYS} days: {rate}% ({full7} of {total7}). Go-live needs "
            f"{round(GOAL * 100)}%.{tail}")
