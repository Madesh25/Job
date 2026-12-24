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

FETCH-14 (16 Dec): rows of every board with the job's own city or country at the end of the
title (Solas IT Recruitment "Azure Platform Engineer / Dev Ops Engineer \u2013 Dublin") lose it
the same way (normalize.without_place), and their Dedupe key is built again.

FETCH-16 (21 Dec): rows whose title starts with a lead-in ("De Rijksoverheid zoekt:
Privacy Infrastructure Engineer") lose it (normalize.without_lead_in), and their Dedupe key is
built again.

FETCH-17 (23 Dec): JustJoin IT rows saved as Poland with no city whose link names a place
abroad ("...-porto-devops", "...-ad-dauha-devops") get Skip (reason Other) and a note naming
the place, while still New or Screened (normalize.justjoin_city, the rule new rows follow).

The pass runs until it has gone through every row once (Bot State `sweep.tidy_links`, now
version 6, so it runs once more on DEV); a row that could not be written is tried at the next
/fetch.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from jobengine.notion_repo import JobsRepo, select_filter
from jobengine.sweep.normalize import (
    Rules,
    dedupe_key,
    justjoin_city,
    without_cut,
    without_lead_in,
    without_pay,
    without_place,
)
from jobengine.sweep.sources.gmail_alerts import (
    SEARCH_PAGES,
    TRACKING_HOSTS,
    job_link,
    search_page,
)

log = logging.getLogger("jobengine.sweep")

KEY = "sweep.tidy_links"  # bot_state: {"version": n, "done": true}
VERSION = 6  # 2: FETCH-09; 3: FETCH-10, the pay; 4: FETCH-14; 5: FETCH-16; 6: FETCH-17
EARLIER = "Earlier link"
LEFT_OUT = "its mail tracking link, left out (FETCH-07)"


@dataclass
class Result:
    urls: list[str] = field(default_factory=list)  # "Company, Role": URL now the search page
    lines: int = 0  # "Earlier link" lines without the tracking link now
    titles: list[str] = field(default_factory=list)  # "Company, Role": cut title made whole
    paid: list[str] = field(default_factory=list)  # "Company, Role": the pay left out (FETCH-10)
    placed: list[str] = field(default_factory=list)  # "Company, Role": no place (FETCH-14)
    led: list[str] = field(default_factory=list)  # "Company, Role": no lead-in (FETCH-16)
    abroad: list[str] = field(default_factory=list)  # "Company, Role (place)": FETCH-17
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
    """The new Role and Dedupe key of a row whose title still has the pay (FETCH-10) or the
    job's own place at its end (FETCH-14) or a lead-in at its start (FETCH-16), or {}."""
    role = str(values.get("Role") or "")
    city = str(values.get("City") or "") or None
    country = str(values.get("Country") or "")
    clean = without_place(without_lead_in(without_pay(role)), city, country)
    if clean == role:
        return {}
    return {"Role": clean,
            "Dedupe key": dedupe_key(str(values.get("Company") or ""), clean, city, country)}


ABROAD_NOTE = ("Not in Poland (FETCH-17, {day}): the JustJoin IT link names {place}, not a "
               "Polish city, so this job is outside your target countries. Skipped; if it is "
               "in Poland after all, set the City and Screen verdict back.")
OPEN_STATUSES = ("New", "Screened")


def _abroad(values: dict[str, Any], rules: Rules | None) -> str:
    """The place a saved JustJoin IT row's link names abroad, or "" (FETCH-17)."""
    if rules is None or values.get("Board") != "JustJoin IT" or values.get("City") \
            or values.get("Country") != "Poland" or values.get("Status") not in OPEN_STATUSES \
            or values.get("Screen verdict") == "Skip":
        return ""
    country, _city, place = justjoin_city(str(values.get("URL") or ""), rules)
    return place if country is None else ""


def run(repo: JobsRepo, state: Any, rules: Rules | None = None,
        day: str = "") -> Result:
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
            place = _abroad(values, rules)
            if place:  # FETCH-17: a JustJoin IT job abroad saved as Poland
                repo.update(page_id, {"Screen verdict": "Skip", "Skip reason": "Other"})
                repo.append_body(page_id, [ABROAD_NOTE.format(day=day or "23 Dec",
                                                              place=place.title())])
                result.abroad.append(f"{label} ({place})")
                continue
            props = _unpaid(values)
            if props:
                repo.update(page_id, props)
                role = str(values.get("Role") or "")
                (result.paid if without_pay(role) != role else result.led
                 if without_lead_in(role) != role else result.placed).append(label)
        except Exception as exc:  # tried again at the next /fetch
            result.failed += 1
            log.info("pay in the title of %s not left out: %s", label, exc)
    if state is not None and not result.failed:
        state.set(KEY, {"version": VERSION, "done": True})
    if result.urls or result.lines or result.titles or result.paid or result.placed \
            or result.led or result.abroad:
        log.info("old rows tidied: %d URLs, %d earlier-link lines, %d cut titles, %d titles "
                 "without the pay, %d without the place, %d without a lead-in, %d JustJoin IT "
                 "jobs abroad skipped", len(result.urls), result.lines, len(result.titles),
                 len(result.paid), len(result.placed), len(result.led), len(result.abroad))
    return result
