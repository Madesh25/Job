"""Job alert emails (spec section 3.1).

Links in the emails are only read, never requested: tracking and redirect links are stored
exactly as they are. LinkedIn jobs are known only from these emails.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from email.utils import parseaddr
from typing import Any
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Tag

from jobengine.gmail_reader import GmailMessage
from jobengine.settings import Settings
from jobengine.sweep.models import RawPosting, SourceResult
from jobengine.sweep.normalize import canon

SOURCE = "gmail"
MAX_CARD_PARENTS = 4
MAX_CARD_LINES = 10
MAX_LINE_CHARS = 120
MAX_DROPPED_SHOWN = 3  # per email in /alertcheck
# "co.brick · Warsaw, Mazowieckie, Poland (Hybrid)": company and place on one line.
_JOINED = re.compile(r"\s+[\u00b7\u2022|]\s+")
# Button and badge lines inside a card link, never a place or a company.
CARD_BUTTONS = {"apply", "easy apply", "be the first to apply", "be the first to apply!",
                "actively recruiting", "new", "promoted"}
# Badge lines in a card, never a title, company or place (compared after canon): Pracuj.pl
# puts "!" before the title and "Najlepiej dopasowana", "Nowosc!" or "Hit!" after it.
CARD_BADGES = {"", "new", "promoted", "najlepiej dopasowana", "nowosc", "hit", "pilne",
               "nowa oferta", "polecana", "top", "wyprzedz innych kandydatow"}
# A salary line in a card ("20400-28800 zl netto (+ VAT) / mies.", "130 zl / godz.").
_SALARY = re.compile(r"\d.*(?:z\u0142|pln|eur|\u20ac|/\s*(?:mies|godz|month|hour|h)\b)",
                     re.IGNORECASE)
DEFAULT_LAYOUT = ["title", "company"]
# An employer rating line ("3.9 ★", "4,3 ★"): Glassdoor puts it between the company and
# the title (Phase 22 Q-14, 8 Nov: titles "BNP Paribas", companies "3.9 ★"). Never a field.
_RATING = re.compile(r"^\d(?:[.,]\d)?\s*★?$|^★\s*\d(?:[.,]\d)?$")
# LinkedIn titles can carry extras after " | " ("DevOps Engineer | Hybrid | Dublin | Up to
# EUR 65K", "System Engineer / Site Reliability Engineer | 1."): the title is the first part,
# never split into the company (30 Oct: rows with the company "Hybrid" and "1").
_TITLE_EXTRAS = re.compile(r"\s+\|\s+")


# FETCH-01 (9 Dec): LinkedIn alert links carry trackingId, midToken and otpToken (a login
# token): they were saved whole in the URL column and the "Earlier link" line. Only the
# job's own address is kept, built from the alert link itself (never opened).


# FETCH-02 (9 Dec retest): the other boards' links kept the mail's tracking too: JustJoin IT
# utm_ and d=, Glassdoor guid, uido, jrtk and more, IrishJobs a click.irishjobs.ie tracking
# link. Boards whose job address is the path keep no query at all; Glassdoor keeps only the
# job number; any other link loses the known tracking keys.
PATH_ONLY_BOARDS = ("JustJoin IT", "RocketJobs", "NoFluffJobs", "Pracuj.pl", "theprotocol.it",
                    "Bulldogjob", "IrishJobs.ie", "Jobs.ie", "IamExpat")
KEEP_KEYS = {"Glassdoor": ("jl", "jobListingId")}
TRACKING_KEYS = frozenset({
    "d", "guid", "uido", "jrtk", "src", "t", "ao", "s", "pos", "cs", "cb", "ea", "ist", "ast",
    "vt", "slr", "exst", "extid", "gclid", "fbclid", "mc_cid", "mc_eid", "trk", "trackingid",
    "refid", "midtoken", "midsig", "otptoken", "eid", "lipi", "sid", "ref", "source", "campaign",
    "cmp", "email", "token", "uid", "userid", "subscriberid"})
# Parameters a tracking link carries the real address in (decoded, never requested: the
# board may be on fulltext.blocked_hosts, which is never opened, not even this way).
TARGET_KEYS = ("url", "u", "target", "redirect", "redirect_url", "dest", "destination", "link",
               "to", "goto", "r")
TRACKING_HOSTS = ("click.", "track.", "links.", "link.", "email.", "e.")
# FETCH-04 (14 Dec, full test): IrishJobs' click.irishjobs.ie links carry the job's address
# encrypted, not in the query, so FETCH-02 kept the whole mail tracking link. The board's own
# search page for the title is saved instead: no tracking, never opened by the bot (the board
# is on fulltext.blocked_hosts), and one tap away for you. Same jobs are still found by
# company, title and city (the Dedupe key), never by this link.
SEARCH_PAGES = {"IrishJobs.ie": "https://www.irishjobs.ie/jobs/{path}?sort=2"}


def search_page(board: str, title: str) -> str | None:
    """The board's search page for a job title, or None when the board has none."""
    from urllib.parse import quote

    words = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    if board not in SEARCH_PAGES or not words:
        return None
    return SEARCH_PAGES[board].format(path=quote(words))


def _target_in(href: str) -> str | None:
    """The job address a tracking link carries in its query, decoded, or None."""
    from urllib.parse import parse_qsl

    for key, value in parse_qsl(urlsplit(href).query):
        if key.lower() in TARGET_KEYS and value.lower().startswith("https://") \
                and "linkedin" not in value.lower():
            return value
    return None


def job_link(board: str, href: str, posting_id: str | None, title: str = "") -> str:
    """The link to keep for a job in an alert: LinkedIn's bare job address (same host,
    /jobs/view/<id>/, no query); for the other boards the job's own address without the
    mail's tracking (FETCH-02), or the board's search page for the title when the address
    cannot be read from the tracking link (FETCH-04). Nothing is requested here."""
    from urllib.parse import parse_qsl, urlencode, urlunsplit

    if board == "LinkedIn":
        parts = urlsplit(href)
        if not posting_id or not posting_id.isdigit() or not parts.hostname:
            return href
        return f"https://{parts.hostname}/jobs/view/{posting_id}/"
    host = (urlsplit(href).hostname or "").lower()
    target = _target_in(href) if host.startswith(TRACKING_HOSTS) else None
    if target:
        href = target  # IrishJobs and others: the address inside the tracking link
    parts = urlsplit(href)
    if not parts.hostname or parts.hostname.lower().startswith(TRACKING_HOSTS):
        # A tracking link without the address in it: the board's search page for the title
        # (FETCH-04), else kept as it is; never opened either way.
        return search_page(board, title) or href
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    if board in KEEP_KEYS:
        pairs = [(k, v) for k, v in pairs if k in KEEP_KEYS[board]]
    elif board in PATH_ONLY_BOARDS:
        pairs = []
    else:
        pairs = [(k, v) for k, v in pairs
                 if not k.lower().startswith("utm_") and k.lower() not in TRACKING_KEYS]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(pairs), ""))


def title_only(text: str) -> str:
    """A title line without what follows " | "."""
    return _TITLE_EXTRAS.split(text.strip())[0].strip(" -|,") or text.strip()


def board_for_sender(sender: str, sender_boards: Mapping[str, str]) -> str:
    """Board name from the sender's domain; the longest matching configured domain wins."""
    address = parseaddr(sender)[1].lower()
    domain = address.rsplit("@", 1)[-1] if "@" in address else ""
    matches = [d for d in sender_boards if domain == d or domain.endswith("." + d)]
    return sender_boards[max(matches, key=len)] if matches else "Other"


def _lines(node: Tag) -> list[str]:
    """The text lines of a node, without badge lines ("!", "Hit!") that are never a field."""
    lines = [line.strip() for line in node.get_text("\n").split("\n") if line.strip()]
    return [line for line in lines
            if canon(line) not in CARD_BADGES and not _RATING.match(line)]


def _split_salary(lines: list[str]) -> tuple[list[str], str | None]:
    """The card lines after the title without salary lines and without lines ending in "!"
    (Pracuj.pl badges: "Spiesz sie!", "Tu zarobisz najwiecej!"), and the first salary."""
    salary = next((line for line in lines if _SALARY.search(line)), None)
    return [line for line in lines
            if not _SALARY.search(line) and not line.endswith("!")], salary


def card_fields(anchor: Tag, title: str) -> tuple[str, str, tuple[str, ...], str | None]:
    """(company, location, other card lines, salary) from the card around an anchor, or
    ("(unknown)", "", (), None). The line after the title is the company, the next the place;
    "Company · Place" on one line (LinkedIn) is split, and a salary line between them
    (Pracuj.pl) is taken out. The other lines are kept so the place can still be found when
    it is not where expected."""
    node = anchor
    for _ in range(MAX_CARD_PARENTS):
        node = node.parent
        if not isinstance(node, Tag):
            break
        lines = _lines(node)
        if 2 <= len(lines) <= MAX_CARD_LINES and all(len(line) < MAX_LINE_CHARS
                                                    for line in lines):
            if title in lines:
                rest, salary = _split_salary(lines[lines.index(title) + 1:])
                if not rest:
                    continue  # only the title and a badge here: the card is further up
                parts = _JOINED.split(rest[0])
                if len(parts) > 1:
                    company, others = parts[0], [*parts[1:], *rest[1:]]
                else:
                    company, others = rest[0], rest[1:]
                return company, (others[0] if others else ""), tuple(others[1:4]), salary
            break
    return "(unknown)", "", (), None


def anchor_fields(lines: list[str], layout: list[str]) -> tuple[str, str, str, tuple[str, ...]]:
    """(title, company, location, other lines) when the link holds the whole card, as in
    LinkedIn's newer alerts ("DevOps Engineer" / "eir Ireland · Dublin") or JustJoin IT
    ("EPAM Systems" / "Katowice" / "Lead HPC Kubernetes Engineer" / salary ...). `layout`
    names the first lines in order (title, company, place); "Company · Place" on one line is
    split. Lines after the layout are kept as other card lines."""
    parts: list[str] = []
    for line in lines:
        if len(parts) >= len(layout):
            parts.append(line)
        elif layout[len(parts)] == "title":  # the title line is never split into fields
            parts.append(title_only(line))
        else:
            parts.extend(_JOINED.split(line))
    fields = dict(zip(layout, parts, strict=False))
    others = tuple(p for p in parts[len(layout):] if canon(p) not in CARD_BUTTONS)
    title = fields.get("title", "")
    company = fields.get("company") or "(unknown)"
    place = fields.get("place") or (others[0] if others else "")
    if "place" not in fields and others:
        others = others[1:]
    return title, company, place, others[:3]


def _looks_like_title(text: str, ignore: list[str], exact: set[str] | None = None) -> bool:
    if not 3 <= len(text) <= MAX_LINE_CHARS or "@" in text or not re.search(r"[A-Za-z]", text):
        return False
    value = canon(text)
    if exact and value in exact:
        return False
    return not any(canon(term) in value for term in ignore)


def fallback_posting_id(board: str, title: str, company: str) -> str:
    return hashlib.sha1(f"{board}|{title}|{company}".encode()).hexdigest()[:16]


def parse_alert(message: GmailMessage, gmail_cfg: Mapping[str, Any]) -> list[RawPosting]:
    """Postings found in one alert email."""
    board = board_for_sender(message.sender, gmail_cfg.get("sender_boards") or {})
    patterns = gmail_cfg.get("job_url_patterns") or {}
    pattern = re.compile(patterns[board]) if board in patterns else None
    ignore = list(gmail_cfg.get("ignore_link_texts") or [])
    # Whole link texts that are never jobs ("more" under each IrishJobs card).
    exact = {canon(t) for t in gmail_cfg.get("ignore_link_exact") or []}
    layout = list((gmail_cfg.get("card_layouts") or {}).get(board) or DEFAULT_LAYOUT)
    # A board that only lists one country's jobs (JustJoin IT: Poland) gives that country
    # when the card names only a city, or no place at all.
    home = (gmail_cfg.get("board_country") or {}).get(board)
    soup = BeautifulSoup(message.html, "html.parser")

    # First pass: group anchors by the job they point to, keeping the one with text.
    found: dict[str, tuple[Tag, str, str | None]] = {}
    for anchor in soup.find_all("a", href=True):
        href = anchor["href"].strip()
        text = anchor.get_text(" ", strip=True)
        if pattern is not None:
            match = pattern.search(href)
            if not match:
                continue
            posting_id = match.group(match.lastindex) if match.lastindex else None
            key = f"id:{posting_id}" if posting_id else f"url:{href}"
        else:
            if not href.lower().startswith(("http://", "https://")):
                continue
            if not _looks_like_title(text, ignore, exact):
                continue
            posting_id = None
            key = f"url:{href}"
        if key not in found or (text and not found[key][0].get_text(strip=True)):
            found[key] = (anchor, href, posting_id)

    postings = []
    for anchor, href, posting_id in found.values():
        lines = _lines(anchor)
        if not lines:
            continue
        salary = None
        if len(lines) >= 2:  # the link holds the whole card
            title, company, location, others = anchor_fields(lines, layout)
            if not title:
                continue
        else:
            company, location, others, salary = card_fields(anchor, lines[0])
            title = title_only(lines[0])
        href = job_link(board, href, posting_id, title)
        postings.append(
            RawPosting(
                source=SOURCE,
                board=board,
                title=title,
                company=company,
                location_text=location,
                url=href,
                posting_id=posting_id or fallback_posting_id(board, title, company),
                salary_text=f"{salary} ({board})" if salary else None,
                # The alert does not say when the job was posted: the day the email came is
                # the latest it can be (14 of 36 rows had no Posted date on 6 Oct).
                posted_date=message.received,
                description=None,
                location_area=(*others, *([home] if home else [])),
            )
        )
    return postings


def collect(messages: list[GmailMessage], gmail_cfg: Mapping[str, Any]) -> list[RawPosting]:
    """Parse all messages; the same job link found twice in one run is kept once."""
    seen: set[tuple[str, str]] = set()
    postings = []
    for message in messages:
        for posting in parse_alert(message, gmail_cfg):
            key = (posting.board, posting.posting_id)
            if key in seen:
                continue
            seen.add(key)
            postings.append(posting)
    return postings


def label_term(label: str) -> str:
    """Gmail's search term for a label: "Job Alerts" -> label:job-alerts."""
    return "label:" + re.sub(r"[\s/&]+", "-", label.strip().lower())


def alert_query(gmail_cfg: Mapping[str, Any]) -> str:
    """The Gmail search: the alert label or a known sender, in the last `days` days. Spam is
    searched too (23 Oct: Gmail put that day's LinkedIn alerts in Spam and /fetch never saw
    them), but only for the label or a known sender; without either, Spam stays out."""
    if gmail_cfg.get("query"):
        return str(gmail_cfg["query"])
    days = int(gmail_cfg.get("days") or 2)
    parts = []
    if gmail_cfg.get("label"):
        parts.append(label_term(str(gmail_cfg["label"])))
    senders = list(gmail_cfg.get("sender_boards") or {})
    if senders:
        parts.append("from:(" + " OR ".join(senders) + ")")
    if not parts:
        return f"newer_than:{days}d -in:spam -in:trash"
    return f"newer_than:{days}d -in:trash ({' OR '.join(parts)})"


TOKEN_NAMES = "GMAIL_ALERTS_TOKEN_JSON_m02 and GMAIL_ALERTS_TOKEN_JSON_mm"
MISSING = f"{TOKEN_NAMES} missing"


def mailboxes(s: Settings) -> list[tuple[str, str]]:
    """The alert mailboxes that have a token, as (name, token JSON): m02 (or the old
    GMAIL_ALERTS_TOKEN_JSON) and mm (two mailboxes since 6 Oct). The same token twice is
    read once."""
    found: list[tuple[str, str]] = []
    for name, token in (("m02", s.gmail_alerts_token_json_m02 or s.gmail_alerts_token_json),
                        ("mm", s.gmail_alerts_token_json_mm)):
        if token and all(token != known for _, known in found):
            found.append((name, token))
    return found


def _loader(token_json: str, gmail_cfg: Mapping[str, Any]) -> Callable[[], list[GmailMessage]]:
    from jobengine import gmail_reader

    def load_messages() -> list[GmailMessage]:
        service = gmail_reader.build_service(token_json)
        return gmail_reader.fetch_messages(
            service, alert_query(gmail_cfg), int(gmail_cfg.get("max_messages", 100)),
            include_spam=True)

    return load_messages


Loaders = list[tuple[str, Callable[[], list[GmailMessage]]]]


def _loaders(s: Settings, gmail_cfg: Mapping[str, Any],
             load_messages: Callable[[], list[GmailMessage]] | None) -> Loaders:
    if load_messages is not None:
        return [("", load_messages)]
    return [(name, _loader(token, gmail_cfg)) for name, token in mailboxes(s)]


TOKEN_FIX = "/gmailtoken shows how"


def _failure(exc: Exception) -> str:
    """F26-04 (7 Dec, Full test 1 B-04): /alertcheck said "JSONDecodeError: Extra data: line 2
    column 1 (char 418)" where /health and /gmailtoken say it plainly."""
    if isinstance(exc, json.JSONDecodeError):
        if exc.msg == "Extra data":
            return (f"the token secret holds the token and then more text (from line "
                    f"{exc.lineno}, character {exc.pos}): add a new secret version with only "
                    f"the one JSON object ({TOKEN_FIX})")
        return f"the token secret is not valid JSON: add a new secret version ({TOKEN_FIX})"
    text = str(exc)
    if "invalid_grant" in text:
        return ("Google refused the token (invalid_grant: expired or revoked): make a new one "
                f"({TOKEN_FIX})")
    return f"{type(exc).__name__}: {text[:200]}"


def _read(loaders: Loaders) -> tuple[list[tuple[str, GmailMessage]], dict[str, int],
                                     list[str]]:
    """Every mailbox's emails as (mailbox, message), the count per mailbox, and the
    failures ("mm: HttpError: ..."). One mailbox failing does not stop the other."""
    messages: list[tuple[str, GmailMessage]] = []
    counts: dict[str, int] = {}
    failures = []
    for name, load in loaders:
        try:
            found = load()
        except Exception as exc:  # the Google client raises many error types
            failures.append(f"{name}: {_failure(exc)}" if name else _failure(exc))
            continue
        counts[name] = len(found)
        messages.extend((name, message) for message in found)
    return messages, counts, failures


def fetch(
    s: Settings, load_messages: Callable[[], list[GmailMessage]] | None = None
) -> SourceResult:
    """Gmail source. load_messages is the fake; without it the real Gmail API is used for
    each alert mailbox."""
    gmail_cfg = s.sweep.get("gmail") or {}
    result = SourceResult(name=SOURCE)
    loaders = _loaders(s, gmail_cfg, load_messages)
    if not loaders:
        result.skipped_reason = f"gmail skipped: {MISSING}"
        return result
    messages, _, failures = _read(loaders)
    if failures and len(failures) == len(loaders):
        result.skipped_reason = f"gmail failed: {'; '.join(failures)}"
        return result
    result.notes.extend(f"gmail mailbox {failure}" for failure in failures)
    result.emails = len(messages)
    result.postings = collect([message for _, message in messages], gmail_cfg)
    boards = gmail_cfg.get("sender_boards") or {}
    for name, message in messages:  # for the inbox tidy: only mails a job was found in
        if message.id and parse_alert(message, gmail_cfg):
            result.alert_mails.setdefault(name, []).append(
                (message.id, board_for_sender(message.sender, boards), message.in_spam))
    return result


def _hosts(html: str) -> list[str]:
    """Link hosts in an email, most frequent first (to see why no job link matched)."""
    counts: dict[str, int] = {}
    for anchor in BeautifulSoup(html, "html.parser").find_all("a", href=True):
        host = (urlsplit(anchor["href"].strip()).hostname or "").lower()
        if host:
            counts[host] = counts.get(host, 0) + 1
    return sorted(counts, key=lambda h: -counts[h])


def check(s: Settings, load_messages: Callable[[], list[GmailMessage]] | None = None,
          limit: int = 100) -> str:
    """/alertcheck: each alert email the next /fetch would read, and the jobs found in it.
    Every email is listed (a long answer goes as several Telegram messages); before 5 Oct
    only 20 were, so 3 emails stayed hidden in test P2."""
    gmail_cfg = s.sweep.get("gmail") or {}
    loaders = _loaders(s, gmail_cfg, load_messages)
    if not loaders:
        return f"{MISSING}: email alerts are not read."
    found, counts, failures = _read(loaders)
    if failures and len(failures) == len(loaders):
        return f"Reading Gmail failed: {'; '.join(failures)}"
    failed = "".join(f"\nMailbox {failure} (failed)" for failure in failures)
    query = alert_query(gmail_cfg)
    if not found:
        return (f"No alert email found. Gmail search used:\n{query}\nCheck that the alerts "
                f"reach the mailbox and get the label (a Gmail filter).{failed}")
    named = len(loaders) > 1
    messages = [message for _, message in found]
    from jobengine.sweep.normalize import Rules, Skipped, normalize

    rules = Rules.from_config(s.sweep)
    countries = list(rules.locations)
    lines = [f"{len(messages)} alert email(s) found (search: {query})."]
    if named or failures:
        lines.append("Mailboxes: " + ", ".join(f"{name} {count}" for name, count in
                                               counts.items()) + failed)
    total = kept = 0
    distinct: set[tuple[str, str]] = set()
    distinct_kept: set[tuple[str, str]] = set()  # 7 Oct: "135 different" vs "113 in scope"
    for box, message in found[:limit]:
        board = board_for_sender(message.sender, gmail_cfg.get("sender_boards") or {})
        jobs = parse_alert(message, gmail_cfg)
        total += len(jobs)
        distinct.update((job.board, job.posting_id) for job in jobs)
        address = parseaddr(message.sender)[1] or message.sender
        dropped = [(job, result.reason) for job in jobs
                   if isinstance(result := normalize(job, rules, countries), Skipped)]
        kept += len(jobs) - len(dropped)
        out = {id(job) for job, _ in dropped}
        distinct_kept.update((job.board, job.posting_id) for job in jobs if id(job) not in out)
        fate = f", {len(jobs) - len(dropped)} in scope" if jobs else ""
        where = f"[{box}] " if named else ""
        lines.append(f"- {where}{board} | {address} | {message.subject[:70]}: {len(jobs)} job(s)"
                     f"{fate}")
        if not jobs:
            hosts = ", ".join(_hosts(message.html)[:5]) or "no links"
            lines.append(f"  no job link recognised; links go to: {hosts}")
        for job, reason in dropped[:MAX_DROPPED_SHOWN]:
            lines.append(f"  dropped: {job.title[:50]} | {job.company[:30]} | "
                         f"{job.location_text[:40] or '(no place)'}: {reason}")
        if len(dropped) > MAX_DROPPED_SHOWN:
            lines.append(f"  ... and {len(dropped) - MAX_DROPPED_SHOWN} more dropped")
    if len(messages) > limit:
        lines.append(f"... and {len(messages) - limit} more email(s).")
    spam = sorted({parseaddr(m.sender)[1] or m.sender for m in messages if m.in_spam})
    if spam:
        count = sum(1 for m in messages if m.in_spam)
        lines.append(f"⚠️ {count} of these emails are in Spam (read anyway). Gmail deletes Spam "
                     "after 30 days: mark them Not spam and add a Gmail filter with 'Never "
                     f"send it to Spam' for: {', '.join(spam)}.")
    lines.append(f"Jobs found in the emails shown: {total}, in scope (title and place): {kept}. "
                 f"Different jobs: {len(distinct)}, of them in scope: {len(distinct_kept)} "
                 "(the same job in several emails counts once in /fetch). /fetch then checks "
                 "age, experience, language, contract, sponsorship, skills and the daily "
                 "limit.")
    return "\n".join(lines)
