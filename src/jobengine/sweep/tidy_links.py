"""FETCH-07 (15 Dec): job rows saved before FETCH-04 (#543) still hold a mail tracking link.

IrishJobs' alert links (click.irishjobs.ie) carry the job's address encrypted. Since #543 a new
row gets the board's search page for its title (gmail_alerts.job_link); the rows saved before
kept the tracking link, in the URL column or in an "Earlier link" line when the company's own
link replaced it. One pass in /fetch tidies them: a URL that is still such a link gets the
search page, and an "Earlier link" line loses the link itself. Nothing is opened: the links
are only read from Notion. A row whose URL is the company's own link keeps it.

The pass runs until it has gone through every row once (Bot State `sweep.tidy_links`); a row
that could not be written is tried at the next /fetch.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from jobengine.notion_repo import JobsRepo, select_filter
from jobengine.sweep.sources.gmail_alerts import SEARCH_PAGES, TRACKING_HOSTS, job_link

log = logging.getLogger("jobengine.sweep")

KEY = "sweep.tidy_links"  # bot_state: {"version": n, "done": true}
VERSION = 1
EARLIER = "Earlier link"
LEFT_OUT = "its mail tracking link, left out (FETCH-07)"


@dataclass
class Result:
    urls: list[str] = field(default_factory=list)  # "Company, Role": URL now the search page
    lines: int = 0  # "Earlier link" lines without the tracking link now
    failed: int = 0


def tracking(url: str | None) -> bool:
    host = (urlsplit(url or "").hostname or "").lower()
    return host.startswith(TRACKING_HOSTS)


def done(state: Any) -> bool:
    value = (state.get(KEY) if state is not None else None) or {}
    return value.get("version") == VERSION and bool(value.get("done"))


def _earlier_lines(repo: JobsRepo, page_id: str) -> int:
    """The "Earlier link (Board): <tracking link>" lines of a page, the link left out."""
    count = 0
    for block_id, text in repo.body_blocks(page_id):
        head, sep, link = text.partition(": ")
        if text.startswith(EARLIER) and sep and tracking(link.strip()):
            repo.replace_blocks(page_id, block_id, [block_id], [f"{head}: {LEFT_OUT}"])
            count += 1
    return count


def run(repo: JobsRepo, state: Any) -> Result:
    """Tidy the rows of the boards with a search page (IrishJobs). Once: see `done`."""
    result = Result()
    if done(state):
        return result
    for board in SEARCH_PAGES:
        for page_id, values in repo.query_rows(select_filter("Board", board)):
            label = f"{values.get('Company')}, {values.get('Role')}"
            try:
                url = str(values.get("URL") or "")
                if tracking(url):
                    new = job_link(board, url, None, str(values.get("Role") or ""))
                    if new != url:
                        repo.update(page_id, {"URL": new})
                        result.urls.append(label)
                result.lines += _earlier_lines(repo, page_id)
            except Exception as exc:  # one row never stops the others; tried again next time
                result.failed += 1
                log.info("tracking link of %s not tidied: %s", label, exc)
    if state is not None and not result.failed:
        state.set(KEY, {"version": VERSION, "done": True})
    if result.urls or result.lines:
        log.info("old tracking links tidied: %d URLs, %d earlier-link lines",
                 len(result.urls), result.lines)
    return result
