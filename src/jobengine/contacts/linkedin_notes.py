"""LinkedIn message drafts per contact (flow feature 12, 9 Oct).

The bot never opens LinkedIn and never sends anything there. Under a job's contacts the
"LinkedIn notes" button gives, for each contact, a connection note of at most NOTE_LIMIT
characters (LinkedIn's limit) to copy, and the name and company to search yourself:
engineers get a referral ask, recruiters and hiring managers a short interest note. The
wording comes from config/base.yaml `linkedin_notes` (a Notion Config key `linkedin.note_<type>`
wins), filled with the contact's first name, the role, the company's short name, the job's
matched skills ({stack}) and {applied} ("I applied for" once the job is Applied, else "I am
applying for"); it is cut at a word end to fit. No link (P11, 4 Dec: you send the job link
after they accept). No AI is used.
"""

from __future__ import annotations

import re
from typing import Any

from jobengine.contacts.models import HIRING, PEER, RECRUITER

NOTE_LIMIT = 300
TYPE_KEYS = {PEER: "peer", RECRUITER: "recruiter", HIRING: "hiring"}
# {applied}: "I applied for" once the job is Applied, else "I am applying for" (Phase 12,
# 28 Oct: the notes said "I applied" for jobs only Approved).
DEFAULTS = {
    "peer": ("Hi {first}, {applied} the {role} role at {company} ({link}). I work as a "
             "DevOps engineer on {stack}. Would you be open to referring "
             "me or sharing how the team works? Thank you, {me}"),
    "recruiter": ("Hi {first}, {applied} the {role} role at {company} ({link}) and would "
                  "be glad to talk. I am a DevOps engineer ready to relocate. Thank you, {me}"),
    "hiring": ("Hi {first}, {applied} the {role} role on your team at {company} ({link}). "
               "I would welcome a short chat about the role. Thank you, {me}"),
}
APPLIED, APPLYING = "I applied for", "I am applying for"
NO_LINK = "on your careers page"
# Job boards whose links are not the company's page: the note says NO_LINK instead.
BOARD_HOSTS = ("adzuna.", "jooble.", "indeed.", "glassdoor.", "nofluffjobs.", "justjoin.",
               "pracuj.", "irishjobs.", "jobs.ie", "iamexpat.", "freehire.")


def note_link(url: str | None) -> str:
    """The job link for a note: tracking parts removed; "" for a job board's own page."""
    from urllib.parse import urlsplit

    from jobengine.mail.fill import job_link

    link = job_link(url or "")
    host = (urlsplit(link).hostname or "").lower()
    return "" if not link or any(b in host for b in BOARD_HOSTS) else link


DEFAULT_STACK = "Kubernetes, Terraform and AWS"  # when the job's matched skills are unknown
# P11 / F25-23 (4 Dec): "at ABN AMRO International Services B.V." in a 300-character note.
# The name people say: no legal form, no trailing generic or country words.
BRANCH_TAIL = re.compile(r",?\s+(?:branch|oddzia[lł])\s+(?:in|w)\s+\S+(?:\s+\S+)?$", re.I)
GENERIC_TAIL = frozenset({
    "international", "services", "service", "group", "holding", "holdings", "global",
    "solutions", "technology", "technologies", "poland", "polska", "nederland", "netherlands",
    "ireland", "europe", "emea"})


def short_company(company: str | None) -> str:
    from jobengine.screen.add_link import short_company as without_legal_form

    # F27-05 (Full test 2 D-07): "Societe Generale Branch in Poland" read "Societe Generale
    # Branch in": a branch tail goes whole.
    name = BRANCH_TAIL.sub("", str(company or "")).strip() or str(company or "")
    shorter = without_legal_form(name)
    words = shorter.split()
    while len(words) > 1 and words[-1].casefold().strip(",.") in GENERIC_TAIL:
        words.pop()
    if shorter != name.strip() and name.isupper():
        # P27 / F25-33: a register name in capitals ("ASTRAL FOREST PROSTA SPÓŁKA AKCYJNA")
        # reads "Astral Forest"; short words stay as they are (ABB, IT).
        words = [w.capitalize() if len(w) > 3 else w for w in words]
    return " ".join(words) or name


def stack_words(skills: list[str], limit: int = 3) -> str:
    """"AKS, Terraform and Azure DevOps" from the job's matched skills (P11, F25-23: the
    peer note said "Kubernetes, Terraform and AWS" for an Azure job)."""
    names = list(dict.fromkeys(s.strip() for s in skills if s and s.strip()))[:limit]
    if not names:
        return DEFAULT_STACK
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def applied_words(status: str | None) -> str:
    return APPLIED if status in ("Applied", "Interview", "Offer") else APPLYING


def _fit(text: str) -> str:
    text = " ".join(text.split())
    if len(text) <= NOTE_LIMIT:
        return text
    cut = text[:NOTE_LIMIT]
    return cut[:cut.rfind(" ")].rstrip(",;") if " " in cut else cut


def note(template: str, *, name: str, role: str, company: str, link: str, me: str,
         status: str | None = None, stack: str = DEFAULT_STACK) -> str:
    """P11 / F25-23 (4 Dec, your words kept): no link in a connection note (send it after
    they accept: a link in a note reads as spam and eats the 300 characters), no "(on your
    careers page)" left behind, the short company name, the job's own stack."""
    first = (name or "there").split()[0]
    words = {"first": first, "role": role, "company": short_company(company), "me": me,
             "applied": applied_words(status), "stack": stack or DEFAULT_STACK}
    text = template.format_map(_Blank({**words, "link": ""}))
    text = re.sub(r"\s*\(\s*\)", "", text)  # "at EY ()." -> "at EY."
    return _fit(text)


class _Blank(dict):  # type: ignore[type-arg]
    """A template word the note does not know stays out (a Config template may name one)."""

    def __missing__(self, key: str) -> str:
        return ""


def notes(contacts: list[dict[str, Any]], *, role: str, company: str, link: str, me: str,
          templates: dict[str, str], status: str | None = None,
          stack: str = DEFAULT_STACK) -> str:
    """The message: one block per contact with a type that has a template."""
    blocks = []
    for c in contacts:
        kind = TYPE_KEYS.get(c.get("Type") or "")
        name = c.get("Name") or ""
        if not kind or not name:
            continue
        text = note(templates.get(kind) or DEFAULTS[kind], name=name, role=role,
                    company=company, link=link, me=me, status=status, stack=stack)
        blocks.append(f"{name} ({c.get('Type')}), search \"{name} {company}\" on LinkedIn:\n"
                      f"{text}\n({len(text)} characters)")
    if not blocks:
        return (f"No engineer, recruiter or hiring manager among the contacts of {company}, "
                f"{role}: no LinkedIn notes.")
    head = (f"LinkedIn notes for {company}, {role} (copy one into \"Add a note\" when you "
            f"connect; you send it yourself, at most {NOTE_LIMIT} characters; send the job "
            "link after they accept):")
    return "\n\n".join([head, *blocks])
