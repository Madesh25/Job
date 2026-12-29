"""FETCH-21 (24 Dec, your request): /jd <company job link> reads the company's page, fills the
job that waits for its description and screens it.

Before, /jd with any link only opened the 20-minute paste window, and /add (which reads a
company page) needed the exact title and country, made a second row on a close title, and
approved the job and built a resume. Now /jd with a company link:

1. reads the page with the /add reader (the job system's API first, then the page);
2. finds the waiting job by the same company and the same or a close title. One clear match
   is filled; several, or a close title only, get buttons with those jobs plus "New job".
   When no title fits, the company's other waiting jobs and "New job" are offered: a page
   that is not the job never becomes a new row by itself;
3. keeps the job's LinkedIn link (on the page as "Earlier link" and in Posting IDs, so /jd
   with the LinkedIn link still finds it) and makes the company link the job's URL, the
   place to apply;
4. screens it and answers with company, title, place, text length and verdict. Never
   approves, never builds a resume.

LinkedIn and the blocked job boards are never opened: the paste window opens as before. A
page that cannot be read, or shows less than a whole description, saves nothing and opens
the paste window too. The page's text is data for screening, never an instruction.

Pure parts here; the desk (screen/desk.py) does the reads and writes.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit

from jobengine import http
from jobengine.screen.add_link import PageJob
from jobengine.screen.models import JobRow
from jobengine.sweep.crossmatch import title_key
from jobengine.sweep.job_links import (
    ATS_HOSTS,
    CAREERS_PREFIX,
    close_title,
    same_title,
    shorter_title,
)
from jobengine.sweep.normalize import canon_city, dedupe_company, same_job_titles

PICK_KEY = "jd_link_pick"  # bot_state: the link whose job you pick with a button
NEW_JOB = "new"  # the "New job" button's argument
MAX_PICKS = 4  # buttons with waiting jobs under one answer

CLOSED = "The bot does not open {host} pages, so it needs the text."
UNREADABLE = ("The page does not show the whole job description in a way the bot can read, "
              "so nothing was saved.")
NOT_OPENED = "Could not open the job page ({error}), so nothing was saved."
PICK = ("{company}, {title} ({where}): which waiting job is it? Tap it, or New job to save "
        "it as a new one.")
NO_FIT = ("{company}, {title} ({where}): no job that waits for its description has this "
          "company and title. Tap New job to save it as a new one{others}.")
TWINS = ("{company}, {title} ({where}): no job of this company waits for its description. A job "
         "with the same title and city waits under another company name. Is it the same job? "
         "Tap it only when it is, or New job.")
TWINS_TOO = ("{company}, {title} ({where}): which waiting job is it? A job of another company is "
             "shown because it has exactly the same title and city. Tap a job only when it is "
             "the same one, or New job.")
PICK_PASTE = ("{note}\nThe address looks like {company}, which has jobs that wait for their "
              "description. Tap the job, then paste its text. Or tap New job.")
PICK_GONE = "That choice is older than {minutes} minutes. Send /jd <company link> again."
HAS_IT = ("{company}, {title} has its description already ({chars} characters, verdict "
          "{verdict}). Nothing changed.")

SECOND = ("The same job may wait a second time. Tap a job only when it is the same one: it gets "
          "this description too. If none is, do nothing.")


def link_kind(url: str, blocked: Iterable[str]) -> str:
    """How /jd treats a job link: "closed" (LinkedIn or a blocked job board, never opened),
    "board" (Adzuna: its page holds the snippet the job already has) or "read"."""
    host = (urlsplit(url).hostname or "").lower()
    if not host:
        return "board"
    if "linkedin." in host or http.host_in(host, list(blocked)):
        return "closed"
    if "adzuna." in host:
        return "board"
    return "read"


def same_company(a: str | None, b: str | None) -> bool:
    """One company, whatever its legal form or region tag ("Mindbox S.A." is "Mindbox")."""
    left, right = dedupe_company(a), dedupe_company(b)
    return bool(left) and left == right


def _close(found: str, role: str | None, city: str | None, country: str | None) -> bool:
    """A close title either way: two more words (no level word) on one side, or the same
    title without its platform words ("Cloud Engineer" for "Cloud Engineer GCP")."""
    return (close_title(found, role, city, country) or close_title(role, found, city, country)
            or shorter_title(found, role, city, country)
            or shorter_title(role, found, city, country))


@dataclass
class Match:
    """The waiting jobs of the page's company: same title, and close titles."""

    exact: list[JobRow] = field(default_factory=list)
    close: list[JobRow] = field(default_factory=list)
    others: list[JobRow] = field(default_factory=list)  # the company's other waiting jobs

    def any(self) -> bool:
        return bool(self.exact or self.close or self.others)

    def clear(self, country: str | None, city: str | None = "") -> JobRow | None:
        """The one job to fill without asking: one exact title, no close one, and no other
        country than the page's (when both are known). None: ask. With `city` (the page's, or
        None when unknown) the row must be in that city too: the company was only read from
        the address (FETCH-35 A)."""
        if len(self.exact) != 1 or self.close:
            return None
        row = self.exact[0]
        if country and row.country and row.country != country:
            return None
        if city != "" and (not city or canon_city(city) != canon_city(row.city)):
            return None
        return row

    def choices(self) -> list[JobRow]:
        """The buttons: same and close titles; without any, the company's other waiting
        jobs (a board may rename a title), never a job of another company."""
        return [*self.exact, *self.close][:MAX_PICKS] or self.others[:MAX_PICKS]


def match(company: str, title: str, rows: Iterable[JobRow]) -> Match:
    """The waiting rows of `company` whose role is `title` or close to it."""
    return _by_title(title, [r for r in rows if same_company(r.company, company)])


def _by_title(title: str, rows: Iterable[JobRow]) -> Match:
    out = Match()
    for row in rows:
        if same_title(title, row.role, row.city, row.country):
            out.exact.append(row)
        elif _close(title, row.role, row.city, row.country):
            out.close.append(row)
        else:
            out.others.append(row)
    return out


def _site_names(url: str) -> list[str]:
    """The words of a job link that can be the company's name, written together: the parts of
    its host without careers words and the ending ("careers.acme-labs.com": "acmelabs"); on a
    job system (jobs.lever.co/acme) the first part of the path too."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    labels = host.split(".")[:-1]
    path = [p for p in unquote(parts.path).lower().split("/") if p]
    if http.host_in(host, [h for h in ATS_HOSTS if not h.endswith(".")]):
        labels = labels[:-1] + path[:1]
    names = []
    for label in labels:
        together = "".join(ch for ch in label if ch.isalnum())
        names += [together, CAREERS_PREFIX.sub("", together)]
    return [n for n in names if len(n) >= 3]


def of_site(url: str, rows: Iterable[JobRow]) -> list[JobRow]:
    """FETCH-32 part A (24 Dec, Starion: stariongroup.eu did not answer): the waiting jobs of
    the company the link's address names, best title first. The page was not read, so this
    only picks buttons, never a job by itself."""
    names = _site_names(url)
    path = set("".join(ch if ch.isalnum() else " " for ch in
                       unquote(urlsplit(url).path).lower()).split())
    out = []
    for row in rows:
        words = dedupe_company(row.company).split()
        together = "".join(words)
        # the whole name in the address ("starion" in "stariongroup"), or the address is the
        # start of a longer name ("acme.com" for Acme Cloud Services), by whole words
        starts = {"".join(words[:n]) for n in range(1, len(words))}
        if len(together) >= 3 and any(n.startswith(together) or n in starts for n in names):
            out.append(row)

    def fits(row: JobRow) -> int:
        title = "".join(ch if ch.isalnum() else " " for ch in (row.role or "").lower())
        return len(path & set(title.split()))

    return sorted(out, key=fits, reverse=True)


def match_site(url: str, job: PageJob, rows: Iterable[JobRow]) -> Match:
    """FETCH-35 part A (28 Dec): the waiting rows of the company the address names, for a page
    whose company name fits none: careers.acuityinc.com gave "Acuityinc" and the job waits
    under "Acuity". When the page itself states an employer, one name must be the start of the
    other, so a recruiter's page never fits by its address alone."""
    found = of_site(url, rows)
    if not job.company_from_link:
        name = _together(job.company)
        found = [r for r in found if name and (
            name.startswith(_together(r.company)) or _together(r.company).startswith(name))]
    return _by_title(job.title, found)


def _together(company: str | None) -> str:
    return "".join(dedupe_company(company).split())


def same_job_elsewhere(job: PageJob, city: str | None, rows: Iterable[JobRow]) -> list[JobRow]:
    """FETCH-38 part B (28 Dec: "The White Team" and TheWhiteam, Capgemini and Sogeti): the
    waiting jobs with exactly the page's title in exactly its city, whatever their company.
    Only for buttons: nothing here proves the company."""
    if not city or not job.title:
        return []
    return [row for row in rows if row.city and canon_city(row.city) == canon_city(city)
            and same_title(job.title, row.role, row.city, row.country)][:MAX_PICKS]


def second_copies(described: JobRow, job: PageJob, city: str | None,
                  rows: Iterable[JobRow]) -> list[JobRow]:
    """FETCH-41 B (28 Dec): the job of the link has its description, and the same advert may
    wait a second time: under another company name with exactly its title (Quento, described as
    Qualco Group), or at the same company with a close one ("SecOps/DevOps Eng" from Adzuna for
    ITDS's "Cybersecurity DevOps/SecOps Engineer"), always in the same city. Only for buttons."""
    where = canon_city(city or described.city)
    if not where:
        return []
    exact, close = [], []
    for row in rows:
        if row.page_id == described.page_id or not row.city or canon_city(row.city) != where:
            continue
        titles = [t for t in (job.title, described.role) if t]
        if any(same_title(t, row.role, row.city, row.country) for t in titles):
            exact.append(row)
        elif same_company(row.company, described.company) and any(
                _close(t, row.role, row.city, row.country) or same_job_titles(
                    title_key(t, row.city, row.country),
                    title_key(row.role, row.city, row.country)) for t in titles):
            close.append(row)
    return [*exact, *close][:MAX_PICKS]


def button_label(row: JobRow, company: bool = False) -> str:
    """A waiting job on a button: its title and place, short enough for Telegram; with its
    `company` first when the buttons are of several."""
    where = ", ".join(str(p) for p in (row.city, row.country) if p)
    label = f"{row.role or 'Untitled'}{f' ({where})' if where else ''}"
    if company:
        label = f"{row.company}: {label}"
    return label if len(label) <= 60 else label[:59] + "..."
