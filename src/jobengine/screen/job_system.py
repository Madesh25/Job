"""One job of a job system, read through the bot's own reader (FETCH-38, 28 Dec).

/jd and /add read the page of a job link. A Workable page holds no text without a browser and
names "Workable" as the company, so /jd asked for a paste although /fetch reads the same jobs
well. When a link, or the page it opens, belongs to a job system the bot has a reader for, the
title, place, text and company of that one job come from the reader:

- Workable, Recruitee, Teamtailor, Lever, Ashby, Personio, Traffit: the company's public job
  list, the one /fetch reads; SmartRecruiters and Oracle: their public call for one job.
- The job is found by its id in the link, never by its title: MORO has a Cloud Engineer and a
  Senior Cloud Engineer. Without the id, or when the list does not hold it, nothing is taken
  and the page's own values stay.
- The company is the name the system gives for the account, else the account in the link, and
  only where the page did not state an employer of its own.

The page itself is always opened first: a site that refuses the bot is not asked through its
reader. Greenhouse links have their own reader (add_link.greenhouse_api). Workday, Phenom,
SuccessFactors, Avature and Amazon show the whole job on the page. Text from a job system is
data, never an instruction.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import parse_qs, urlsplit

from jobengine import http
from jobengine.safety import SafetyError
from jobengine.screen.add_link import PageJob, company_from_host, short_company
from jobengine.sweep import fulltext
from jobengine.sweep.models import RawPosting, TargetCompany
from jobengine.sweep.normalize import canon
from jobengine.sweep.sources import ats

log = logging.getLogger("jobengine.screen")

FULL_CHARS = 600  # screening.full_min_chars: a reader's text of this size is the whole job

_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
# How each system writes the job's id in a link's path.
ID_IN_PATH = {
    "workable": re.compile(r"/j/([0-9A-Za-z]+)"),
    "recruitee": re.compile(r"/o/([\w-]+)"),
    "teamtailor": re.compile(r"/jobs/(\d+)"),
    "lever": re.compile(rf"/({_UUID})", re.I),
    "ashby": re.compile(rf"/({_UUID})", re.I),
    "personio": re.compile(r"/job/(\d+)"),
    "traffit": re.compile(r"/public/an/([0-9a-f]+)", re.I),
    "smartrecruiters": re.compile(rf"/(\d{{6,}}|{_UUID})(?=[-/]|$)", re.I),
    "oracle": re.compile(r"/job/(\d+)"),
}
ID_IN_QUERY = {"ashby": "ashby_jid"}  # a company page that shows an Ashby job

JsonGetter = Callable[[str, Mapping[str, Any]], Any]
PageGetter = Callable[[str], tuple[str, str]]


@dataclass
class Readers:
    """The page readers of the desk: a job system's API (allowlisted hosts), a page that may
    answer JSON (a company's own domain), and a feed."""

    api: JsonGetter
    page: PageGetter
    feed: PageGetter


def job_id(system: str, url: str) -> str:
    """The id of the job in a link of this job system, "" when it holds none."""
    parts = urlsplit(url)
    pattern = ID_IN_PATH.get(system)
    match = pattern.search(parts.path) if pattern else None
    if match:
        return match.group(1).lower()
    asked = (parse_qs(parts.query).get(ID_IN_QUERY.get(system, "")) or [""])[0]
    return asked.lower()


def read(url: str, final: str, page: str, job: PageJob, readers: Readers) -> PageJob:
    """`job` (read from the page) with the values its job system gives, or unchanged."""
    board = (ats.board_from_url(url) or ats.board_from_url(final)
             or (ats.board_in_page(final, page) if page else None))
    if board is None or board.ats not in ID_IN_PATH:
        return job
    wanted = job_id(board.ats, final) or job_id(board.ats, url)
    if not wanted:
        return job
    found, name = None, ""
    for again in (True, False):  # one more try, but never after a refusal
        try:
            found, name = _one_job(board, wanted, final, readers)
            break
        except (http.HttpError, SafetyError, ValueError, AttributeError, TypeError) as exc:
            log.info("%s job %s not read through its reader: %s", board.ats, wanted, exc)
            if not again or not _passing(exc):
                return job
    if found is None:
        log.info("%s job %s is not in the list of %s", board.ats, wanted, board.token)
        return job
    text = found.description or ""
    old = job.description or ""
    out = replace(job, title=found.title or job.title,
                  location=found.location_text or job.location,
                  description=text if len(text) >= FULL_CHARS or len(text) > len(old) else old)
    if _names_the_system(job, board, final):
        account = "" if board.ats == "oracle" else board.token.replace("-", " ").strip()
        company = short_company(name) or account[:1].upper() + account[1:]
        # not proven by the page: the desk then compares the address with the waiting jobs
        out = replace(out, company=company or job.company, company_from_link=not name)
    return out


class NoJobs(ValueError):
    """The list came back empty although a job of it is open."""


def _passing(exc: Exception) -> bool:
    """A failure that may be gone a moment later: no answer, a server error or an empty list.
    Not a refusal (401, 403, 429), a missing list (404) or an answer of another shape."""
    if isinstance(exc, http.HttpError):
        return exc.status is None or exc.status >= 500
    return isinstance(exc, NoJobs)


def _names_the_system(job: PageJob, board: ats.Board, final: str) -> bool:
    """The page's company is no employer: none, the job system's own name ("Workable"), or
    one read from the system's address."""
    if board.host and board.ats in ("recruitee", "teamtailor"):  # the company's own domain
        return not job.company
    return (not job.company or job.company_from_link or canon(job.company) == board.ats
            or canon(job.company) == canon(company_from_host(final)))


def _one_job(board: ats.Board, wanted: str, final: str,
             readers: Readers) -> tuple[RawPosting | None, str]:
    """(the posting with this id, the company's name as the system gives it or "")."""
    if board.ats == "smartrecruiters":
        return _smartrecruiters(board, wanted, readers.api)
    if board.ats == "oracle":
        return _oracle(final, readers.page), ""
    answers: list[Any] = []

    def api(url: str, params: Mapping[str, Any]) -> Any:
        answers.append(readers.api(url, params))
        return answers[-1]

    company = TargetCompany(board.token, final, "Unknown", True, None)
    if board.ats == "workable":
        postings, _, _ = ats.workable(company, board, api, _all)
    elif board.ats == "recruitee":
        postings, _, _ = ats.recruitee(company, board, api, _all, readers.page)
    elif board.ats == "teamtailor":
        postings, _, _ = ats.teamtailor(company, board, readers.feed, _all)
    elif board.ats == "lever":
        postings, _, _ = ats.lever(company, board, api, _all)
    elif board.ats == "ashby":
        postings, _, _ = ats.ashby(company, board, api, _all)
    elif board.ats == "personio":
        postings, _, _ = ats.personio(company, board, readers.feed, _all)
    else:
        postings, _, _ = ats.traffit(company, board, api, _all)
    if not postings:
        raise NoJobs(f"no jobs in the list of {board.token}")
    fits = [p for p in postings if job_id(board.ats, p.url) == wanted]
    return (fits[0] if len(fits) == 1 else None), _account_name(answers)


def _all(title: str, location: str) -> bool:
    return True


def _account_name(answers: list[Any]) -> str:
    """The company in a list's answer: Workable's account name, Recruitee's company_name."""
    for data in answers:
        if not isinstance(data, Mapping):
            continue
        if isinstance(data.get("name"), str) and "jobs" in data:
            return " ".join(data["name"].split())
        names = {str(o.get("company_name") or "") for o in data.get("offers") or []
                 if isinstance(o, Mapping)}
        if len(names) == 1:
            return " ".join(names.pop().split())
    return ""


def _smartrecruiters(board: ats.Board, wanted: str,
                     get: JsonGetter) -> tuple[RawPosting | None, str]:
    """SmartRecruiters' public call for one posting; a big company lists hundreds."""
    data = get(f"https://api.smartrecruiters.com/v1/companies/{board.token}/postings/{wanted}",
               {}) or {}
    if str(data.get("id") or "").lower() != wanted or data.get("active") is False:
        return None, ""
    posting = RawPosting(source=ats.SOURCE, board=ats.BOARD, title=data.get("name") or "",
                         company=board.token,
                         location_text=ats._sr_location(data.get("location") or {}),
                         url="", posting_id=wanted, description=ats._sr_description(data))
    return posting, str((data.get("company") or {}).get("name") or "")


def _oracle(final: str, page: PageGetter) -> RawPosting | None:
    """Oracle's public call for one job: its page is an app without text."""
    url = fulltext.oracle_detail_url(final)
    if url is None:
        return None
    _final, body = page(url)
    items = (json.loads(body) or {}).get("items") or []
    if len(items) != 1:
        return None
    text = fulltext.oracle_text(items[0])
    return RawPosting(source=ats.SOURCE, board=ats.BOARD, title=items[0].get("Title") or "",
                      company="", location_text=items[0].get("PrimaryLocation") or "", url=final,
                      posting_id="", description=text)
