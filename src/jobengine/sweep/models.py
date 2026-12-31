"""Data carried through a sweep: raw postings, normalised jobs and the run summary."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from jobengine.sweep.filter_watch import Watch

COUNTRY_FLAGS = {
    "Poland": "\U0001F1F5\U0001F1F1",
    "Netherlands": "\U0001F1F3\U0001F1F1",
    "Ireland": "\U0001F1EE\U0001F1EA",
}


@dataclass(frozen=True)
class RawPosting:
    """One posting as a source reports it, before any normalising."""

    source: str  # gmail, adzuna, jooble, nofluffjobs, iamexpat or ats
    board: str  # Board option in Job Opportunities, for example "LinkedIn" or "Company site"
    title: str
    company: str
    location_text: str
    url: str
    posting_id: str
    posted_date: date | None = None
    salary_text: str | None = None
    description: str | None = None
    description_is_snippet: bool = False
    # Structured location parts when the source has them (Adzuna location.area).
    location_area: tuple[str, ...] = ()
    # Where the description came from, for the page's source line (FETCH-29: "found on
    # freehire.me (Lever)").
    description_origin: str = ""


@dataclass(frozen=True)
class Job:
    """A posting that passed the scope filters, ready to be written."""

    source: str
    board: str
    company: str
    role: str
    city: str | None
    country: str
    url: str
    posted_date: date | None
    salary: str | None
    seniority: str
    years_required: int | None
    dedupe_key: str
    posting_ref: str  # "{source}:{posting_id}"
    description: str | None
    description_is_snippet: bool
    # Where a full description came from when it is not the source's own feed,
    # for example "full page, careers.example.com" (sweep/fulltext.py).
    description_origin: str = ""
    experience: str | None = None  # as posted: "2-3 years", "5+ years"
    via: str = ""  # FETCH-50: the job site that passed the employer's job on


@dataclass(frozen=True)
class Skipped:
    """A posting dropped as out of scope, with the reason."""

    posting: RawPosting
    reason: str


@dataclass(frozen=True)
class Teaser:
    """A posting with a short teaser only (FETCH-33 B): never saved by itself."""

    label: str  # "Title | Company | Place"
    full_found: bool  # the full advert of the same job is among the source's postings


TEASER = "short teaser, no full advert found"
TEASER_FOUND = "short teaser, its full advert is read"


@dataclass
class SourceResult:
    """What one source returned in a run."""

    name: str
    postings: list[RawPosting] = field(default_factory=list)
    skipped_reason: str | None = None  # set when the whole source was skipped
    not_supported: list[str] = field(default_factory=list)  # company names (ATS only)
    # ATS only: careers pages that refused us ("Name (HTTP 403)"), and pages with no known board.
    blocked: list[str] = field(default_factory=list)
    no_board: list[str] = field(default_factory=list)
    busy: list[str] = field(default_factory=list)  # ATS only: boards left for the next /fetch
    own_site: list[str] = field(default_factory=list)  # ATS only: sweep.ats.own_site_companies
    read: list[str] = field(default_factory=list)  # ATS only: companies whose board was read
    # gmail only: per mailbox, the alert mails a job was found in (id, Board, in Spam)
    alert_mails: dict[str, list[tuple[str, str, bool]]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    emails: int | None = None  # gmail only: alert emails read
    problems: list[str] = field(default_factory=list)  # for "For you" in the report (FETCH-51)
    read_line: str = ""  # Adzuna only (FETCH-49): results read and how many there are
    workday_line: str = ""  # ATS only (LOG-08): Workday sites read now and left for later
    teasers: list[Teaser] = field(default_factory=list)  # freehire only (FETCH-33 B)


# Where each posting of a sweep ended (FETCH 10). Every posting lands in exactly one bucket,
# so a source's buckets add up to what it read. The first three are kept, the rest dropped.
SAVED = "saved as a new job"
ALREADY = "already in Notion (updated)"
MERGED = "same job from another posting (merged)"
KEPT_BUCKETS = (SAVED, ALREADY, MERGED)
# Dropped jobs remembered for /fetchreport, per source and reason, so every reason keeps
# examples (one cap of 400 for all let the first reasons fill it, 1 Oct test T3).
MAX_DROPPED_PER_REASON = 25


def _fair_pick(jobs: list[tuple[str, str]], limit: int) -> list[tuple[str, str]]:
    """Up to `limit` jobs taken in turn from each source, each job once: before 5 Oct the
    first sources filled the list and Jooble's jobs were never shown (test P3)."""
    by_source: dict[str, list[tuple[str, str]]] = {}
    seen: set[tuple[str, str]] = set()
    for item in jobs:
        if item not in seen:
            seen.add(item)
            by_source.setdefault(item[0], []).append(item)
    picked: list[tuple[str, str]] = []
    queues = list(by_source.values())
    while len(picked) < limit and any(queues):
        for queue in queues:
            if queue and len(picked) < limit:
                picked.append(queue.pop(0))
    return picked


@dataclass
class LossReport:
    """Per source: bucket -> postings. `dropped`: (source, reason, job) for /fetchreport."""

    by_source: dict[str, dict[str, int]] = field(default_factory=dict)
    dropped: list[tuple[str, str, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # FETCH-49: how much of Adzuna was read

    def add(self, source: str, bucket: str, job: str = "") -> None:
        counts = self.by_source.setdefault(source, {})
        counts[bucket] = counts.get(bucket, 0) + 1
        # The count is postings; the examples list each job once (Phase 9 P9-18: the same
        # job twice under "Dutch required", two postings of one job).
        # F26-13 (7 Dec, Full test 1 B-03): the cap counted postings, so 25 postings of a few
        # jobs in many cities filled it and "same job in another city (102)" listed 5 jobs.
        # The cap is on the jobs kept.
        entry = (source, bucket, job)
        if bucket not in KEPT_BUCKETS and job and entry not in self.dropped and sum(
                1 for s, b, _ in self.dropped if s == source and b == bucket
        ) < MAX_DROPPED_PER_REASON:
            self.dropped.append(entry)

    def reasons(self) -> list[tuple[str, int]]:
        """Drop reasons with their complete counts, the biggest first."""
        totals: dict[str, int] = {}
        for counts in self.by_source.values():
            for reason, n in counts.items():
                if reason not in KEPT_BUCKETS:
                    totals[reason] = totals.get(reason, 0) + n
        return sorted(totals.items(), key=lambda item: -item[1])

    def read(self, source: str) -> int:
        return sum(self.by_source.get(source, {}).values())

    def lines(self, labels: dict[str, str]) -> list[str]:
        out = []
        for source, counts in self.by_source.items():
            parts = [f"{counts[b]} {b}" for b in KEPT_BUCKETS if counts.get(b)]
            parts += [f"{n} {b}" for b, n in sorted(counts.items(), key=lambda i: -i[1])
                      if b not in KEPT_BUCKETS]
            lines_label = labels.get(source, source)
            out.append(f"- {lines_label}: {self.read(source)} read: " + ", ".join(parts))
        return out

    @classmethod
    def from_state(cls, value: dict[str, Any]) -> LossReport:
        return cls(by_source={k: dict(v) for k, v in (value.get("by_source") or {}).items()},
                   dropped=[tuple(item) for item in value.get("dropped") or []],
                   notes=[str(n) for n in value.get("notes") or []])

    def overview_text(self, labels: dict[str, str], when: str, reasons: int = 8) -> str:
        """/fetchreport without a word (23 Nov, your ask: the report was too long to read):
        the totals, the new jobs per source and the reasons with their counts only. A word
        or a reason button lists the jobs (report_text)."""
        total = sum(self.read(source) for source in self.by_source)
        new = sum(c.get(SAVED, 0) for c in self.by_source.values())
        seen = sum(c.get(ALREADY, 0) + c.get(MERGED, 0) for c in self.by_source.values())
        lines = [f"\U0001F4CA Last /fetch ({when}): {total} postings read",
                 f"\U0001F195 {new} new \u00b7 \U0001F501 {seen} seen before \u00b7 "
                 f"\U0001F6AB {total - new - seen} left out"]
        order = sorted(self.by_source, key=lambda src: (-self.by_source[src].get(SAVED, 0),
                                                         -self.read(src)))
        if order:
            lines += ["", "New jobs per source:"]
            lines += [f"- {labels.get(src, src)}: {self.by_source[src].get(SAVED, 0)} of "
                      f"{self.read(src)}" for src in order]
        lines += self.notes
        top = self.reasons()
        if top:
            lines += ["", "Left out, biggest first:"]
            lines += [f"- {reason}: {n}" for reason, n in top[:reasons]]
            if len(top) > reasons:
                lines.append(f"- and {len(top) - reasons} more reasons")
        lines += ["", "Tap a reason, or send /fetchreport <word> (for example /fetchreport "
                      "adzuna), to see its jobs. /fetchreport sources: each source over all "
                      "time."]
        return "\n".join(lines)

    def report_text(self, labels: dict[str, str], when: str, word: str = "",
                    per_reason: int = 5, max_filtered: int = 40) -> str:
        """/fetchreport: the per-source lines and the dropped jobs by reason. `word` keeps
        only reasons or sources that contain it, and then lists more of their jobs; two
        words both have to match ("title adzuna": the title reason of Adzuna).

        LOG-09 (24 Nov): "/fetchreport adzuna" still listed all 6 sources at the top, and the
        last line said 25 jobs are kept per source and reason while about 8 per source were
        shown. The top lists only the matching sources now, and the last line says what is
        shown and how to see more."""
        words = word.strip().lower().split()

        def matches(name: str, reason: str) -> bool:
            return all(w in reason.lower() or w in name.lower() for w in words)

        shown_sources = {source for source, counts in self.by_source.items()
                         if not words or any(matches(labels.get(source, source), reason)
                                             for reason in counts)}
        # F27-05 (Full test 2 B-04): IamExpat (19 read) was "missing" under a reason button:
        # only the sources with that reason are listed there, and the header now says so.
        head = (f"Last /fetch ({when}), where the postings went (only the sources with "
                f"{word.strip()!r}; /fetchreport for all):" if words
                else f"Last /fetch ({when}), where the postings went:")
        lines = [head, *self._lines_of(labels, shown_sources),
                 *(n for n in self.notes if not words or any(w in n.lower() for w in words))]
        groups: dict[str, list[tuple[str, str]]] = {}
        for source, reason, job in self.dropped:
            name = labels.get(source, source)
            if words and not matches(name, reason):
                continue
            groups.setdefault(reason, []).append((name, job))
        if not groups:
            lines += ["", f"No dropped jobs match {word.strip()!r}." if words
                      else "No jobs were dropped."]
            return "\n".join(lines)
        limit = max_filtered if words else per_reason
        lines += ["", "Dropped jobs by reason"
                  + (f" (matching {word.strip()!r})" if words else "")
                  + ". /fetchreport <word> shows more of one reason, for example "
                    "/fetchreport skill or /fetchreport adzuna:"]
        totals: dict[str, int] = {}  # the complete counts (only some jobs are kept)
        for source, counts in self.by_source.items():
            name = labels.get(source, source)
            for reason, n in counts.items():
                if reason in groups and (not words or matches(name, reason)):
                    totals[reason] = totals.get(reason, 0) + n
        for reason, jobs in groups.items():
            totals[reason] = max(totals.get(reason, 0), len(jobs))
        cut = False
        for reason, jobs in sorted(groups.items(), key=lambda item: -totals[item[0]]):
            shown = _fair_pick(jobs, limit)
            lines.append(f"{reason} ({totals[reason]}):")
            lines.extend(f"- {job} [{name}]" for name, job in shown)
            if totals[reason] > len(shown):
                lines.append(f"- ... and {totals[reason] - len(shown)} more")
                cut = True
        if cut:
            sources = len({name for jobs in groups.values() for name, _ in jobs})
            how = (f"Shown: up to {limit} jobs per reason"
                   + (", taken in turn from each source" if sources > 1 else ""))
            more = (" Add a source for more of one, for example /fetchreport title adzuna."
                    if sources > 1 else "")
            lines.append(f"({how}. The report keeps up to {MAX_DROPPED_PER_REASON} jobs per "
                         f"source and reason; the counts are complete.{more})")
        return "\n".join(lines)

    def _lines_of(self, labels: dict[str, str], sources: set[str]) -> list[str]:
        """lines() for some sources only."""
        keep = LossReport(by_source={s: c for s, c in self.by_source.items() if s in sources})
        return keep.lines(labels)

    def to_state(self, today: str) -> dict[str, Any]:
        return {"at": today, "by_source": self.by_source,
                "dropped": [list(item) for item in self.dropped], "notes": self.notes}


# An alert sender is named as "mostly old jobs" from this many new jobs on (13 Nov).
ALERT_AGE_MIN = 5


@dataclass
class SweepSummary:
    new: int = 0
    updated: int = 0
    reposts: int = 0
    skipped: int = 0
    skipped_by: dict[str, int] = field(default_factory=dict)  # reason -> count
    not_written: list[str] = field(default_factory=list)  # jobs Notion refused
    loss: LossReport = field(default_factory=LossReport)  # every posting, per source
    labels: dict[str, str] = field(default_factory=dict)  # source -> name for people
    high_ghost: int = 0
    sources: dict[str, int] = field(default_factory=lambda: {"gmail": 0, "adzuna": 0, "ats": 0})
    not_supported: int = 0
    notes: list[str] = field(default_factory=list)
    high_ghost_jobs: list[str] = field(default_factory=list)
    blocked: str | None = None
    # For the friendly Telegram summary.
    countries: list[str] = field(default_factory=list)  # Config countries.active, in order
    new_by_country: dict[str, int] = field(default_factory=dict)
    not_checked: list[str] = field(default_factory=list)  # plain-language source problems
    not_kept: int = 0  # new jobs below today's best-match cut (sweep.daily_new_limit)
    other_cities: int = 0  # new postings of a job already saved, in another city
    too_senior: int = 0  # asked for more years than screening.max_years_required
    too_old: int = 0  # new postings older than sweep.max_posted_age_days
    teasers: int = 0  # FETCH-33 B: short teasers without a full advert, not saved
    max_age_days: int | None = None
    ats_age_days: int | None = None  # company career sites (sweep.ats.max_posted_age_days)
    needs_language: int = 0  # needs a language other than English (sweep/fit.py)
    b2b_only: int = 0  # Poland, B2B contract only (sweep/fit.py)
    for_graduates: int = 0  # only for recent graduates (sweep/fit.py, SCREEN-22)
    no_sponsorship: int = 0  # no visa sponsorship or relocation stated (sweep/fit.py)
    fully_remote: int = 0  # the description says fully remote (sweep/fit.py, 23 Oct)
    low_match: int = 0  # below sweep.min_skill_match of your tools (sweep/runner.py)
    full_read: int = 0  # job pages that gave a full description (sweep/fulltext.py)
    blocked_sites: list[str] = field(default_factory=list)  # "Name (HTTP 403)"
    no_board_sites: list[str] = field(default_factory=list)
    own_site_count: int = 0  # companies with their own job site, covered by alerts
    adzuna_line: str = ""  # FETCH-49: "Adzuna: Poland 210 of about 480 read (limit of 6 calls)"
    workday_line: str = ""  # LOG-08: "Workday: 10 of 35 sites read; 25 in the next runs"
    full_tried: int = 0
    linkedin_filled: list[str] = field(default_factory=list)  # sweep/crossmatch.py
    # FETCH-30 A: waiting jobs asked at freehire.me before the look-up, and those filled.
    freehire_asked: int = 0
    freehire_filled: list[str] = field(default_factory=list)
    direct_links: list[str] = field(default_factory=list)  # sweep/job_links.py
    direct_links_tried: int = 0
    direct_links_again: int = 0  # searches or browser pages ran out: next sweep
    ghost_jobs: list[str] = field(default_factory=list)  # not on the company's site: skipped
    same_link_jobs: list[str] = field(default_factory=list)  # link of another row: skipped
    closed_jobs: list[str] = field(default_factory=list)  # closed postings, now Expired
    reopened: list[str] = field(default_factory=list)  # Expired jobs that are open again
    closed_checked: int = 0  # job links opened by the link check of this /fetch
    no_company: list[str] = field(default_factory=list)  # the alert showed no company
    reposted: list[str] = field(default_factory=list)  # reposting sites' jobs deleted (4 Nov)
    details_filled: list[str] = field(default_factory=list)  # Target Companies columns (5 Nov)
    new_checked: int = 0  # FETCH-18 step 3: new jobs whose page was read at the end
    new_full: int = 0  # ... with a full description
    new_without: list[str] = field(default_factory=list)  # "Company, Role (place): why"
    new_without_ids: list[str] = field(default_factory=list)  # their page ids (FETCH-26)
    research_line: str = ""  # FETCH-43: what went into the table "JD research"
    # FETCH-26 A: new jobs of the last 7 days with a description, and all of them.
    rate_full: int = 0
    rate_total: int = 0
    not_on_site_yet: int = 0  # not on the company's site at the first check
    site_unchecked: int = 0  # the company's site could not be checked
    tidied: tuple[int, int, int] | None = None  # old descriptions: checked, rewritten, left
    backfilled: list[str] = field(default_factory=list)  # sweep/backfill.py
    alert_emails: int | None = None  # email alerts read (None: the source did not run)
    site_missed: list[str] = field(default_factory=list)  # sweep/discover.py
    form_employers: list[str] = field(default_factory=list)  # FETCH-44: found this /fetch
    new_companies: int = 0  # new suggestions for /newcompanies (sweep/discover.py)
    learned_boards: int = 0  # learned job boards read in this /fetch (sweep/auto_boards.py)
    # 13 Nov (fetch idea 3): new alert jobs per alert sender: [too old, all]
    alert_age: dict[str, list[int]] = field(default_factory=dict)
    boards_learned: list[str] = field(default_factory=list)  # new ones this /fetch
    tidy: list[str] = field(default_factory=list)  # sweep/inbox_tidy.py
    watch: Watch = field(default_factory=Watch)  # dropped titles for the audit

    def slow_alerts(self) -> list[tuple[str, int, int]]:
        """Alert senders whose new jobs were mostly too old (at least ALERT_AGE_MIN jobs,
        at least half of them too old), most old jobs first."""
        slow = [(board, old, total) for board, (old, total) in self.alert_age.items()
                if total >= ALERT_AGE_MIN and old * 2 >= total]
        return sorted(slow, key=lambda item: (-item[1], item[0]))

    def _skipped_detail(self) -> str:
        if not self.skipped_by:
            return ""
        parts = sorted(self.skipped_by.items(), key=lambda item: -item[1])
        return " (" + ", ".join(f"{SKIP_WORDS.get(why, why)}: {n}" for why, n in parts) + ")"

    def text(self) -> str:
        if self.blocked:
            return self.blocked
        lines = [
            f"Sweep done: {self.new} new, {self.updated} updated, {self.reposts} reposts, "
            f"{self.skipped} skipped (out of scope), {self.high_ghost} high ghost risk. "
            f"Sources: gmail {self.sources.get('gmail', 0)}, "
            f"adzuna {self.sources.get('adzuna', 0)}, ats {self.sources.get('ats', 0)}. "
            f"Not supported: {self.not_supported} companies."
        ]
        lines.extend(self.notes)
        if self.high_ghost_jobs:
            lines.append("High ghost risk (kept, check before applying):")
            lines.extend(f"- {job}" for job in self.high_ghost_jobs)
        return "\n".join(lines)

    def not_for_you(self) -> int:
        """Postings left out: wrong title, place, years, age, language, contract, skills."""
        return (self.skipped + self.not_kept + self.too_senior + self.too_old
                + self.needs_language + self.b2b_only + self.no_sponsorship
                + self.for_graduates + self.fully_remote
                + self.low_match + self.other_cities)

    def rate_line(self) -> str:
        """FETCH-26 A: "Descriptions: X of Y new jobs. Last 7 days: Z%. Go-live needs 90%." """
        from jobengine.sweep import jd_rate

        return jd_rate.line(self.new_full, self.new_checked, self.rate_full, self.rate_total)

    def wait_for_jd(self) -> int:
        """Jobs looked up in this run, new or older, whose page the bot could not read: they
        wait for /jd."""
        return self.not_on_site_yet + self.site_unchecked

    def short_text(self) -> str:
        """The /fetch message for Telegram (23 Nov, your ask: the long one tired you to read;
        it now goes to the Run Log row in Notion). Only what happened and what needs you."""
        if self.blocked:
            return self.blocked
        flags = " · ".join(
            f"{COUNTRY_FLAGS.get(c, '')} {self.new_by_country.get(c, 0)}".strip()
            for c in (self.countries or sorted(self.new_by_country)))
        lines = ["✅ Job search finished", "",
                 f"\U0001F195 New jobs: {self.new}" + (f" ({flags})" if flags else "")]
        if self.new_checked or self.rate_total:  # FETCH-18 step 3, FETCH-26 A
            lines.append(f"\U0001F4C4 {self.rate_line()}")
        if self.freehire_asked:  # FETCH-30 A
            lines.append(f"\U0001F4C4 From freehire.me for waiting jobs: "
                         f"{len(self.freehire_filled)} of {self.freehire_asked} asked")
        if self.direct_links_tried:  # FETCH-19 E: the jobs looked up, and those left
            done = max(0, self.direct_links_tried - self.direct_links_again)
            lines.append(f"\U0001F3AF Own job link found: {len(self.direct_links)} of {done} "
                         "looked up" + (f", {self.direct_links_again} wait for the next /fetch"
                                        if self.direct_links_again else ""))
        if self.teasers:
            lines.append(f"\u2702\uFE0F Short teasers left out: {self.teasers} (/fetchreport "
                         "teaser)")
        if self.closed_jobs:
            lines.append(f"\U0001F9F9 Closed jobs taken off your list: {len(self.closed_jobs)}")
        if self.reopened:
            lines.append(f"\U0001F513 Open again on the company's own board, back on your list: "
                         f"{len(self.reopened)}")
        lines.append(f"\U0001F501 Seen before: {self.updated + self.reposts} · "
                     f"\U0001F6AB Not for you: {self.not_for_you()}")
        if self.workday_line:
            lines.append(f"\U0001F3E2 {self.workday_line}")
        # only when jobs were left unread or something was refused
        if any(w in self.adzuna_line for w in ("limit of", "refused", "no answer")):
            lines.append(f"\U0001F50E {self.adzuna_line}")
        todo = []
        if self.new_without:  # FETCH-18 step 3: each with its reason in the Run Log page
            todo.append(f"{len(self.new_without)} new job(s) without a full description wait "
                        "for /jd: the Run Log page lists each with its reason")
        elif self.wait_for_jd():
            # LOG-23 (31 Dec): "27 new job(s) wait for /jd" under "New jobs: 0". These are the
            # jobs looked up in this run, also the older ones; the new ones have the line above.
            todo.append(f"{self.wait_for_jd()} job(s) were looked up and still wait for /jd "
                        "(the bot could not read their page)")
        if self.not_written:
            todo.append(f"{len(self.not_written)} job(s) could not be saved to Notion")
        if self.alert_emails == 0:
            todo.append("no alert email was read: check the Gmail labels and /health")
        todo.extend(self.not_checked)
        if todo:
            lines += ["", "⚠️ For you:"] + [f"- {item}" for item in todo]
        return "\n".join(lines)

    def friendly_text(self) -> str:
        """The full plain-language report (since 23 Nov in the Run Log row's page; Telegram
        gets short_text)."""
        if self.blocked:
            return self.blocked
        lines = [
            "\u2705 Job search finished",
            "",
            f"\U0001F195 New jobs added to Notion: {self.new}",
        ]
        for country in self.countries or sorted(self.new_by_country):
            flag = COUNTRY_FLAGS.get(country, "")
            lines.append(f"{flag} {country}: {self.new_by_country.get(country, 0)}".strip())
        if self.alert_emails is not None:
            lines.append(f"\U0001F4E7 Email alerts: {self.alert_emails} email(s) read, "
                         f"{self.sources.get('gmail', 0)} job(s) found in them (/alertcheck "
                         "shows each email)")
        lines.extend(f"\U0001F9F9 {line}" for line in self.tidy)
        lines += [
            "",
            f"\U0001F4C9 Weaker matches not saved (daily limit): {self.not_kept}",
        ]
        if self.too_senior:
            lines.append(f"\U0001F6B7 Asked for more experience than you have (not saved): "
                         f"{self.too_senior}")
        if self.too_old:
            # max_age_days 2 keeps today and the 2 days before: "the last 3 days".
            days = (self.max_age_days or 0) + 1
            when = "before today" if days == 1 else f"before the last {days} days"
            if self.ats_age_days:
                when += f" (company sites: {self.ats_age_days} days)"
            lines.append(f"\U0001F5D3 Posted {when} (not saved): {self.too_old}")
            slow = self.slow_alerts()
            if slow:
                lines.append("   Mostly old jobs from these alerts: " + ", ".join(
                    f"{board} {old} of {total}" for board, old, total in slow)
                    + ". Set them to daily and \"past 24 hours\" on the site.")
        if self.teasers:
            lines.append(f"\u2702\uFE0F Short teasers left out (no full advert found, not "
                         f"saved): {self.teasers}")
        if self.needs_language:
            lines.append(f"\U0001F5E3 Needs a language other than English (not saved): "
                         f"{self.needs_language}")
        if self.b2b_only:
            lines.append(f"\U0001F4DD B2B contract only (not saved): {self.b2b_only}")
        if self.for_graduates:
            lines.append("Skipped, only for recent graduates: "
                         f"{self.for_graduates}")
        if self.no_sponsorship:
            lines.append(f"\U0001F6C2 No visa sponsorship or relocation (not saved): "
                         f"{self.no_sponsorship}")
        if self.fully_remote:
            lines.append(f"\U0001F3E0 Fully remote, you want office or hybrid (not saved): "
                         f"{self.fully_remote}")
        if self.low_match:
            lines.append(f"\U0001F9E9 Too few of your skills (not saved): {self.low_match}")
        if self.other_cities:
            lines.append(f"\U0001F4CD Same job in another city (not saved again): "
                         f"{self.other_cities}")
        if self.full_tried:
            lines.append(f"\U0001F4C4 Full descriptions read from the job page: "
                         f"{self.full_read} of {self.full_tried}")
        if self.linkedin_filled:
            lines.append(f"\U0001F517 Descriptions taken from the same job on another site "
                         f"(alerts, Adzuna snippets; no /jd needed): {len(self.linkedin_filled)}")
            lines.extend(f"- {job}" for job in self.linkedin_filled)
        if self.freehire_asked:  # FETCH-30 A
            lines.append(f"\U0001F4C4 Descriptions from freehire.me for waiting jobs (for "
                         f"reading only): {len(self.freehire_filled)} of "
                         f"{self.freehire_asked} asked")
            lines.extend(f"- {job}" for job in self.freehire_filled[:30])
        if self.new_checked or self.rate_total:  # FETCH-18 step 3, FETCH-26 A
            lines.append(f"\U0001F4C4 {self.rate_line()}")
            if self.new_without:
                lines.append("Without one (they wait for /jd, with the reason):")
                lines.extend(f"- {job}" for job in self.new_without)
            if self.research_line:
                lines.append(self.research_line)
        if self.direct_links_tried:
            done = max(0, self.direct_links_tried - self.direct_links_again)
            lines.append(f"\U0001F3AF Own job link found on the company's site (screening reads "
                         f"it, the autopilot can apply): {len(self.direct_links)} of "
                         f"{done} alert jobs looked up")
            lines.extend(f"- {job}" for job in self.direct_links[:10])
            if self.direct_links_again:
                lines.append(f"- {self.direct_links_again} wait for the next /fetch (this "
                             "/fetch's time, searches or browser pages ran out)")
            if self.not_on_site_yet:
                lines.append(f"- {self.not_on_site_yet} not on the company's own job list "
                             "(likely ghost jobs): not looked up again, they wait for /jd")
            if self.site_unchecked:
                lines.append(f"- {self.site_unchecked} whose company site could not be checked "
                             "(no careers page found, or no answer): they wait for /jd")
            if self.same_link_jobs:
                lines.append(f"- {len(self.same_link_jobs)} the same job as a row already in "
                             "Notion (its link is that row's link): skipped, the other row "
                             "keeps it")
                lines.extend(f"  - {job}" for job in self.same_link_jobs[:10])
        if self.details_filled:
            lines.append(f"\U0001F3E2 Target Companies details filled (empty columns of the "
                         f"companies the bot added): {len(self.details_filled)}")
            lines.extend(f"- {c}" for c in self.details_filled[:10])
            if len(self.details_filled) > 10:
                lines.append(f"- and {len(self.details_filled) - 10} more")
        if self.no_company:
            lines.append(f"\u2753 Alert jobs without a company name (noted on each page; the "
                         f"Unscreened ones skipped): {len(self.no_company)}")
            lines.extend(f"- {job}" for job in self.no_company[:10])
        if self.reposted:
            lines.append(f"\U0001F5D1 Deleted from Notion, posted by a site that reposts other "
                         f"companies' jobs (not the employer): {len(self.reposted)}")
            lines.extend(f"- {job}" for job in self.reposted[:10])
        if self.closed_jobs or self.closed_checked:
            lines.append(f"\U0001F9F9 Closed jobs taken off your list (Status Expired): "
                         f"{len(self.closed_jobs)} ({self.closed_checked} job links checked)")
            lines.extend(f"- {job}" for job in self.closed_jobs[:10])
            if len(self.closed_jobs) > 10:
                lines.append(f"- and {len(self.closed_jobs) - 10} more")
        if self.reopened:
            lines.append(f"\U0001F513 Were Expired, open again on the company's own board (back "
                         f"as Screened or New): {len(self.reopened)}")
            lines.extend(f"- {job}" for job in self.reopened[:30])
        if self.ghost_jobs:
            lines.append(f"\U0001F47B Not on the company's own site at two checks, skipped as "
                         f"likely ghost jobs (noted on each page): {len(self.ghost_jobs)}")
            lines.extend(f"- {job}" for job in self.ghost_jobs[:10])
        if self.tidied is not None:
            checked, rewritten, left = self.tidied
            line = (f"\U0001F9F9 Old descriptions tidied (DEV): {checked} pages checked, "
                    f"{rewritten} rewritten")
            lines.append(line + (f", {left} still to check at the next /fetch" if left
                                 else ", all old pages done"))
        if self.backfilled:
            lines.append(f"\U0001F4DD Saved jobs that waited for a description, now filled "
                         f"(/screen can screen them): {len(self.backfilled)}")
            lines.extend(f"- {job}" for job in self.backfilled[:10])
        lines += [
            f"\U0001F501 Already in Notion, seen again: {self.updated + self.reposts}",
            f"\U0001F6AB Not a match (skipped): {self.skipped}{self._skipped_detail()}",
        ]
        if self.loss.by_source:
            lines += ["", "\U0001F4CA Where the postings went (per source; /fetchreport "
                          "lists the dropped jobs):"]
            lines.extend(self.loss.lines(self.labels))
            lines.extend(self.loss.notes)
        if self.high_ghost_jobs:
            lines += ["", f"\u26A0\uFE0F Possible ghost jobs (listed for a long time): "
                          f"{self.high_ghost}"]
            lines.extend(f"- {job}" for job in self.high_ghost_jobs)
        if self.workday_line:
            lines += ["", f"\U0001F3E2 {self.workday_line}"]
        if self.blocked_sites or self.no_board_sites:
            lines += ["", "\U0001F3E2 Company sites we could not read:"]
            # LOG-09: the counts, so they can be held against the Run Log's Sites blocked.
            if self.blocked_sites:
                lines.append(f"- Blocked us ({len(self.blocked_sites)}): "
                             f"{_names(self.blocked_sites)}")
            if self.no_board_sites:
                lines.append(f"- No job board found ({len(self.no_board_sites)}): "
                             f"{_names(self.no_board_sites)}")
            lines.append("Put their job board link (for example the myworkdayjobs.com or "
                         "greenhouse.io page) in Careers URL in Target Companies. /sources "
                         "lists them all.")
        if self.own_site_count:
            lines += ["", f"\U0001F3E0 Own job sites, covered by your alerts (not read here): "
                          f"{self.own_site_count} companies"]
        if self.site_missed:
            lines += ["", f"\U0001F573 Jobs another source found that the company's own job "
                          f"board did not list: {len(self.site_missed)}"]
            lines.extend(f"- {job}" for job in self.site_missed[:10])
            lines.append("Check their Careers URL in Target Companies (it may point to the "
                         "wrong board).")
        if self.new_companies:
            lines += ["", f"\U0001F50E New companies hiring for your roles, not in Target "
                          f"Companies: {self.new_companies}. /newcompanies to add them"]
        if self.form_employers:  # FETCH-44
            lines += ["", f"\U0001F916 Companies whose form the autopilot can fill: "
                          f"{'; '.join(self.form_employers[:8])}. /newcompanies to add them"]
        if self.learned_boards or self.boards_learned:
            new = (f"; new: {', '.join(self.boards_learned[:5])}"
                   + (f" and {len(self.boards_learned) - 5} more"
                      if len(self.boards_learned) > 5 else "")) if self.boards_learned else ""
            lines += ["", f"\U0001F4CB Company job boards learned from job links, read too: "
                          f"{self.learned_boards}{new}"]
        if self.not_written:
            lines += ["", f"\u26A0\uFE0F Could not be saved to Notion (the rest were saved; "
                          f"details in the log): {len(self.not_written)}"]
            lines.extend(f"- {job}" for job in self.not_written[:10])
        if self.not_checked:
            lines += ["", "\u2139\uFE0F Not checked this time:"]
            lines.extend(f"- {item}" for item in self.not_checked)
        return "\n".join(lines)


SKIP_WORDS = {"title not in scope": "title not DevOps-type", "title excluded": "senior or "
              "other excluded title", "location not recognised": "place not recognised",
              "country not active": "other country"}


def _names(items: list[str], limit: int = 8) -> str:
    shown = ", ".join(items[:limit])
    return f"{shown} and {len(items) - limit} more" if len(items) > limit else shown


@dataclass(frozen=True)
class TargetCompany:
    """A Target Companies row (read only)."""

    name: str
    careers_url: str
    ats_platform: str  # Greenhouse, Lever, SmartRecruiters, Workday, Custom or Unknown
    active: bool
    region: str | None = None
