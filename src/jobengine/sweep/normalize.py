"""Normalising and scoping postings (spec section 4). Pure functions, no I/O."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from jobengine.sweep.models import Job, RawPosting, Skipped

# Legal suffixes removed from the end of company names, in canonical form.
COMPANY_SUFFIXES = (
    "sp z o o",
    "s a",
    "b v",
    "n v",
    "ltd",
    "limited",
    "inc",
    "gmbh",
    "plc",
    "llc",
    "group",
)

# Canonical city aliases used in dedupe keys.
CITY_ALIASES = {
    "warsaw": "warszawa",
    "the hague": "den haag",
    "s gravenhage": "den haag",
    "cracow": "krakow",
}

# Gender markers and bracketed extras removed from titles before building keys.
_MARKER = r"(?:[mfwdkx]\s*/\s*[mfwdkx](?:\s*/\s*[mfwdkx])?|remote|hybrid|on-?site)"
_BRACKETED_MARKER = re.compile(rf"[\(\[]\s*{_MARKER}\s*[\)\]]", re.IGNORECASE)
_BARE_GENDER = re.compile(r"\b[mfwdkx]/[mfwdkx](?:/[mfwdkx])?\b", re.IGNORECASE)

_SENIORITY = (
    ("Junior", re.compile(r"\b(junior|jr)\b")),
    ("Mid", re.compile(r"\b(mid|regular|medior)\b")),
    ("Senior", re.compile(r"\b(senior|sr)\b")),
)

_DASH = r"[-\u2013\u2014]"


def canon(text: str | None) -> str:
    """Lowercase ASCII with accents stripped, only a-z 0-9 + # and single spaces."""
    if not text:
        return ""
    text = text.replace("ł", "l").replace("Ł", "L")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    text = re.sub(r"[^a-z0-9+# ]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def canon_company(name: str | None) -> str:
    value = canon(name)
    changed = True
    while changed:
        changed = False
        for suffix in COMPANY_SUFFIXES:
            if value.endswith(" " + suffix):
                value = value[: -len(suffix) - 1].strip()
                changed = True
    return value


# FETCH-47 A (31 Dec, SLTN): "DevOpsEngineer" was "title not in scope". A role word that is
# written together with the word before it is split off: at its capital letter, or, in small
# letters, only after one of these words.
_ROLE = r"(?:Engineer|Specialist|Consultant|Administrator|Developer|Architect|Manager)s?"
_ONE_WORD = re.compile(rf"(?<=[a-z]{{2}})(?={_ROLE}\b)|(?<=\b(?:SRE|AWS|GCP))(?={_ROLE}\b)"
                       r"|(?<=\bSite)(?=Reliability)")
_ONE_SMALL_WORD = re.compile(
    rf"\b(devops|devsecops|sre|mlops|cloud|platform|infrastructure|infra|kubernetes|reliability|"
    rf"systems|azure|aws|gcp|linux|openshift|terraform|observability)({_ROLE})\b", re.I)


def open_words(title: str) -> str:
    """"DevOpsEngineer" as "DevOps Engineer", "SiteReliabilityEngineer" as three words."""
    return _ONE_SMALL_WORD.sub(r"\1 \2", _ONE_WORD.sub(" ", title))


def clean_title(title: str) -> str:
    """Title without gender markers and bracketed extras, original casing kept."""
    title = open_words(title)
    title = _BRACKETED_MARKER.sub(" ", title)
    title = _BARE_GENDER.sub(" ", title)
    return re.sub(r"\s+", " ", title).strip(" -|,")


def canon_title(title: str | None) -> str:
    return canon(clean_title(title or ""))


def canon_city(city: str | None) -> str:
    value = canon(city)
    return CITY_ALIASES.get(value, value)


# Target Companies lists one company per country: "Citi" and "Citi (IE)". The tag is not part
# of the company, so the same job found through both is one job.
_REGION_TAG = re.compile(r"\s*\((?:ie|nl|pl|ireland|netherlands|poland)\)\s*$", re.IGNORECASE)


def without_region(company: str | None) -> str:
    return _REGION_TAG.sub("", company or "")


# Phase 23 2-05 (8 Nov): one job came twice under two names of the same employer ("Motorola
# Solutions" and "Motorola Solutions Systems Polska", "Akamai" and "Akamai Technologies, Inc.",
# "BNP Paribas" and "BNP Paribas Bank Polska"). These words at the end of a name are left out
# of the Dedupe key only (Target Companies keeps its one row per country, canon_company).
DEDUPE_TAIL_WORDS = frozenset({
    "technologies", "technology", "solutions", "systems", "services", "holdings",
    "corporation", "corp", "company", "co", "bank", "international", "europe", "emea",
    "polska", "poland", "ireland", "nederland", "netherlands", "the netherlands",
})
DEDUPE_ALIASES = {"p g": "procter gamble", "pg": "procter gamble"}


# FETCH-34 (28 Dec): "Energie Data Services Nederland (EDSN) B.V." was another company than
# "Energie Data Services Nederland". Words a short name may leave out of its letters.
_SHORT_NAME = re.compile(r"\(\s*([^()]{2,12}?)\s*\)")
_SMALL_WORDS = frozenset({"and", "of", "the", "for", "en", "van", "de", "het", "voor", "i", "z",
                          "w", "dla", "do"})


def _stands_for(short: str, words: list[str]) -> bool:
    """`short` ("mivd") is made of the first letters of `words`, all of them and in order,
    small words aside. A long word may give more of its letters after the first one
    ("Veiligheidsdienst": v and d)."""
    def fits(rest: str, i: int) -> bool:
        if i == len(words):
            return not rest
        word = words[i]
        if word in _SMALL_WORDS and fits(rest, i + 1):
            return True
        if not rest or rest[0] != word[0]:
            return False
        used, at = 1, 0  # the word's first letter, then more of its letters in order
        while True:
            if fits(rest[used:], i + 1):
                return True
            at = word.find(rest[used], at + 1) if used < len(rest) and used < 2 else -1
            if at < 0:
                return False
            used += 1

    return len(short) >= 2 and fits(short, 0)


def bracket_short_name(company: str | None) -> str:
    """The company's own short name in brackets ("EDSN"), or ""."""
    return _split_short_name(company)[1]


def without_short_name(company: str | None) -> str:
    """The name without its own short name in brackets ("(EDSN)"), before or after the legal
    form. Other text in brackets stays."""
    return _split_short_name(company)[0]


def _split_short_name(company: str | None) -> tuple[str, str]:
    name = company or ""
    for match in _SHORT_NAME.finditer(name):
        short = match.group(1)
        rest = f"{name[:match.start()]} {name[match.end():]}"
        words = canon_company(rest).split()
        if short.isalpha() and len(words) > 1 and _stands_for(canon(short), words):
            return " ".join(rest.split()), short
    return name, ""


def dedupe_company(company: str | None) -> str:
    """The company part of the Dedupe key: canonical, without a region tag, its own short name
    in brackets, a legal suffix or a trailing country or generic word; never empty while the
    name has a first word."""
    value = canon_company(without_short_name(without_region(company)))
    words = value.split()
    while len(words) > 1 and (words[-1] in DEDUPE_TAIL_WORDS
                              or " ".join(words[-2:]) in DEDUPE_TAIL_WORDS):
        words = words[:-2] if " ".join(words[-2:]) in DEDUPE_TAIL_WORDS else words[:-1]
        words = canon_company(" ".join(words)).split() or words
    value = " ".join(words)
    return DEDUPE_ALIASES.get(value, value)


# 20 Nov audit: Adzuna ends a title with "@ Company" ("DevOps Engineer (GitLab CI/CD) @
# Sopra Steria Poland"), so the same job from LinkedIn ("Sopra Steria", "DevOps Engineer
# (GitLab CI/CD)") had another key and was saved twice (Netflix's Data Platform job too).
_AT_COMPANY = re.compile(r"\s+@\s+.*$")


def _without_company(title: str, company: str | None) -> str:
    """A canonical title without the company's name at its end ("... sopra steria poland"),
    as an "@ Company" ending leaves it; the title alone stays when nothing else is left."""
    words = title.split()
    for name in dict.fromkeys(filter(None, (canon_company(without_region(company)),
                                             canon(company), dedupe_company(company)))):
        tail = name.split()
        if len(words) > len(tail) and words[-len(tail):] == tail:
            return " ".join(words[:-len(tail)])
    return title


# FETCH-06 (14 and 15 Dec): Adzuna Netherlands puts the pay at the end of the title: PGGM
# "Data Platform Engineer - Investment Management It Infrastructure - <amount> A Month",
# RevoData "... <amount> A Year". It went into Role, the Apply pack and the Dedupe key.
_MONEY = r"(?:[€$£]|eur|pln|zł|zl|usd|gbp)"
_AMOUNT = rf"{_MONEY}?\s*\d[\d.,\s]*k?\s*{_MONEY}?"
# FETCH-09 (15 Dec): Dutch and Polish endings too: Capgemini "Devops Engineer - <amount> -
# <amount> Per Maand" (Adzuna NL), "... PLN/mies.", "... miesięcznie". The amount must come
# first, so a title word like "uur" alone never goes.
_PER = (r"(?:(?:a|an|per|/|na|op)\s*"
        r"(?:month|year|annum|hour|day|week|maand|jaar|jaarbasis|uur|dag|mnd|"
        r"miesiąc|mies|rok|godz|h)\b\.?|miesięcznie|rocznie|godzinowo)")
_PAY = re.compile(
    rf"\s*[-|,\u2013]?\s*{_AMOUNT}(?:\s*(?:-|\u2013|to|tot)\s*{_AMOUNT})?"
    rf"\s*(?:brutto|netto|gross)?\s*{_PER}.*$",
    re.IGNORECASE)


def without_pay(title: str) -> str:
    """The title without a pay ending ("- €4,500 A Month"); the title itself when nothing
    else would be left."""
    return _PAY.sub("", title or "").strip(" -|,") or (title or "")


# FETCH-08 (14 Dec): IrishJobs alerts shorten long titles: Reperio's "Cloud DevOps Engineer
# (AWS, EKS, Terr..." was saved so. The cut part goes: an open bracket never closed with all
# after it, else the cut last word ("Senior Site Reliability Engin..." -> "Senior Site
# Reliability"). A title without the ellipsis stays as it is.
_CUT_END = re.compile(r"\s*(?:\.{3}|\u2026)\s*$")
# A last word that is whole: "Cloud Engineer..." keeps Engineer.
_WHOLE_WORDS = frozenset(
    "engineer engineers developer developers architect administrator admin specialist lead "
    "manager consultant analyst devops sre cloud platform infrastructure security operations "
    "ops reliability aws azure gcp kubernetes linux network systems system data backend "
    "senior junior mid medior principal staff head intern trainee".split())


# FETCH-30 C (24 Dec): "Cloudflare Platform Engineer | 1", "Kubernetes Platform Engineer / 1":
# a running number some boards add ("24/7" stays).
_COUNTER_END = re.compile(r"(?<![\d/|])\s*[|/]\s*\d{1,2}\s*$")


def without_counter(title: str) -> str:
    """The title without a "| 1" ending."""
    return _COUNTER_END.sub("", title or "")


def without_cut(title: str) -> str:
    """The title without an alert's cut ending, or the title itself."""
    text = title or ""
    found = _CUT_END.search(text)
    if not found:
        return text
    head = text[:found.start()]
    if head.count("(") > head.count(")"):
        kept = head[:head.rfind("(")]
    elif head.rsplit(" ", 1)[-1].strip(".,").casefold() in _WHOLE_WORDS:
        kept = head
    else:
        kept = head.rsplit(" ", 1)[0] if " " in head.strip() else head
    return kept.strip(" -|,/&") or text


# FETCH-14 (16 Dec, Solas IT Recruitment on LinkedIn): "Azure Platform Engineer / Dev Ops
# Engineer \u2013 Dublin" kept the city in Role, and the Dedupe key had it twice
# ("...dev ops engineer dublin|dublin"): the same job from a source without "\u2013 Dublin" would
# be saved again. A last part that is the job's own city or country goes: after " - ", " | ",
# a comma or in brackets. A dash inside a word ("Dev-Ops") is not a separator.
_PLACE_TAIL = re.compile(
    r"(?:\s+[-\u2013\u2014|]\s+|\s*,\s*|\s*\()\s*([^-\u2013\u2014|,()]+?)\s*\)?\s*$")


def without_place(title: str, city: str | None, country: str | None) -> str:
    """The title without its job's own city or country at the end ("\u2013 Dublin",
    ", Ireland", "(Dublin)"); the title itself when nothing else would be left."""
    text = title or ""
    places = {canon_city(city), canon(city), canon(country)} - {""}
    for _ in range(2):  # "- Dublin, Ireland": the country, then the city
        found = _PLACE_TAIL.search(text)
        if not found or not ({canon_city(found.group(1)), canon(found.group(1))} & places):
            break
        text = text[:found.start()]
    return text.strip(" -|,/") or (title or "")


# FETCH-16 (21 Dec, a LinkedIn alert): Role "De Rijksoverheid zoekt: Privacy Infrastructure
# Engineer" ("the national government is looking for:"): a lead-in before the title, in Dutch
# or English, goes from Role and the Dedupe key. Only before a colon, and only with a word of
# looking or hiring in it; "Engineer: Platform" stays as it is.
_LEAD_IN = re.compile(
    r"^\s*(?:[^:]{0,60}?\b(?:zoekt|zoeken|zoek|gezocht|seeks|seeking|wanted|hiring|"
    r"looking for|is looking|are looking|we want|vacature|vacancy|szuka|szukamy|"
    r"poszukujemy|sucht|suchen)\b[^:]{0,20}?|(?:vacature|vacancy|job|new job|new role))"
    r"\s*:\s*(?=\S)", re.IGNORECASE)


def without_lead_in(title: str) -> str:
    """The title without a lead-in such as "De Rijksoverheid zoekt:" or "We are hiring:";
    the title itself when nothing else would be left."""
    text = title or ""
    return _LEAD_IN.sub("", text, count=1).strip() or text


def saved_role(title: str, company: str | None, city: str | None = None,
               country: str | None = None) -> str:
    """The title as the row's Role: without an "@ Company" ending that names the posting's
    company (FETCH-01, 9 Dec: "GCP Platform Engineer (B2B) @ Reply Polska" was saved whole;
    /jd hid it, the row kept it). Any other "@" stays. A pay ending goes too (FETCH-06), and
    the job's own city or country at the end (FETCH-14), and a lead-in such as "De
    Rijksoverheid zoekt:" (FETCH-16)."""
    title = without_place(without_lead_in(without_cut(without_pay(without_counter(
        " ".join(open_words(title or "").split()))))), city, country)
    found = re.search(r"\s+@\s+(.+)$", title)
    if not found or not company:
        return title
    tail, name = canon_company(found.group(1)), canon_company(company)
    if tail and name and (tail == name or tail in name or name in tail):
        return title[:found.start()].strip() or title
    return title


def dedupe_key(company: str, title: str, city: str | None, country: str) -> str:
    """V16 company-role-city key, all parts canonical (a "(IE)" style tag, a legal suffix
    and a trailing country or generic word of the company are left out, and so is an
    "@ Company" ending of the title)."""
    place = canon_city(city) if city else canon(country)
    role = _without_company(canon_title(without_place(_AT_COMPANY.sub("", without_lead_in(
        without_cut(without_pay(without_counter(title or ""))))), city, country)), company)
    return f"{dedupe_company(company)}|{role}|{place}"


def index_key(dedupe: str, company: str | None) -> str:
    """The key an existing row is found by: its stored Dedupe key, with the company part
    rebuilt from its Company the way dedupe_key builds it now (rows saved before 8 Nov have
    the older company part), and the company's name left out of the end of the title part
    (rows saved before 20 Nov kept an Adzuna "@ Company" ending)."""
    if not company:
        return dedupe
    _, sep, rest = dedupe.partition("|")
    if not sep:
        return dedupe
    role, sep2, place = rest.partition("|")
    if sep2:
        rest = f"{_without_company(role, company)}{sep2}{place}"
    return f"{dedupe_company(company)}{sep}{rest}"


# 13 Nov (fetch idea 6): one job under two titles was two rows (Lepaya "DevSecOps" from
# Adzuna and "DevSecOps Engineer" from LinkedIn). These words are left out of the title part
# when two keys are compared; the Dedupe key itself is not changed.
VARIANT_WORDS = frozenset({"engineer", "inzynier"})


# FETCH-15 (16 Dec, /fetch 15:42): Adzuna gave ITDS's "Mid-Level Kubernetes & Cloud DevOps
# Engineer" as "Mid-Level Kubernetes & Cloud", and Experis's "DevOps Engineer (Python,
# AI/GenAI, Kubernetes)" as "DevOps Engineer Python": other keys, saved twice. At one company
# and place, a title whose words are all in the other's is the same job, unless the longer one
# adds a seniority ("DevOps Engineer" and "Senior DevOps Engineer" stay two) or the shorter is
# too short to tell (fewer than 3 words).
SENIORITY_WORDS = frozenset("senior sr junior jr lead principal staff head intern trainee "
                            "mid medior regular chief expert graduate".split())
MIN_SHORT_WORDS = 3


def same_job_titles(a: str, b: str) -> bool:
    """Two canonical titles (a Dedupe key's title part) of one job: see SENIORITY_WORDS.
    FETCH-15 retest (21 Dec, ITDS Krakow): Adzuna cut "Engineer" to "Eng": the shorter
    title's last word may be the start of a word of the other ("eng" for "engineer")."""
    la, lb = a.split(), b.split()
    short_list, long_list = (la, lb) if len(set(la)) <= len(set(lb)) else (lb, la)
    short, long_ = set(short_list), set(long_list)
    last = short_list[-1] if short_list else ""
    if last not in long_ and len(last) >= 3:
        whole = [w for w in long_list if w.startswith(last)]
        if len(whole) == 1:
            short = (short - {last}) | {whole[0]}
    if len(short) < MIN_SHORT_WORDS or short == long_ or not short <= long_:
        return False
    return not (long_ - short) & SENIORITY_WORDS


# FETCH-20 (23 Dec, DEV): 'JPMorgan Chase' (its own site) and 'JPMorganChase' (a LinkedIn
# alert) saved the same Dublin job twice: the keys differed only by a space. When two keys
# are compared, the company part is read without spaces; the Dedupe key itself is not changed.
def _firm(company: str) -> str:
    return company.replace(" ", "")


_GROUP_LEAD = re.compile(r"^(?:groupe|group|grupa)\s+", re.I)


def near_company(a: str | None, b: str | None) -> bool:
    """FETCH-23 C (24 Dec): two spellings of one company: "Groupe SII" and "Sii", or one
    typing mistake in a long name ("Rado Bank" for "Rabobank"). Never a short name."""
    def forms(name: str | None) -> set[str]:
        return {f for f in (_firm(_GROUP_LEAD.sub("", dedupe_company(name))),
                            _firm(_GROUP_LEAD.sub("", canon_company(without_region(name)))))
                if f}

    lefts, rights = forms(a), forms(b)
    if lefts & rights:
        return True
    return any(min(len(x), len(y)) >= 6 and abs(len(x) - len(y)) <= 1 and _one_edit(x, y)
               for x in lefts for y in rights)


def _one_edit(a: str, b: str) -> bool:
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b, strict=True)) == 1
    short, long = (a, b) if len(a) < len(b) else (b, a)
    return any(long[:i] + long[i + 1:] == short for i in range(len(long)))


def key_parts(key: str) -> tuple[str, str, str]:
    """(company without spaces, title, place) of a Dedupe key, for comparing two keys."""
    company, _, rest = key.partition("|")
    title, _, place = rest.partition("|")
    return _firm(company), title, place


def variant_key(key: str) -> str:
    """A Dedupe key with "engineer" left out of its title part: "lepaya|devsecops|amsterdam"
    for both "DevSecOps" and "DevSecOps Engineer". A title of only such words is kept. The
    company part is without spaces (FETCH-20: "jpmorganchase" for "JPMorgan Chase")."""
    company, sep, rest = key.partition("|")
    title, sep2, place = rest.partition("|")
    if not sep or not sep2:
        return key
    words = [w for w in title.split() if w not in VARIANT_WORDS]
    return f"{_firm(company)}|{' '.join(words) or title}|{place}"


def _has_term(text: str, terms: Iterable[str]) -> str | None:
    for term in terms:
        if re.search(rf"(?:^| ){re.escape(canon(term))}(?: |$)", text):
            return term
    return None


def seniority(title: str) -> str:
    value = canon(title)
    for label, pattern in _SENIORITY:
        if pattern.search(value):
            return label
    return "Unknown"


# 23 Oct: "3 to 5 years" (and Polish "od 3 do 5 lat") read as no years at all; only a dash
# joined a range.
# P14 / F25-31 (4 Dec, Lufthansa): "2-4+ years" was read as "4+ years": the "+" after a
# range's second number is allowed, so the range (and its low 2) counts.
_RANGE = re.compile(rf"(\d{{1,2}})\s*(?:{_DASH}|\s(?:to|do)\s)\s*(\d{{1,2}})\s*\+?\s*"
                    r"(?:years?|yrs?|lat[a]?)\b")
_PLUS = (
    re.compile(r"(\d{1,2})\s*\+\s*(?:years?|yrs?|lat[a]?)\b"),
    re.compile(r"at\s+least\s+(\d{1,2})\s*(?:years?|yrs?)\b"),
    re.compile(r"minimum(?:\s+of)?\s+(\d{1,2})\s*(?:years?|yrs?)\b"),
    re.compile(r"min\.?\s*(\d{1,2})\s*(?:lat[a]?|years?|yrs?)\b"),
)
MAX_STATED_YEARS = 15  # "since 18 years", "25+ years of history" are about the company
# A requirement is one line or sentence of the description ("min. 4 lat" is not a sentence).
_SEGMENT = re.compile(
    r"\n|<br\s*/?>|;|\u2022|(?<=[a-z0-9)])(?<!\bmin)(?<!\bnp)(?<!\bca)(?<!\bapprox)\.\s"
)


def segments(text: str) -> list[str]:
    """The lines and sentences of a description, lowercase."""
    return _SEGMENT.split(text.lower())
_OPTIONAL = re.compile(
    r"nice[\s-]to[\s-]have|\ba plus\b|\bpreferred\b|\bpreferabl|\bideally\b|\badvantage"
    r"|\bbonus\b|\bdesirable\b|mile widziane|\batut|pluspunt|\been pr[eé]\b"
)
_EXPERIENCE_WORD = re.compile(r"experience|\bexp\b|do[sś]wiadcz|ervaring")
_YEARS_OF = re.compile(r"\b(\d{1,2})\s+years?\s+(?:of\s+)?(?:experience|exp)\b")
_BARE_LAT = re.compile(r"\b(\d{1,2})\s+lat[a]?\b")  # "5 lat" alone is often "for 5 years"


_NUMBER_WORDS = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen".split())}
# "five (5) years", "five+ years", "five years": the word counts like the digit.
_WORD_YEARS = re.compile(
    rf"\b({'|'.join(_NUMBER_WORDS)})\b(\s*\(\d{{1,2}}\))?(?=\s*\+?\s*(?:years?|yrs?)\b)",
    re.IGNORECASE)


def _digits(text: str) -> str:
    return _WORD_YEARS.sub(lambda m: _NUMBER_WORDS[m.group(1).lower()], text)


def _year_options(description: str | None) -> list[tuple[int, str]]:
    """(lowest years, as posted) for each experience requirement in the description.

    Requirements in "nice to have" or "preferred" lines only count when nothing else is
    stated. A bare "5 lat" only counts on a line about experience (doswiadczenie)."""
    if not description:
        return []
    required: list[tuple[int, str]] = []
    optional: list[tuple[int, str]] = []
    for segment in segments(_digits(description)):
        found: list[tuple[int, str]] = []
        spans: list[tuple[int, int]] = []
        for m in _RANGE.finditer(segment):
            low, high = int(m.group(1)), int(m.group(2))
            if 0 < low < high <= 20:
                found.append((low, f"{low}-{high} years"))
                spans.append(m.span())
        for pattern in _PLUS:  # not the "4+" of a range "2-4+ years" (P14)
            found.extend((int(m.group(1)), f"{int(m.group(1))}+ years")
                         for m in pattern.finditer(segment)
                         if not any(a <= m.start() < b for a, b in spans))
        if not found:
            patterns = [_YEARS_OF]
            if _EXPERIENCE_WORD.search(segment):
                patterns.append(_BARE_LAT)
            found.extend((int(m.group(1)), f"{int(m.group(1))} years")
                         for pattern in patterns for m in pattern.finditer(segment))
        found = [(low, label) for low, label in found if 0 < low <= MAX_STATED_YEARS]
        (optional if _OPTIONAL.search(segment) else required).extend(found)
    return required or optional


def experience(description: str | None) -> str | None:
    """The experience asked for, as the posting says it: "2-3 years", "5+ years" or
    "3 years". When several requirements are stated, the one asking for the most years
    ("5 years in IT, 2 years in a similar role" is 5 years), so the cell shows the real bar.
    """
    options = _year_options(description)
    if not options:
        return None
    top = max(low for low, _ in options)
    labels = [label for low, label in options if low == top]
    # "3-5 years" says more than "3+ years" for the same lowest number.
    return next((label for label in labels if "-" in label), labels[0])


NOT_STATED = "Not stated"

# The posting itself calls the role senior ("a hands-on senior engineering role"), as opposed
# to mentioning senior colleagues ("you will work with senior engineers").
_SENIOR_ROLE = re.compile(
    r"\bsenior[\s-]+level\b"
    r"|\bsenior (?:engineering |technical )?(?:role|position)\b"
    r"|\b(?:as|for|hiring|seeking|looking for|join us as) an? (?:\w+ ){0,2}senior\b"
    r"|\bthis (?:is an? )?(?:\w+ ){0,2}senior\b"
)


def senior_in_text(description: str | None) -> bool:
    """True when the description says the role itself is senior."""
    return bool(description and _SENIOR_ROLE.search(description.lower()))


def years_text(years: int | None, posted: str | None, full: bool = False) -> str | None:
    """The Years required cell: as posted ("2-3 years"), else the number, else "Not
    stated" when the full description was read and names no years, else empty."""
    if posted:
        return posted
    if years is not None:
        return f"{years} years"
    return NOT_STATED if full else None


def years_low(value: Any) -> int | None:
    """The lowest years in a Years required cell: 3 for "3-5 years" or for the number 3."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return int(value)
    match = re.search(r"\d{1,2}", str(value))
    return int(match.group(0)) if match else None


def years_required(description: str | None) -> int | None:
    """The years of experience the description requires: the highest of its requirements
    (each counted by its lowest number, "3-5 years" is 3), or None."""
    options = _year_options(description)
    return max(low for low, _ in options) if options else None


@dataclass(frozen=True)
class Rules:
    title_include: tuple[str, ...]
    title_exclude: tuple[str, ...]
    # country -> (canonical country names, {display city: canonical aliases})
    locations: Mapping[str, tuple[tuple[str, ...], Mapping[str, tuple[str, ...]]]]
    # A remote job open in one of these regions ("Remote, EU") is kept as Country Other,
    # City Remote (your decision of 30 Sep). Empty: remote jobs need one of the countries.
    remote_regions: tuple[str, ...] = ()
    # False (your decision of 23 Oct: office or hybrid only): a job whose place or title is
    # remote, with no hybrid or office word, is left out, even in one of your countries.
    remote_jobs: bool = True
    # Sites that copy other companies' jobs (4 Nov, your decision: Jobgether): never saved.
    reposters: tuple[str, ...] = ()
    # Job boards named as the company (FETCH-26 C): new ones are not saved. Unlike the
    # reposters, rows already in the table are left alone.
    job_sites: tuple[str, ...] = ()
    # company -> title words that are another trade there (Arup: "site infrastructure")
    exclude_at: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    @classmethod
    def from_config(cls, sweep: Mapping[str, Any]) -> Rules:
        locations = {}
        for country, spec in (sweep.get("locations") or {}).items():
            names = tuple(canon(n) for n in spec.get("names") or [])
            cities = {
                city: tuple(canon(a) for a in aliases)
                for city, aliases in (spec.get("cities") or {}).items()
            }
            locations[country] = (names, cities)
        return cls(
            title_include=tuple(sweep.get("title_include") or ()),
            title_exclude=tuple(sweep.get("title_exclude") or ()),
            locations=locations,
            remote_regions=tuple(canon(r) for r in sweep.get("remote_regions") or ()),
            remote_jobs=bool(sweep.get("remote_jobs", True)),
            reposters=tuple(canon_company(r) for r in sweep.get("reposters", REPOSTERS) or ()),
            job_sites=tuple(canon_company(r) for r in sweep.get("job_sites") or ()),
            exclude_at={canon_company(c): tuple(words or ()) for c, words in
                        (sweep.get("title_exclude_at") or {}).items()},
        )


# Sites that post other companies' jobs as their own (4 Nov, your decision: "a fake or
# reposted job: just delete it"). sweep.reposters in the config replaces this list.
REPOSTERS = ("Jobgether", "JobLeads", "Lensa", "Talent.com", "Jobted", "Jobrapido",
             "Careerjet", "WhatJobs", "Jobsora", "Jooble", "Remote Rocketship", "Hirify",
             "Jobs via Dice", "Jobright.ai", "Jobster", "Jobbird",
             # FETCH-33 D (28 Dec): its texts name other employers (Cyclad, Scalo, Andersen).
             "Txo PL")
REPOSTER = "reposting site, not the employer"


def reposter(company: str | None, rules: Rules) -> bool:
    """The company is a site that reposts other companies' jobs."""
    key = canon_company(company or "")
    return bool(key) and key in rules.reposters


JOB_SITE = "a job board, not the employer"
# FETCH-26 D (24 Dec): "Azure Cloud / AKS Engineers" was out of scope because of the plural.
_PLURAL = re.compile(r"\b(engineer|developer|administrator|specialist|consultant|manager|lead|"
                     r"architect|director|intern|student)s\b")


def title_scope(title: str, rules: Rules) -> str | None:
    """None when the title is in scope, otherwise the reason it is not."""
    value = _PLURAL.sub(r"\1", canon_title(title))
    excluded = _has_term(value, rules.title_exclude)
    if excluded:
        return f"title excluded ({excluded})"
    if not _has_term(value, rules.title_include):
        return "title not in scope"
    return None


def _detect(text: str, rules: Rules) -> tuple[str | None, str | None]:
    value = canon(text)
    if not value:
        return None, None
    for country, (_, cities) in rules.locations.items():
        for city, aliases in cities.items():
            if _has_term(value, aliases):
                return country, city
    for country, (names, _) in rules.locations.items():
        if _has_term(value, names):
            return country, ("Remote" if _has_term(value, ("remote",)) else None)
    return None, None


def detect_location(
    location_text: str, rules: Rules, area: Iterable[str] = ()
) -> tuple[str | None, str | None]:
    """(country, city) from structured area parts first, then the free text."""
    found = [_detect(text, rules) for text in (" , ".join(area), location_text)]
    with_city = [(country, city) for country, city in found if country and city]
    if with_city:
        return with_city[0]
    for country, _ in found:
        if country:
            remote = _has_term(canon(location_text), ("remote",))
            return country, ("Remote" if remote else None)
    return None, None


REMOTE_COUNTRY = "Other"  # Country option for remote jobs open across the EU or Europe
REMOTE_CITY = "Remote"


def remote_region(text: str, rules: Rules) -> bool:
    """True for "Remote, EU" style places: remote and one of rules.remote_regions."""
    value = canon(text)
    return bool(rules.remote_regions) and _has_term(value, ("remote",)) is not None and \
        _has_term(value, rules.remote_regions) is not None


REMOTE_WORDS = ("remote", "zdalnie", "zdalna", "praca zdalna", "thuiswerken")
# Any of these keeps the job: "Warsaw (Hybrid)", "Remote or office", "praca hybrydowa".
OFFICE_WORDS = ("hybrid", "hybrydowa", "hybrydowo", "hybrydowy", "hybride", "office",
                "on site", "onsite", "biuro", "stacjonarnie", "stacjonarna", "kantoor")
REMOTE_ONLY = "remote job (you want office or hybrid)"


def remote_only(location_text: str, title: str = "", city: str | None = None) -> bool:
    """True for a remote job: City Remote, or "remote" in the place or title, with no hybrid
    or office word ("Warsaw (Remote)" yes; "Warsaw (Hybrid)", "Remote or hybrid" no)."""
    text = canon(f"{location_text} {title}")
    if _has_term(text, OFFICE_WORDS):
        return False
    return city == REMOTE_CITY or _has_term(text, REMOTE_WORDS) is not None


def place(location_text: str, rules: Rules, area: Iterable[str] = ()
          ) -> tuple[str | None, str | None]:
    """detect_location, and a remote EU or Europe job as (Other, Remote)."""
    country, city = detect_location(location_text, rules, area)
    if country is None and remote_region(" , ".join([location_text, *area]), rules):
        return REMOTE_COUNTRY, REMOTE_CITY
    return country, city


# 20 Nov: a JustJoin IT alert for "Hybrid Role - Platform Engineer Microsoft 365 in Pune, IN"
# was saved as Poland with no city: JustJoin IT lists Polish jobs, so its home country is
# used when the card's place is unknown. A place in the title or on the card that names
# another country is that country. Checked only when no city of yours was found, so
# "London or Dublin" stays a Dublin job.
FOREIGN_PLACES: Mapping[str, tuple[str, ...]] = {
    "India": ("india", "pune", "bangalore", "bengaluru", "hyderabad", "chennai", "mumbai",
              "noida", "gurgaon", "gurugram", "new delhi", "delhi", "kolkata", "ahmedabad"),
    "United States": ("usa", "united states"),
    "United Kingdom": ("united kingdom", "england", "scotland"),
    "Ukraine": ("ukraine", "kyiv", "kiev", "lviv", "kharkiv"),
    "Philippines": ("philippines", "manila"),
    "Mexico": ("mexico",),
    "Brazil": ("brazil", "brasil"),
    "Canada": ("canada",),
}
# A country code after a comma at the end ("in Pune, IN", "Austin, TX, US"): upper case only.
FOREIGN_CODES = {"IN": "India", "US": "United States", "USA": "United States",
                 "UK": "United Kingdom", "GB": "United Kingdom", "UA": "Ukraine",
                 "PH": "Philippines", "MX": "Mexico", "BR": "Brazil"}
_CODE_AT_END = re.compile(r",\s*([A-Z]{2,3})\s*\)?\s*$")


def foreign_place(*texts: str) -> str | None:
    """The other country a title or place names ("in Pune, IN" -> India), or None."""
    for text in texts:
        match = _CODE_AT_END.search(text or "")
        if match and match.group(1) in FOREIGN_CODES:
            return FOREIGN_CODES[match.group(1)]
        value = canon(text or "")
        for country, names in FOREIGN_PLACES.items():
            if value and _has_term(value, names):
                return country
    return None


def place_allowed(country: str | None, city: str | None, active: Iterable[str],
                  rules: Rules) -> bool:
    return country in set(active) or (
        country == REMOTE_COUNTRY and city == REMOTE_CITY and bool(rules.remote_regions))


# FETCH-17 (23 Dec, /fetch on DEV): JustJoin IT alert jobs abroad (JellyLabs in Ad-Dauha,
# emagine in Porto, Stockholm, Bengaluru) were saved as Poland with no city: the board's home
# country is used when the card names no place. Its links end in "-<city>-<category>"
# (".../jellylabs-tech-devops-engineer-sre-ad-dauha-devops"). When the card gives no city,
# the city is read there: a Polish city the rules know keeps the job in Poland (with that
# city); a remote link stays as it was; anything else is not taken as Poland, and the skip
# names the place, so a Polish town the rules do not know is never lost without a note.
JUSTJOIN_LINK = re.compile(r"justjoin\.it/(?:job-offer|offers)/([a-z0-9-]+)", re.I)
JUSTJOIN_REMOTE = frozenset(("remote", "zdalnie", "zdalna", "zdalnie-remote"))


def justjoin_place(url: str | None) -> list[str]:
    """The words before the category at the end of a JustJoin IT link, or [] (another link)."""
    found = JUSTJOIN_LINK.search(url or "")
    if not found:
        return []
    words = [w for w in found.group(1).lower().split("-") if w]
    return words[:-1] if len(words) > 1 else []  # the last word is the category ("devops")


def justjoin_city(url: str | None, rules: Rules) -> tuple[str | None, str | None, str]:
    """(country, city, place words) from a JustJoin IT link: a known Polish city, else
    (None, None, the last place words) to name in the skip; ("", "", "") for no reading."""
    words = justjoin_place(url)
    if not words:
        return "", "", ""
    if words[-1] in JUSTJOIN_REMOTE:
        return "", "", ""
    for size in (3, 2, 1):
        country, city = detect_location(" ".join(words[-size:]), rules)
        if country and city:
            return country, city, " ".join(words[-size:])
    name = words[-2:] if len(words) >= 2 and len(words[-2]) <= 3 else words[-1:]
    return None, None, " ".join(name)


# FETCH-42 A (29 Dec): "Arbeitnow" was on the list and its jobs came as "Arbeitnow NL".
SITE_COUNTRY_WORDS = frozenset({"nl", "pl", "ie", "nederland", "netherlands", "polska",
                                "poland", "ireland"})


def _site_name(company: str) -> str:
    """A canonical name without the country words at its end; never empty."""
    words = company.split()
    while len(words) > 1 and words[-1] in SITE_COUNTRY_WORDS:
        words.pop()
    return " ".join(words)


def is_job_site(company: str, rules: Rules) -> bool:
    """The canonical company name is a job site of `sweep.job_sites`, with or without a country
    at its end. The whole name counts: a company whose name only contains it stays."""
    return _site_name(company) in {_site_name(site) for site in rules.job_sites}


# FETCH-50 (31 Dec, prod): JSON Resume and MexicoDev passed on one advert of LINKIT. Its text says
# whose it is: "LINKIT | Platform Engineer / SRE / DevOps Engineer | Utrecht, Hybrid (NL)".
_BLOCK_TAG = re.compile(r"</?(?:h[1-6]|p|div|br|li|ul)\b[^>]*>|^\s*h[1-6](?=\w)", re.I | re.M)
MAX_EMPLOYER = 60


def employer_in_text(text: str | None, title: str, rules: Rules) -> str:
    """The employer a text names in a line "Employer | the job's own title | place", or "". The
    title must be the posting's own, so a menu or another list with "|" says nothing."""
    want = canon_title(title)
    if not text or not want:
        return ""
    for line in re.split(r"[\n\u201c\u201d]", _BLOCK_TAG.sub("\n", text)):
        parts = [p.strip() for p in line.replace("\\|", "|").split("|")]
        if len(parts) < 3 or canon_title(parts[1]) != want:
            continue
        name = parts[0].strip(" -*#\"'")
        key = canon_company(name)
        if (2 <= len(name) <= MAX_EMPLOYER and name[:1].isalnum() and key != want
                and title_scope(name, rules) is not None  # "DevOps Engineer | ..." is no name
                and not is_job_site(key, rules) and not reposter(name, rules)
                and place(name, rules, ())[0] is None):
            return name
    return ""


def one_of_the_titles(long: str, short: str) -> bool:
    """`short` is one of the titles of "Platform Engineer / SRE / DevOps Engineer" (two words or
    more). Only for one advert that a job site passed on under a longer title."""
    parts = [canon_title(p) for p in re.split(r"\s*[/|]\s*", long or "")]
    want = canon_title(short)
    return len(parts) > 1 and len(want.split()) > 1 and want in parts


def normalize(
    raw: RawPosting, rules: Rules, active_countries: Iterable[str]
) -> Job | Skipped:
    """Turn a raw posting into a Job, or Skipped when it is out of scope."""
    reason = title_scope(raw.title, rules)
    if reason:
        return Skipped(raw, reason)
    if reposter(raw.company, rules):
        return Skipped(raw, REPOSTER)
    company = canon_company(raw.company or "")
    via = ""
    if company and is_job_site(company, rules):
        employer = employer_in_text(raw.description, raw.title, rules)
        if not employer:
            return Skipped(raw, JOB_SITE)
        via, raw = raw.company.strip(), replace(raw, company=employer)
        company = canon_company(employer)
    other_trade = _has_term(canon_title(raw.title), rules.exclude_at.get(company, ()))
    if other_trade:
        return Skipped(raw, f"title excluded ({other_trade}, at {raw.company.strip()})")
    country, city = place(raw.location_text, rules, raw.location_area)
    if city is None and raw.board == "JustJoin IT":  # FETCH-17: the city at the link's end
        linked, linked_city, words = justjoin_city(raw.url, rules)
        if linked:
            country, city = linked, linked_city
        elif linked is None:
            foreign = foreign_place(words, "")
            return Skipped(raw, f"country not active ({foreign})" if foreign else
                           f"location not recognised ({words}, from the JustJoin IT link)")
    if country is None:
        return Skipped(raw, f"location not recognised ({raw.location_text or 'empty'})")
    if not place_allowed(country, city, active_countries, rules):
        return Skipped(raw, f"country not active ({country})")
    if city is None:
        foreign = foreign_place(raw.title, raw.location_text)
        if foreign and foreign not in set(active_countries):
            return Skipped(raw, f"country not active ({foreign})")
    if not rules.remote_jobs and remote_only(raw.location_text, raw.title, city):
        return Skipped(raw, REMOTE_ONLY)
    return Job(
        source=raw.source,
        board=raw.board,
        company=raw.company.strip(),
        role=saved_role(raw.title, raw.company, city, country),
        city=city,
        country=country,
        url=raw.url,
        posted_date=raw.posted_date,
        salary=raw.salary_text or None,
        seniority=seniority(raw.title),
        years_required=years_required(raw.description),
        dedupe_key=dedupe_key(raw.company, raw.title, city, country),
        posting_ref=f"{raw.source}:{raw.posting_id}",
        description=raw.description or None,
        description_is_snippet=raw.description_is_snippet,
        description_origin=raw.description_origin,
        experience=experience(raw.description),
        via=via,
    )


def parse_active_countries(value: str | None) -> list[str]:
    """Config countries.active ("Poland, Netherlands, Ireland") as a list."""
    return [part.strip() for part in (value or "").split(",") if part.strip()]
