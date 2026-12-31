"""Find the real application form of a job before Approve, and say who fills it (APPLY-25, your
decision of 29 Dec: "If the bot can do it by itself, let it do it by itself. If it can't, let me
do that.").

- Autopilot: the form is on a system the bot fills (FILLABLE), or on a company site whose form a
  dry run filled completely.
- Assisted: the form needs your own account or refuses the bot (Workday, SmartRecruiters,
  SuccessFactors ...): you log in, the bookmark fills, you check and submit.
- By hand: no form found, only a job board; or a company page whose form was never tried. The queue
  tries such a page once: filled completely it is Autopilot from then on, blocked it is Assisted.

After a /screen each new job for /pending is looked at once (at most MAX_JOBS and MAX_SECONDS per
run, the rest next time). Where its link is no form yet:

1. the company's public job list: its Target Companies board, the learned one, or the one under
   its name on a system of FILLABLE;
2. freehire.me names the form system of the posting (`source`); then the company is looked for on
   that system. Its own links are redirects and are never opened.

A job page on the company's own address that looks like Recruitee (/o/<job>) or Teamtailor
(/jobs/<number>-<job>) is read once: when the page names that system, the bot fills its form
(APPLY-30, careers.isispace.nl). The same for a company whose system Target Companies names.

Only the posting with the same title in the same city is taken, and only when it is the only one.
No clear match changes nothing. The old link stays on the job's page. The bot never logs in,
never makes an account, and never opens LinkedIn or a blocked host.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger("jobengine.apply")

KEY = "apply.ways"  # bot_state: {"items": {page id: {"way", "why", "day"}}}
AUTOPILOT, ASSISTED, BY_HAND = "Autopilot", "Assisted", "By hand"
WAYS = (AUTOPILOT, ASSISTED, BY_HAND)
MARK = {AUTOPILOT: "🤖", ASSISTED: "🔑", BY_HAND: "✋"}
COLUMN = "Apply by"  # Job Opportunities; left out of a write until the table has it
FILLABLE = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby",
            "workable": "Workable", "recruitee": "Recruitee", "personio": "Personio",
            "teamtailor": "Teamtailor"}
# Form systems that need your own account or refuse the bot, as freehire.me and Target Companies
# name them.
NEEDS_YOU = {"workday": "Workday", "smartrecruiters": "SmartRecruiters",
             "successfactors": "SuccessFactors", "oracle": "Oracle", "taleo": "Taleo",
             "icims": "iCIMS", "avature": "Avature", "eightfold": "Eightfold",
             "phenom": "Phenom", "amazon": "Amazon", "erecruiter": "eRecruiter"}
MAX_JOBS = 15
MAX_SECONDS = 90
MAX_SLUGS = 3  # names tried for a company on the system freehire.me names
KEEP = 600
UNTESTED = "company site, form not tested yet"
ON_SITE = "form on the company's own site"
OWN_ADDRESS = re.compile(r"^https://[^/]+/(?:o/[\w-]+|(?:[a-z]{2}/)?jobs/\d{5,}-[\w-]+)/?(?:[?#]|$)",
                         re.I)


@dataclass(frozen=True)
class Way:
    way: str
    why: str = ""  # "Greenhouse form", "Workday needs your own account", "no form found"
    read: bool = False  # the job's page was read for its form system: not again

    @property
    def bot_tries(self) -> bool:
        """The queue takes it: a form the bot fills, or a company form it never tried."""
        return self.way == AUTOPILOT or self.why == UNTESTED

    def line(self) -> str:
        return f"{MARK[self.way]} {self.way}" + (f": {self.why}" if self.why else "")


def _host(url: str | None) -> str:
    return (urlsplit(url or "").hostname or "").lower()


def system_of(url: str | None) -> str:
    """The form system of a link that the bot fills ("Greenhouse"), or ""."""
    from jobengine.apply import form_review

    name = form_review.site_key(url or "") if url else ""
    return name if name in FILLABLE.values() else ""


def classify(url: str | None, *, platform: str = "", state: Any = None,
             blocked: tuple[str, ...] = (), postings: str = "") -> Way:
    """Who fills the form behind this link. `platform`: the system Target Companies or
    freehire.me names for the company."""
    from jobengine.apply import form_review, link
    from jobengine.screen.desk import refusing_site

    system = system_of(url)
    if system:
        return Way(AUTOPILOT, f"{system} form")
    if url and form_review.site_key(url) == "JustJoin IT":  # APPLY-15: the bot fills its form
        return Way(AUTOPILOT, "JustJoin IT form")
    account = form_review.account_site(url or "", postings)
    if account:
        return Way(ASSISTED, f"{account} needs your own account")
    if url and refusing_site(url):
        return Way(ASSISTED, f"{refusing_site(url)} refuses the bot")
    named = NEEDS_YOU.get(platform.strip().casefold())
    if named:
        return Way(ASSISTED, f"{named} needs your own account or refuses the bot")
    if not url or _board_link(url, blocked) or link.is_adzuna(url):
        return Way(BY_HAND, "no company form found")
    done = _tally(state, url)
    if done.get("complete") and not done.get("blocked"):
        return Way(AUTOPILOT, "company form, filled completely before")
    if done.get("blocked") and not done.get("complete") and not done.get("partly"):
        return Way(ASSISTED, "this site did not let the bot fill its form")
    fills = FILLABLE.get(platform.strip().casefold())
    if fills:  # APPLY-30: Target Companies names the system
        return Way(AUTOPILOT, f"{fills} {ON_SITE}")
    return Way(BY_HAND, UNTESTED)


def to_read(url: str | None, way: Way, mark: Mapping[str, Any] | None = None) -> bool:
    """A company page whose address looks like Recruitee or Teamtailor and was not read yet."""
    return bool(way.why == UNTESTED and url and OWN_ADDRESS.match(url)
                and not (mark or {}).get("read"))


def own_site(deps: Any, url: str) -> Way | None:
    """What the job's own page says: Recruitee or Teamtailor on the company's own address, or a
    page of another kind. None when it did not answer (tried again after the next /screen)."""
    from jobengine import http
    from jobengine.sweep.sources import ats

    try:
        final, page = deps.page(url)
    except http.HttpError as exc:
        log.info("form finder: job page not read %s: %s", _host(url), exc)
        refused = exc.status is not None and exc.status < 500
        return Way(BY_HAND, UNTESTED, read=True) if refused else None
    if _host(final) != _host(url) or not OWN_ADDRESS.match(final):
        return Way(BY_HAND, UNTESTED, read=True)  # moved: not this job's page any more
    board = ats.own_domain_board(final, f'{page}"{final}"')
    if board is None:
        return Way(BY_HAND, UNTESTED, read=True)
    return Way(AUTOPILOT, f"{FILLABLE[board.ats]} {ON_SITE}", read=True)


def _tally(state: Any, url: str) -> Mapping[str, Any]:
    from jobengine.apply import form_review

    counts = ((state.get(form_review.TALLY_KEY) if state is not None else None) or {}).get(
        "counts") or {}
    return counts.get(form_review.site_key(url)) or {}


JOB_BOARDS = ("linkedin.com", "freehire.me", "adzuna.", "indeed.", "glassdoor.", "jooble.",
              "nofluffjobs.com", "pracuj.pl", "theprotocol.it", "iamexpat.nl",
              "irishjobs.ie", "jobs.ie", "bulldogjob.", "rocketjobs.pl", "stepstone.",
              "nationalevacaturebank.nl", "monsterboard.nl", "talent.com")


def _board_link(url: str, blocked: tuple[str, ...]) -> bool:
    from jobengine import http

    host = _host(url)
    return any(part in host for part in JOB_BOARDS) or http.host_in(host, blocked)


# ---------------------------------------------------------------------- finding the form


def pick(postings: Iterable[Any], role: str, city: str | None, country: str | None) -> str:
    """The link of the one posting with this title in this city, "" when it is not clear."""
    from jobengine.sweep.job_links import in_place, names_city, same_title

    same = {p.url: p for p in postings
            if p.url and p.title and same_title(p.title, role, city, country)}
    here = {u: p for u, p in same.items() if in_place(p.location_text, city, country)}
    named = [u for u, p in here.items() if names_city(p.location_text, city)]
    if len(named) == 1:
        return named[0]
    # No posting names the city: only a title that is there once, in the right country.
    return next(iter(here)) if not named and len(same) == 1 and len(here) == 1 else ""


def _boards(deps: Any, company: str, country: str | None, hint: str) -> Iterable[Any]:
    """The company's own boards on a system the bot fills, the surest first."""
    from jobengine.sweep import auto_boards
    from jobengine.sweep.job_links import company_key
    from jobengine.sweep.models import TargetCompany
    from jobengine.sweep.sources import ats

    seen = set()
    for board in (ats.board_from_url(deps.careers.get(company_key(company)) or ""),
                  auto_boards.board_for(deps.state, company)):
        if board is not None and board.ats in FILLABLE and board not in seen:
            seen.add(board)
            yield board
    if deps.get is None:
        return
    if hint:  # freehire.me named the system: only the company's name there is guessed
        for slug in ats.guess_slugs(company, country)[:MAX_SLUGS]:
            board = ats.Board(hint, slug)
            if board not in seen:
                seen.add(board)
                yield board
        return
    detector = ats.Detector(deps.s, None, deps.get, None, deps.today)
    board = detector.guess(TargetCompany(company, "", "Unknown", True, country))
    if board is not None and board.ats in FILLABLE and board not in seen:
        yield board


def _source(deps: Any, company: str, role: str, city: str | None, country: str | None,
            blocked: tuple[str, ...]) -> tuple[str, str]:
    """(the form system, the company's name there) as freehire.me's search names them."""
    from jobengine import http
    from jobengine.sweep import copy_boards, freehire

    if not freehire.enabled(deps.s) or country not in freehire.COUNTRY_CODES:
        return "", ""
    try:
        hits = freehire.CLIENT.search(deps.s, f"{company} {role}", country,
                                      copy_boards.SEARCH_LIMIT, copy_boards.WITHOUT_PLACE)
    except (freehire.Stopped, http.HttpError) as exc:
        log.info("form finder: freehire.me not asked for %s: %s", company, exc)
        return "", ""
    for hit in hits:
        source = hit.source.strip().casefold()
        if (source in FILLABLE or source in NEEDS_YOU) and not copy_boards.freehire_fits(
                deps.s, hit, company, role, city, country, 0, blocked, deps.today, deps.today):
            return source, hit.company
    return "", ""


def find(deps: Any, company: str, role: str, city: str | None, country: str | None,
         platform: str, blocked: tuple[str, ...], cache: dict[str, Any]) -> tuple[str, str]:
    """(the link of the job's form or "", the form system known for the company)."""
    from jobengine.sweep import job_links

    source, there = _source(deps, company, role, city, country, blocked)
    hint = source if source in FILLABLE else ""
    if (source or platform.strip().casefold()) in NEEDS_YOU:
        return "", source or platform
    tried = set()
    for name in dict.fromkeys(n for n in (company, there) if n):
        for board in _boards(deps, name, country, hint):
            key = job_links.board_key(board)
            if key in tried:
                continue
            tried.add(key)
            link = pick(job_links.board_postings(deps, name, board, role, cache), role, city,
                        country)
            if link and system_of(link):
                return link, board.ats
    return "", source or platform


# ---------------------------------------------------------------------- the marks


def marks(state: Any) -> dict[str, dict[str, str]]:
    return dict(((state.get(KEY) if state is not None else None) or {}).get("items") or {})


def mark_of(items: Mapping[str, Any], page_id: str) -> Mapping[str, Any]:
    """The mark of a page; a button carries its id without dashes."""
    bare = page_id.replace("-", "")
    return items.get(page_id) or next(
        (v for k, v in items.items() if k.replace("-", "") == bare), {}) or {}


def own_system(items: Mapping[str, Any], page_id: str) -> str:
    """The form system a job's page named on the company's own address ("Recruitee"), or ""."""
    why = str(mark_of(items, page_id).get("why") or "")
    name = why.removesuffix(f" {ON_SITE}")
    return name if name != why and name in FILLABLE.values() else ""


def save(state: Any, new: Mapping[str, Way], today: date) -> None:
    if state is None or not new:
        return
    items = marks(state)
    for page_id, way in new.items():
        items[page_id] = {"way": way.way, "why": way.why, "day": today.isoformat(),
                          **({"read": "1"} if way.read else {})}
    if len(items) > KEEP:
        items = dict(sorted(items.items(), key=lambda kv: kv[1].get("day", ""))[-KEEP:])
    state.set(KEY, {"items": items})


def way_of(page_id: str, url: str | None, state: Any, saved: Mapping[str, Any] | None = None,
           platform: str = "", blocked: tuple[str, ...] = (), postings: str = "") -> Way:
    """The mark of a job: what its link says now, else what the finder or a dry run learned."""
    now = classify(url, platform=platform, blocked=blocked, postings=postings)
    if now.way != BY_HAND and not now.why.endswith(ON_SITE):
        return now
    kept = mark_of(saved if saved is not None else marks(state), page_id)
    if kept.get("way") in (AUTOPILOT, ASSISTED):
        return Way(kept["way"], str(kept.get("why") or ""))
    return now


def learn(state: Any, page_id: str, url: str, today: date) -> None:
    """After a dry run: a company form that was never tried is known now."""
    before = marks(state).get(page_id) or {}
    if classify(url).why == UNTESTED:
        now = classify(url, state=state)
        if (now.way, now.why) != (before.get("way"), before.get("why")):
            save(state, {page_id: now}, today)


@dataclass
class Result:
    looked: int = 0
    found: list[str] = None  # type: ignore[assignment]  # "Company, Role (Greenhouse)"
    ways: dict[str, Way] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        self.found, self.ways = self.found or [], self.ways or {}

    def line(self) -> str:
        """For the end of a /screen."""
        if not self.looked:
            return ""
        counts = [(w, sum(1 for x in self.ways.values() if x.way == w)) for w in WAYS]
        text = "Who fills the form: " + ", ".join(f"{MARK[w]} {n} {w}" for w, n in counts if n)
        if self.found:
            text += f". Own form link found: {'; '.join(self.found[:5])}"
        return text + "."


def look_again(row: Any, mark: Mapping[str, Any], platform_of: Callable[[str], str],
               blocked: tuple[str, ...]) -> bool:
    """A job marked By hand whose page may name a form system the bot fills (APPLY-30)."""
    return mark.get("way") == BY_HAND and to_read(row.url, classify(
        row.url, platform=platform_of(row.company), blocked=blocked,
        postings=row.posting_ids or ""), mark)


def run(deps: Any, rows: Iterable[Any], blocked: tuple[str, ...],
        platform_of: Callable[[str], str], write: bool = True,
        clock: Callable[[], float] = time.monotonic,
        progress: Callable[[str], None] | None = None) -> Result:
    """Look at each job once: find its form, save the link and the mark."""
    out = Result()
    cache: dict[str, Any] = {}
    end = clock() + MAX_SECONDS
    known = marks(deps.state)
    for row in rows:
        again = row.page_id in known
        if again and not look_again(row, known[row.page_id], platform_of, blocked):
            continue
        if out.looked >= MAX_JOBS or clock() > end:
            break
        out.looked += 1
        platform = platform_of(row.company)
        way = classify(row.url, state=deps.state, blocked=blocked,
                       postings=row.posting_ids or "")
        if to_read(row.url, way):  # APPLY-30: its own page may name the system
            own = own_site(deps, row.url)
            if own is None and again:
                continue
            way = own or way
        if way.way == BY_HAND and not again:  # the link itself is no form yet
            if progress is not None:
                progress(f"Looking for the application form of {row.company}")
            try:
                link, system = find(deps, row.company, row.role, row.city, row.country,
                                    platform, blocked, cache)
            except Exception:  # one job never stops the others
                log.exception("form of %s not looked for", row.company)
                link, system = "", platform
            if link:
                way = classify(link, state=deps.state)
                _save_link(deps.repo, row, link, write)
                out.found.append(f"{row.company}, {row.role} ({system_of(link)})")
            else:
                way = replace(classify(row.url, platform=system, state=deps.state,
                                       blocked=blocked), read=way.read)
        if again and way.way == known[row.page_id].get("way"):
            save(deps.state, {row.page_id: way}, deps.today)  # read once, and nothing new
            continue
        out.ways[row.page_id] = way
        if write:
            try:
                deps.repo.update(row.page_id, {COLUMN: way.way})
            except Exception as exc:  # the mark is in Bot State too
                log.warning("could not mark %s: %s", row.company, exc)
    save(deps.state, out.ways, deps.today)
    return out


def _save_link(repo: Any, row: Any, link: str, write: bool) -> None:
    if not write or link == row.url:
        return
    repo.update(row.page_id, {"URL": link})
    if row.url:
        repo.append_body(row.page_id, [f"Earlier link ({row.board or 'job board'}): {row.url}"])
    log.info("%s, %s: its application form is on %s", row.company, row.role, _host(link))
