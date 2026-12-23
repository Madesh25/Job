"""FETCH-18 step 2 (your decision, 23 Dec): a copy of the job on another public job board, for
reading only.

The rule of 2 Nov ("only the company's own site counts") stays for applying and for ghost
jobs; for reading the description it now has one exception:

- When: only after the company's own site gave nothing for the job (job_links step 1).
- Where: only the boards on the allow list `sweep.job_links.copy_boards`, each with the date
  its terms and robots.txt were checked. It starts with NoFluffJobs, which /fetch reads
  already. A board is never added here without that check.
- Never: LinkedIn, JustJoin IT and every host in fulltext.blocked_hosts. No login, no captcha,
  no way around a block; the board's robots.txt is read and respected at each use.
- How: the board's own public search for the role, then the posting whose company, title
  and country are the row's (an exact title, as everywhere in job_links), an open posting
  with at least screening.full_min_chars characters.
- What is saved: the text, under "Description source: copy on <board>, for reading only".
  The row's URL is never replaced by the copy's link, so auto-apply never opens it: applying
  stays on the company's own site.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote_plus, urlsplit

from jobengine import http

log = logging.getLogger("jobengine.sweep")

NEVER_BOARDS = frozenset({"linkedin", "justjoin it", "justjoin.it"})
NEVER_HOSTS = ("linkedin.", "justjoin.it")
COPY_HEADER = "copy on {board}, for reading only"

PageGetter = Callable[[str], tuple[str, str]]


@dataclass(frozen=True)
class Copy:
    board: str
    url: str
    text: str


def allowed(s: Any) -> list[str]:
    """The boards on the allow list, in order; never LinkedIn or JustJoin IT."""
    cfg = (s.sweep.get("job_links") or {}).get("copy_boards") or []
    names = []
    for item in cfg:
        name = str(item.get("board") if isinstance(item, dict) else item or "").strip()
        if name and name.lower() not in NEVER_BOARDS and name in READERS:
            names.append(name)
    return names


def _blocked(url: str, blocked: tuple[str, ...]) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(h in host for h in NEVER_HOSTS) or bool(blocked) and http.host_in(host, blocked)


def _nofluffjobs(page: PageGetter, company: str, role: str, city: str | None,
                 country: str | None, full_min: int, blocked: tuple[str, ...]) -> Copy | None:
    """NoFluffJobs lists jobs in Poland only: its public search for the role."""
    from urllib.robotparser import RobotFileParser

    from jobengine.sweep import job_links
    from jobengine.sweep.normalize import canon_company
    from jobengine.sweep.sources import nofluffjobs as nfj

    if country != "Poland":
        return None
    url = nfj.SEARCH_URL.format(q=quote_plus(role), page=1)
    try:
        _, robots_text = page(nfj.SITE + "/robots.txt")
        robots = RobotFileParser()
        robots.parse(robots_text.splitlines())
        if not robots.can_fetch(http.PAGE_USER_AGENT, url):
            log.info("copy on NoFluffJobs: robots.txt disallows the search")
            return None
    except http.HttpError:
        pass  # no robots.txt: nothing is disallowed
    try:
        _, text = page(url)
    except http.HttpError as exc:
        log.info("copy on NoFluffJobs not searched for %s: %s", company, exc)
        return None
    want = canon_company(company)
    for job in nfj.postings_from_page(text):
        posting = nfj.to_posting(job)
        if posting is None or canon_company(posting.company) != want:
            continue
        if not job_links.same_title(posting.title, role, city, country):
            continue
        if not job_links.in_place(posting.location_text, city, country):
            continue
        if _blocked(posting.url, blocked):
            continue
        try:
            _, html = page(posting.url)
        except http.HttpError as exc:
            log.info("copy on NoFluffJobs not read %s: %s", posting.url, exc)
            continue
        body = nfj.posting_text(html) or ""
        if len(body) >= full_min:
            return Copy("NoFluffJobs", posting.url, body)
    return None


READERS: dict[str, Callable[..., Copy | None]] = {"NoFluffJobs": _nofluffjobs}


def find(s: Any, page: PageGetter, company: str, role: str, city: str | None,
         country: str | None, full_min: int, blocked: tuple[str, ...] = ()) -> Copy | None:
    """The first copy of the job on an allowed board, or None."""
    for board in allowed(s):
        try:
            found = READERS[board](page, company, role, city, country, full_min, blocked)
        except Exception as exc:  # a board never stops the lookup
            log.info("copy on %s not read for %s: %s", board, company, exc)
            continue
        if found is not None:
            return found
    return None


def blocks(copy: Copy) -> list[str]:
    """The description as screening reads it: the header, then the text."""
    from jobengine import textblocks
    from jobengine.sweep.crossmatch import DESCRIPTION_HEADER
    from jobengine.sweep.dedupe import DESCRIPTION_BLOCK_CHARS, DESCRIPTION_MAX_BLOCKS

    head = f"{DESCRIPTION_HEADER} {COPY_HEADER.format(board=copy.board)} ({copy.url})"
    return [head, *textblocks.chunks(textblocks.tidy(copy.text), DESCRIPTION_BLOCK_CHARS,
                                     DESCRIPTION_MAX_BLOCKS - 1)]
