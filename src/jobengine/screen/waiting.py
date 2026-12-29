"""Saved jobs whose page gives no description (8 Oct, Phase 6).

LinkedIn is never read, so its Unscreened rows always wait for /jd. Other sites may block the
bot too: Pracuj.pl, IrishJobs and Jobs.ie answer HTTP 403, so their alert jobs are saved
without a description. Your decision (8 Oct): they wait for /jd like LinkedIn jobs.

This bot_state entry remembers those rows ("rows": {page id: a day}), written by the sweep's
backfill (a page that gave nothing: the day it was tried) and by /screen (a row with no
description: the day first seen).
/jd lists LinkedIn rows plus the noted rows that are still Unscreened, and the backfill does
not read a noted row again for RETRY_DAYS, so the same blocked pages are not opened on every
/fetch.
FETCH-19 part D (23 Dec): when the look-up gets better (sweep.job_links LOOKUP_VERSION), those
days are forgotten once, so every waiting row is read again at the next /fetch.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import date, timedelta
from typing import Any

KEY = "jd_waiting"
RETRY_DAYS = 7
KEEP_DAYS = 45
MAX_ROWS = 500


def _days(value: Any, part: str) -> dict[str, str]:
    rows = value.get(part) if isinstance(value, dict) else None
    return {str(k): str(v) for k, v in rows.items()} if isinstance(rows, dict) else {}


def noted(state: Any) -> dict[str, str]:
    """Page id -> ISO day noted. {} without a state."""
    return _days(_saved(state), "rows")


def noted_and_described(state: Any) -> tuple[set[str], set[str]]:
    """The noted rows and the ones with a full description (FETCH-28), with one state read."""
    saved = _saved(state)
    return set(_days(saved, "rows")), set(_days(saved, FULL))


def _saved(state: Any) -> dict[str, Any]:
    value = state.get(KEY) if state is not None else None
    return dict(value) if isinstance(value, dict) else {}


def _day(value: str) -> date | None:
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def note(state: Any, page_ids: Iterable[str], today: date, *, tried: bool = False) -> None:
    """Remember these rows as having no description. `tried` (the backfill read the page):
    the day becomes today; otherwise the first day noted is kept."""
    if state is None:
        return
    rows = noted(state)
    before = dict(rows)
    for page_id in page_ids:
        if tried:
            rows[page_id] = today.isoformat()
        else:
            rows.setdefault(page_id, today.isoformat())
    first = today - timedelta(days=KEEP_DAYS)
    rows = {k: v for k, v in rows.items() if (_day(v) or today) >= first}
    if len(rows) > MAX_ROWS:
        rows = dict(sorted(rows.items(), key=lambda kv: kv[1])[-MAX_ROWS:])
    if rows != before:
        state.set(KEY, {**_saved(state), "rows": rows})


def forget(state: Any, page_ids: Iterable[str]) -> None:
    """The rows got a description: they no longer wait."""
    if state is None:
        return
    rows = noted(state)
    gone = [p for p in page_ids if p in rows]
    if gone:
        state.set(KEY, {**_saved(state), "rows": {k: v for k, v in rows.items()
                                                  if k not in gone}})


def recently_tried(state: Any, today: date, days: int = RETRY_DAYS) -> set[str]:
    """Rows noted less than `days` days ago: the backfill leaves them alone."""
    first = today - timedelta(days=days)
    return {k for k, v in noted(state).items() if (_day(v) or today) > first}


def due_after_new_lookup(state: Any, today: date, version: int) -> int:
    """FETCH-19 part D (23 Dec, T-Mobile: its NoFluffJobs page now gives 2,345 characters,
    but the row was tried less than RETRY_DAYS ago): when the look-up version changed since
    the last /fetch, the tried days are forgotten once (each row stays noted for /jd, its day
    moved back by RETRY_DAYS). Returns how many rows are due again."""
    if state is None:
        return 0
    saved = _saved(state)
    if saved.get("version") == version:
        return 0
    rows = noted(state)
    back = (today - timedelta(days=RETRY_DAYS)).isoformat()
    due = {k: min(v, back) for k, v in rows.items()}
    state.set(KEY, {**saved, "rows": due, "version": version})
    return sum(1 for k in rows if rows[k] > back)


# ---------------------------------------------------------------- jobs that have their text
#
# FETCH-28 (24 Dec, 9 November jobs) and FETCH-32 part B (Thales): a job with a LinkedIn or an
# Adzuna link counted as waiting for /jd whatever its page held, and /screen takes the jobs
# found today only. So a job that got its full text a few days later was in the /jd list, was
# never offered to /screen, and was set Expired after 7 days. The jobs whose page holds a full
# description are remembered here: they do not wait for /jd, every /screen takes them whatever
# the day they were found, and they never expire unscreened.

FULL, LOOKED = "full", "looked"  # parts of the KEY entry: {page id: day}
# FETCH-33 A (28 Dec): the first version counted the bot's own note, so teasers could be in
# the list. When this number goes up, the list is read again once.
RULE, RULE_KEY = 2, "full_rule"
LOOK_AGAIN_DAYS = 7
MAX_LOOKS = 60  # page reads per /fetch; the pages written in this /fetch come first


def described(state: Any) -> set[str]:
    """Page ids of the unscreened jobs whose page holds a full description."""
    return noted_and_described(state)[1]


def _keep(state: Any, saved: dict[str, Any], full: dict[str, str],
          looked: dict[str, str], rule: Any = RULE) -> None:
    """Save the two lists; a described job is no longer noted as waiting. `rule`: the one
    the whole list was read with (an older one stays until /fetch reads the list again)."""
    rows = {k: v for k, v in _days(saved, "rows").items() if k not in full}
    new = {**saved, "rows": rows, FULL: full, LOOKED: looked, RULE_KEY: rule}
    if new != saved:
        state.set(KEY, new)


def mark_described(state: Any, page_ids: Iterable[str], today: date) -> None:
    ids = list(page_ids)
    if state is None or not ids:
        return
    saved = _saved(state)
    full = {**_days(saved, FULL), **{p: today.isoformat() for p in ids}}
    looked = {k: v for k, v in _days(saved, LOOKED).items() if k not in full}
    _keep(state, saved, full, looked, rule=saved.get(RULE_KEY))


def not_described(state: Any, page_id: str, today: date) -> None:
    """SCREEN-20: screening found that the text is only an introduction: the job waits."""
    if state is None:
        return
    saved = _saved(state)
    full = {k: v for k, v in _days(saved, FULL).items() if k != page_id}
    looked = {**_days(saved, LOOKED), page_id: today.isoformat()}
    _keep(state, saved, full, looked, rule=saved.get(RULE_KEY))
    note(state, [page_id], today)


def find_described(state: Any, waiting_ids: list[str], unscreened: set[str],
                   written: set[str], today: date, has_full: Callable[[str], bool]) -> int:
    """At the end of a /fetch: read the pages of the jobs that seem to wait (`waiting_ids`)
    and remember those with a full description. The pages `written` in this /fetch first, then
    the ones never looked at or not for LOOK_AGAIN_DAYS days, at most MAX_LOOKS. Jobs no longer
    `unscreened` are dropped. The number found."""
    if state is None:
        return 0
    saved = _saved(state)
    full = {k: v for k, v in _days(saved, FULL).items() if k in unscreened}
    looked = {k: v for k, v in _days(saved, LOOKED).items() if k in unscreened}
    old: list[str] = []
    if saved.get(RULE_KEY) != RULE:  # every job an older rule put in the list is read again
        old, full, looked = list(full), {}, {}
    since = (today - timedelta(days=LOOK_AGAIN_DAYS)).isoformat()
    todo = [p for p in waiting_ids if p not in full and p not in old]
    todo = [*old, *(p for p in todo if p in written),
            *(p for p in todo if p not in written and looked.get(p, "") <= since)]
    found = 0
    for page_id in todo[:MAX_LOOKS + len(old)]:
        try:
            has = has_full(page_id)
        except Exception:  # Notion did not answer: looked at again next time
            continue
        if has:
            full[page_id] = today.isoformat()
            looked.pop(page_id, None)
            found += 1
        else:
            looked[page_id] = today.isoformat()
    _keep(state, saved, full, looked)
    return found
