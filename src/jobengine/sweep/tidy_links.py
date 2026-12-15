"""FETCH-07 (15 Dec): job rows saved before FETCH-04 (#543) still hold a mail tracking link.

IrishJobs' alert links (click.irishjobs.ie) carry the job's address encrypted. Since #543 a new
row gets the board's search page for its title (gmail_alerts.job_link); the rows saved before
kept the tracking link, in the URL column or in an "Earlier link" line when the company's own
link replaced it. One pass in /fetch tidies them: a URL that is still such a link gets the
search page, and an "Earlier link" line loses the link itself. Nothing is opened: the links
are only read from Notion. A row whose URL is the company's own link keeps it.

FETCH-09 (15 Dec): a row saved before FETCH-08 (#552) with a title the alert mail cut short
("Cloud DevOps Engineer (AWS, EKS, Terr...") gets the clean title in Role and the Dedupe key,
and a search page built from the cut words is built again from the clean title.

FETCH-10 (15 Dec, 11:20 IST): rows of every board saved before FETCH-06 (#547) and FETCH-09
(#554) still have the pay in Role and the Dedupe key: PGGM "Data Platform Engineer - Investment
Management It Infrastructure - <amount> A Month", RevoData "... A Year", TreeHouse "... A
Month" (Adzuna). They get the title without the pay (normalize.without_pay, the rule new rows
follow) and their Dedupe key built again.

The pass runs until it has gone through every row once (Bot State `sweep.tidy_links`, now
version 3, so it runs once more on DEV); a row that could not be written is tried at the next
/fetch.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from jobengine.notion_repo import JobsRepo, select_filter
from jobengine.sweep.normalize import dedupe_key, without_cut, without_pay
from jobengine.sweep.sources.gmail_alerts import (
    SEARCH_PAGES,
    TRACKING_HOSTS,
    job_link,
    search_page,
)

log = logging.getLogger("jobengine.sweep")

KEY = "sweep.tidy_links"  # bot_state: {"version": n, "done": true}
VERSION = 3  # 2: FETCH-09, cut titles; 3: FETCH-10, the pay in old titles
EARLIER = "Earlier link"
LEFT_OUT = "its mail tracking link, left out (FETCH-07)"


@dataclass
class Result:
    urls: list[str] = field(default_factory=list)  # "Company, Role": URL now the search page
    lines: int = 0  # "Earlier link" lines without the tracking link now
    titles: list[str] = field(default_factory=list)  # "Company, Role": cut title made whole
    paid: list[str] = field(default_factory=list)  # "Company, Role": the pay left out (FETCH-10)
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


def _uncut(board: str, values: dict[str, Any], url: str) -> dict[str, Any]:
    """The new Role, Dedupe key and URL of a row with a cut title, or {} (FETCH-09)."""
    role = str(values.get("Role") or "")
    clean = without_cut(role)
    if clean == role:
        return {}
    city = str(values.get("City") or "") or None
    props: dict[str, Any] = {
        "Role": clean,
        "Dedupe key": dedupe_key(str(values.get("Company") or ""), clean, city,
                                 str(values.get("Country") or "")),
    }
    if url and url == search_page(board, role):
        props["URL"] = search_page(board, clean) or url
    return props


def _unpaid(values: dict[str, Any]) -> dict[str, Any]:
    """The new Role and Dedupe key of a row whose title still has the pay, or {} (FETCH-10)."""
    role = str(values.get("Role") or "")
    clean = without_pay(role)
    if clean == role:
        return {}
    city = str(values.get("City") or "") or None
    return {"Role": clean,
            "Dedupe key": dedupe_key(str(values.get("Company") or ""), clean, city,
                                     str(values.get("Country") or ""))}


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
                        url = new
                props = _uncut(board, values, url)
                if props:
                    repo.update(page_id, props)
                    result.titles.append(label)
                result.lines += _earlier_lines(repo, page_id)
            except Exception as exc:  # one row never stops the others; tried again next time
                result.failed += 1
                log.info("tracking link of %s not tidied: %s", label, exc)
    for page_id, values in repo.query_rows(None):  # FETCH-10: every board
        label = f"{values.get('Company')}, {values.get('Role')}"
        try:
            props = _unpaid(values)
            if props:
                repo.update(page_id, props)
                result.paid.append(label)
        except Exception as exc:  # tried again at the next /fetch
            result.failed += 1
            log.info("pay in the title of %s not left out: %s", label, exc)
    if state is not None and not result.failed:
        state.set(KEY, {"version": VERSION, "done": True})
    if result.urls or result.lines or result.titles or result.paid:
        log.info("old rows tidied: %d URLs, %d earlier-link lines, %d cut titles, %d titles "
                 "without the pay", len(result.urls), result.lines, len(result.titles),
                 len(result.paid))
    return result
