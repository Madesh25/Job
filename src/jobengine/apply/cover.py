"""Cover letter per job and the final resume's keyword cover (flow features 4 and 11, 9 Oct).

Cover letter: many EU application forms ask for one. After Approve resume, one AI call
writes 150 to 200 words for this job from the job description, the text of the approved
resume PDF (the resume already passed the V16 gate, so it is the truth to stay within) and
your own answers for experience, notice and start (apply/facts.py, 16 Oct). The letter is
checked before it is shown: it must not name any of the job's gaps (skills you do not have)
or other years than yours, it is cut to at most MAX_WORDS, and dashes are replaced. A
letter that fails is left out with a note; nothing is sent anywhere, you paste it yourself.

Keyword cover: the tools the job names that you have (the same list as "Skill match" on the
/pending card) and how many of them the final resume shows, so a resume that leaves out a
skill you have and the job asks for is seen before Approve resume.
"""

from __future__ import annotations

import io
import logging
import re
from dataclasses import dataclass
from typing import Any

from jobengine.apply import facts as facts_mod

log = logging.getLogger("jobengine.apply")

STAGE = "cover"  # Config model.cover, else model.tailor
MIN_WORDS, MAX_WORDS = 110, 220
MAX_TOKENS = 700
SYSTEM_PROMPT = """You write a short cover letter for a job application.
Rules (never break them):
- Use ONLY facts found in RESUME and FACTS. Never add a skill, tool, employer, number,
  degree or claim that RESUME does not contain. If the job asks for something RESUME does
  not show, do not mention it.
- 150 to 200 words, English, plain and specific, first person, three short paragraphs:
  why this role and company (use COMPANY DETAILS if given), two or three matching facts from
  RESUME, a closing line about relocation and availability from FACTS.
- No greeting placeholders like [Name], no address block, no subject line. Start with
  "Dear Hiring Team," and end with "Kind regards," and the candidate's name from RESUME.
- No em dashes or en dashes.
- Sound like a person, not a template: short sentences, plain words. The first two lines
  tell one concrete thing from RESUME (a migration, a pipeline, a platform you ran) and what
  it changed. Never write "express my interest", "aligns with", "I am drawn to",
  "Additionally", "proficient in", "enterprise-grade", "leverage", "passionate",
  "dynamic", "thrilled", "I am confident that", "valuable asset".
""" + facts_mod.RULES + """
Answer with JSON only: {"letter": "<the letter>"}"""


@dataclass(frozen=True)
class Letter:
    text: str | None
    note: str | None = None  # why there is no letter


def pdf_text(pdf: bytes | None) -> str:
    """The text of a PDF ("" when it cannot be read)."""
    if not pdf:
        return ""
    import pdfplumber

    try:
        with pdfplumber.open(io.BytesIO(pdf)) as doc:
            return "\n".join(page.extract_text() or "" for page in doc.pages)
    except Exception as exc:  # a PDF that cannot be read only loses the extras
        log.info("resume PDF text not read: %s", exc)
        return ""


def _spaced(term: str) -> list[str]:
    """The words of a tool name however the job writes it: "ArgoCD", "Argo CD" and "Argo-CD"
    -> ["argo", "cd"]."""
    from jobengine.reference import TOOL_NAMES, canon_term
    from jobengine.sweep.normalize import canon

    name = TOOL_NAMES.get(canon_term(term), term)
    if canon(name).replace(" ", "") != canon(term).replace(" ", ""):
        name = term  # another name of the tool (Golang: Go), not another spelling
    return canon(name).split()


def _named(term: str, text: str) -> bool:
    if re.search(rf"(?<![\w]){re.escape(term)}(?![\w])", text, re.I):
        return True
    from jobengine.reference import canon_term
    from jobengine.sweep.normalize import canon

    wanted = canon(term)
    if bool(wanted) and f" {wanted} " in f" {canon(text)} ":
        return True
    # RESUME-03 (14 Dec, IMC Trading): "ArgoCD" next to "Argo CD": one tool, two spellings.
    spaced = _spaced(term)
    if len(spaced) > 1 and re.search(
            rf"(?<![\w]){r'[ -]?'.join(map(re.escape, spaced))}(?![\w])", text, re.I):
        return True
    # ATS-01 (Europe): a British spelling in the job ("containerisation", "optimisation")
    # and the American one in the resume are the same keyword.
    spelled = canon_term(term)
    return bool(spelled) and f" {spelled} " in f" {canon_term(text)} "


def main_words(term: str) -> list[str]:
    """P7 / F25-20 (4 Dec, ABN AMRO): "Azure (VNet, Azure Monitor)", "Kubernetes (AKS)" and
    "CI/CD pipelines" stayed "not on it" while the bullets said Azure, AKS and CI/CD. The
    words a term is known by: the name before the brackets, each name in them, and the name
    without its trailing general words ("CI/CD pipelines" -> "CI/CD")."""
    from jobengine.reference import GENERAL_WORDS

    head, _, inner = term.partition("(")
    head = head.strip()
    parts = [p.strip(" )") for p in inner.split(",")]
    out = [w for w in [head, *parts] if w]
    words = head.split()
    while len(words) > 1 and words[-1].casefold() in GENERAL_WORDS:
        words.pop()
    short = " ".join(words)
    # Only a short form that is still a tool name ("CI/CD", "SRE"); "Azure DevOps" never
    # becomes "Azure".
    if words and short != head and ("/" in short or short.isupper()):
        out.append(short)
    return list(dict.fromkeys(out))


def _names(term: str, text: str) -> bool:
    """The resume names the term, as words: "ci cd pipelines" is shown by "CI/CD pipelines"
    (Phase 23 4-03, 8 Nov: it stayed in "not on it" after it was added), or by one of its
    main words (P7)."""
    return _named(term, text) or any(_named(w, text) for w in main_words(term))


PROVIDER = re.compile(r"^(aws|amazon|azure|microsoft|gcp|google cloud|google)\s+(?=\S)", re.I)


def _by_parts(term: str, text: str) -> bool:
    """RESUME-13 (30 Dec, Kaizo): "AWS ELB / Auto Scaling" and "AWS IAM" are on the page when
    ELB, Auto Scaling and IAM are, next to AWS itself: "Add 2 keywords" would have brought the
    doubles back."""
    parts = [p.strip() for p in re.split(r"\s+/\s+", term) if p.strip()]
    for part in parts:
        cloud = PROVIDER.match(part)
        if not (_names(part, text) or cloud and _named(cloud.group(1), text)
                and _names(part[cloud.end():], text)):
            return False
    return bool(parts)


def cover(terms: list[str], resume_text: str) -> tuple[list[str], list[str]]:
    """(shown, left out): the job's terms you have, split by whether the resume shows them."""
    shown = [t for t in terms if _names(t, resume_text) or _by_parts(t, resume_text)]
    return shown, [t for t in terms if t not in shown]


def cover_line(terms: list[str], resume_text: str, limit: int = 6,
               button: bool = True) -> str | None:
    """`button`: an Add keywords button is under the message (the resume preview); /spotcheck
    has none (F27-05, Full test 2 D-09: "tap Add keywords" with no button there)."""
    from jobengine.reference import tool_names

    if not terms or not resume_text:
        return None
    shown, left = cover(terms, resume_text)
    line = f"Resume match: shows {len(shown)} of {len(terms)} job keywords you have"
    if left:
        more = f" and {len(left) - limit} more" if len(left) > limit else ""
        how = "tap Add keywords" if button else "Rebuild the resume to add them"
        names = ", ".join(dict.fromkeys(tool_names(left[:limit])))  # F27-05: "go, golang"
        line += f" (not on it: {names}{more}; {how})"
    return line + "."


# S8 (23 Nov): below this share of the job's key skills, a warning. ATS-01 (9 Dec, your
# target): 80%.
ATS_MIN = 80


def named_terms(terms: list[str], resume_text: str) -> list[str]:
    """The job's tools the resume names, each once, as every line of the card counts them."""
    return cover(list(dict.fromkeys(t for t in terms if t)), resume_text)[0]


def ats_line(job_terms: list[str], resume_text: str, minimum: int = ATS_MIN,
             yours: list[str] | None = None,
             unticked: list[str] | None = None) -> str | None:
    """S8 (23 Nov): how many of the job's key skills (the tools it names, yours or not) the
    resume names, as screening software counts them; a warning below `minimum` percent.
    LOG-06 (24 Nov: the card said "Skill match 83% (15 of 18)", the preview "ATS 8 of 18,
    44%"): it says what it counts, and how many more of them are skills you have (`yours`),
    which Add keywords puts in. `unticked` (ATS-06): the job's words for your own work that
    wait for your tick in the Term Map; they are named apart, never as tools you lack."""
    terms = list(dict.fromkeys(t for t in job_terms if t))
    if not terms or not resume_text:
        return None
    named = named_terms(terms, resume_text)
    share = round(100 * len(named) / len(terms))
    line = (f"ATS check: the resume names {len(named)} of the {len(terms)} tools the job names "
            f"({share}%)")
    more = cover([t for t in dict.fromkeys(yours or []) if t], resume_text)[1]
    if share < minimum:
        line = f"⚠️ {line}, below {minimum}%: screening software may filter it out"
        owned = {_key(t) for t in yours or []}
        lacking = [t for t in terms if t not in named and _key(t) not in owned]
        waiting = {_key(t) for t in unticked or []}
        own = [t for t in lacking if _key(t) in waiting]
        lacking = [t for t in lacking if t not in own]
        if lacking and not more:  # ATS-01: why the target cannot be reached honestly
            from jobengine.reference import tool_names

            shown = ", ".join(dict.fromkeys(tool_names(lacking[:5])))
            line += (f"; the rest are tools you do not have ({shown}"
                     f"{' and more' if len(lacking) > 5 else ''}), never added")
        if own:
            from jobengine.reference import tool_names

            words = list(dict.fromkeys(tool_names(own)))
            line += (f"; {len(words)} {'is a word' if len(words) == 1 else 'are words'} for work "
                     f"you do ({', '.join(words[:5])}{' and more' if len(words) > 5 else ''}): "
                     'if true, tick "Use the job\'s word" in the Term Map, then Rebuild')
    if more:
        line += (f"; {len(more)} more are skills you have (the card's Skill match): Add "
                 "keywords puts them in")
    return line + "."


def _key(term: str) -> str:
    from jobengine.reference import canon_term

    return canon_term(term)


# P10 / F25-22 (4 Dec, EY): the letter read as AI-written ("I am writing to express my
# interest in", "aligns with my professional focus", "I am drawn to", "Additionally").
# What still slips past the prompt is said plainly.
STOCK_PHRASES = (
    (r"\bI am writing to express my (?:strong )?interest in\b", "I am applying for"),
    (r"\bI would like to express my (?:strong )?interest in\b", "I am applying for"),
    (r"\b(?:aligns|align) (?:closely |well )?with\b", "fits"),
    (r"\bI am (?:particularly )?drawn to\b", "I want"),
    (r"(?m)(?:^|(?<=[.!?] ))Additionally,\s*", ""),
    (r"\bproficient in\b", "experienced with"),
    (r"\benterprise-grade\b", "large"),
    (r"\bleverag(?:e|ing)\b", "use"),
    (r"\bI am confident that\b", "I think"),
)


def plain_words(text: str) -> str:
    for pattern, plain in STOCK_PHRASES:
        text = re.sub(pattern, plain, text, flags=re.I)
    # A sentence that now starts in lowercase (after "Additionally, " went) gets its capital.
    return re.sub(r"(^|[.!?]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), text)


def _clean(text: str) -> str:
    text = text.replace(chr(0x2014), ", ").replace(chr(0x2013), "-")  # em, en dash
    text = plain_words(text)
    return "\n\n".join(" ".join(p.split()) for p in text.split("\n\n") if p.strip())


def check(text: str, gaps: list[str], resume_text: str = "") -> str | None:
    """Why the letter cannot be used, or None. A gap counts by its short terms ("Lambda" in
    "Dynamo, Lambda, Bedrock"), not only as the whole phrase; terms the resume shows do not."""
    terms = facts_mod.gap_terms(gaps, resume_text)
    named = [g for g in gaps if g and _names(g, text)]
    named += [t for t in terms if facts_mod.names(t, text) and t not in named]
    if named:
        return f"it named skills you do not have ({', '.join(named[:3])})"
    words = len(text.split())
    if words < MIN_WORDS:
        return f"it was too short ({words} words)"
    return None


SIGN_OFF = re.compile(r"\b(?:kind regards|best regards|warm regards|regards|sincerely|"
                      r"yours sincerely)\s*,", re.I)


def sign(text: str, name: str = "") -> str:
    """The letter ends with your name as Config profile.name spells it (9 Nov: the AI copied
    the resume header, "MADESHWARAN M" on one letter and "Madeshwaran M" on another). With
    no profile name, a signature in capitals becomes "Madeshwaran M". The sign-off and the
    name are kept on their own lines."""
    ends = list(SIGN_OFF.finditer(text))
    if not ends or len(text) - ends[-1].end() > 80:  # no sign-off near the end: leave it
        return text
    head = text[:ends[-1].start()].rstrip()
    off = ends[-1].group(0)
    said = " ".join(text[ends[-1].end():].split())
    name = " ".join(str(name or "").split())
    if not name:
        name = said.title() if said.isupper() else said
    sep = "\n\n" if head else ""
    return f"{head}{sep}{off}\n{name}".rstrip()


def _cut(text: str) -> str:
    words = text.split(" ")
    if len(text.split()) <= MAX_WORDS:
        return text
    cut = " ".join(words[:MAX_WORDS])
    end = max(cut.rfind(". "), cut.rfind(".\n"))
    return cut[:end + 1] if end > 0 else cut


def write(llm: Any, *, company: str, role: str, country: str, jd: str, resume_text: str,
          details: list[str], gaps: list[str], key: str,
          facts: dict[str, str] | None = None, name: str = "") -> Letter:
    """One AI call, checked. Never raises: a failure is a Letter with a note."""
    if not resume_text.strip():
        return Letter(None, "the approved resume could not be read")  # caller drops it
    if not jd.strip():
        return Letter(None, "the job has no description")
    user = (f"COMPANY: {company}\nROLE: {role}\nCOUNTRY: {country}\n"
            f"COMPANY DETAILS: {'; '.join(details) or 'none'}\n\nJOB DESCRIPTION:\n"
            f"{jd[:6000]}\n\nRESUME:\n{resume_text[:6000]}\n\n{facts_mod.block(facts or {})}")
    try:
        answer = llm.complete_json(STAGE, SYSTEM_PROMPT, user, max_tokens=MAX_TOKENS,
                                   key=f"cover-{key}")
    except Exception as exc:
        log.info("cover letter not written: %s", exc)
        return Letter(None, f"the AI call failed ({type(exc).__name__})")
    text, problem = facts_mod.fix(sign(_cut(_clean(str(answer.get("letter") or ""))), name),
                                  facts or {})
    problem = problem or check(text, gaps, resume_text)
    if problem:
        log.info("cover letter left out: %s", problem)
        return Letter(None, problem)
    return Letter(text)


def block(letter: Letter) -> str:
    """The cover letter part of the Apply pack."""
    if letter.text:
        return ("Cover letter (paste it if the form asks for one; only facts from your "
                f"approved resume):\n{letter.text}")
    return f"Cover letter: not written ({letter.note})."
