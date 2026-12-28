"""An Expired job that is open again, and one link in a URL field (FETCH-40 B, 28 Dec).

Sony's Kubernetes Platform Engineer was on the company's own Greenhouse board and /fetch saw
it, but its row stayed Expired and was lost for the user; its URL field held two links joined
with " or ", which no link check can open.

- A row comes back when the company's own job board (source "ats") lists the job and the bot
  had set it Expired: a closed link, a passed end date or too old. Its Status is Screened when
  it has a verdict, else New; its URL becomes the board's link.
- Only for exactly the row's title.
- Never: a job you declined, skipped, applied to or marked expired yourself ("Skip as
  expired", kept in bot_state since 28 Dec; a Status you set in Notion has no Skip reason
  Expired), and one screened Skip.
- A URL field gets one link. Of two links in a saved row, the first that opens stays; the
  others go on the job's page. An Expired row is left until it comes back.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable
from datetime import date, timedelta
from typing import Any

from jobengine import http
from jobengine.sweep.dedupe import IndexRow
from jobengine.sweep.job_links import same_title
from jobengine.sweep.models import Job
from jobengine.sweep.sources.ats import SOURCE as COMPANY_BOARD

log = logging.getLogger("jobengine.sweep")

EXPIRED = "Expired"
BY_YOU_KEY = "expired.by_you"  # bot_state: {"rows": {"<page id>": "2026-12-28"}}
KEEP_DAYS = 365
# bot_state: {"rows": {"<page id>": "<day the company's board last listed it>"}}: jobs that came
# back. The clean-up of old jobs (screen/backlog.py) leaves them while the board lists them;
# without this a job with a short text expired and came back every day.
LISTED_KEY = "expired.reopened"
LISTED_DAYS = 7
MAX_LINK_ROWS = 25  # rows with several links repaired in one /fetch
LINK = re.compile(r"https?://[^\s,;<>\"']+", re.I)


def _same(page_id: str) -> str:
    return page_id.replace("-", "")


def expired_by_you(state: Any) -> set[str]:
    saved = (state.get(BY_YOU_KEY) if state is not None else None) or {}
    return {_same(p) for p in saved.get("rows") or {}}


def note_expired_by_you(state: Any, page_id: str, today: date) -> None:
    """You tapped "Skip as expired": the job never comes back by itself."""
    if state is None:
        return
    first = (today - timedelta(days=KEEP_DAYS)).isoformat()
    rows = {p: d for p, d in ((state.get(BY_YOU_KEY) or {}).get("rows") or {}).items()
            if str(d) >= first}
    state.set(BY_YOU_KEY, {"rows": {**rows, _same(page_id): today.isoformat()}})


def still_listed(state: Any, today: date) -> set[str]:
    """Jobs that came back and that their company's board listed in the last LISTED_DAYS."""
    saved = (state.get(LISTED_KEY) if state is not None else None) or {}
    first = (today - timedelta(days=LISTED_DAYS)).isoformat()
    return {p for p, day in (saved.get("rows") or {}).items() if str(day) >= first}


def note_listed(state: Any, page_ids: Iterable[str], seen: Iterable[str], today: date) -> None:
    """After a /fetch: `page_ids` came back now; an earlier one in `seen` (listed by a company
    board in this /fetch) counts from today again."""
    if state is None:
        return
    before = still_listed(state, today)
    days = (state.get(LISTED_KEY) or {}).get("rows") or {}
    now = {_same(p) for p in page_ids} | (before & {_same(p) for p in seen})
    rows = {**{p: days[p] for p in before}, **dict.fromkeys(now, today.isoformat())}
    if rows != days:
        state.set(LISTED_KEY, {"rows": rows})


def is_listed(page_id: str, listed: set[str]) -> bool:
    return _same(page_id) in listed


def _by_the_bot(row: IndexRow) -> bool:
    """The bot's own "Expired" has the Skip reason Expired. Without one it may be your choice
    (set in Notion, or "Skip as expired" before 8 Nov), so the row stays; but not when its URL
    held several links: no check could open that, so "the posting looks closed" was wrong
    (Sony's row)."""
    return row.skip_reason == EXPIRED or (
        not row.skip_reason and len(links_in(row.url)) > 1)


def props(row: IndexRow, job: Job, by_you: set[str], today: date) -> dict[str, Any]:
    """The Notion values that bring an Expired row back, {} when it stays as it is."""
    if (row.status != EXPIRED or not _by_the_bot(row) or job.source != COMPANY_BOARD
            or not job.url or row.applied or row.verdict == "Skip"
            or _same(row.page_id) in by_you):
        return {}
    if not same_title(job.role, row.role, row.city, job.country):
        return {}  # rows are also matched by a shorter title: not sure enough for this
    screened = row.verdict not in (None, "", "Unscreened")
    out: dict[str, Any] = {"Status": "Screened" if screened else "New", "Skip reason": "",
                           "URL": job.url}
    if row.expires is not None and str(row.expires)[:10] < today.isoformat():
        out["Expires"] = ""  # the passed end date would expire it again at once
    return out


def links_in(value: str | None) -> list[str]:
    """The links in a URL field, each once ("https://a or https://b": two)."""
    found = [link.rstrip(".)") for link in LINK.findall(value or "")]
    return list(dict.fromkeys(found))


def one_link(rows: Iterable[IndexRow], repo: Any, get_page: Callable[[str], Any] | None,
             openable: Callable[[str], bool]) -> int:
    """Rows whose URL field holds several links keep the first that opens (the first one when
    none does); the others are named on the job's page. A site the bot never opens is not
    tried. The number of rows repaired."""
    done = 0
    for row in rows:
        links = links_in(row.url)
        if len(links) < 2 or (row.status == EXPIRED and _by_the_bot(row)):
            continue  # an Expired one gets the board's link when it comes back (props)
        if done >= MAX_LINK_ROWS:
            break
        keep = next((link for link in links if openable(link) and _opens(link, get_page)),
                    links[0])
        try:
            repo.update(row.page_id, {"URL": keep})
            repo.append_body(row.page_id, [f"Also posted at: {link}" for link in links
                                           if link != keep])
        except http.HttpError as exc:
            log.warning("the links of %s were not separated: %s", row.page_id, exc)
            continue
        log.info("%s, %s: one link kept of %d", row.company, row.role, len(links))
        row.url = keep
        done += 1
    return done


def _opens(link: str, get_page: Callable[[str], Any] | None) -> bool:
    if get_page is None:
        return False
    try:
        get_page(link)
    except http.HttpError as exc:
        log.info("link of a row does not open: %s", exc)
        return False
    return True
