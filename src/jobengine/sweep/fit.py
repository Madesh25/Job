"""Free checks for jobs you cannot take, run before the daily 30 are picked and again before
screening spends tokens. Pure functions, no I/O.

- Language: the posting requires a language other than English (Polish, Dutch, German,
  French and so on, in the description or the title: "German-Speaking"), or it is written in
  Polish or Dutch (even when it also asks for English: the team works in that language).
- Contract: a job in Poland that offers only a B2B contract.
- Visa: the posting says there is no visa sponsorship or relocation, or that the right to
  work in the EU (or the country) is required, or that you live in the country now.
- Graduates: the posting is only for people who graduated just now (SCREEN-22).
- Fully remote (23 Oct, you want office or hybrid only): "fully remote", "100% remote",
  "w pelni zdalna" and no hybrid or office wording.

They only fire on clear wording; anything unclear is left for the AI screening.
"""

from __future__ import annotations

import re

from jobengine.sweep.normalize import canon, segments

# A line that only wishes for the language ("Polish is a plus") is not a requirement.
_OPTIONAL = re.compile(
    r"nice[\s-]to[\s-]have|\ba plus\b|\bpreferred\b|\bpreferabl|\bideally\b"
    r"|\badvantage|\bbonus\b|\bdesirable\b|\bwelcome\b|mile widziane|\batut|pluspunt"
    r"|\been pr[eé]\b|\bis a pre\b"
)

_LEVEL = r"(?:fluent|native|excellent|very good|good|strong|business|professional|proficient|" \
         r"advanced|perfect)"
# "Polish clients", "the Dutch market": the country, not the language.
_NOT_LANGUAGE = r"(?!\s+(?:clients?|customers?|market|compan(?:y|ies)|team|office|law|bank|" \
                r"branch|entity|subsidiar(?:y|ies)|business|government|operations|citizens?|" \
                r"residents?|employers?))"
_REQUIRED = r"(?:required|mandatory|a must|must|essential|necessary|needed|obligatory)"
# SCREEN-12 (21 Dec, PSI Polska): "language courses (English and German)" in the perks skipped
# the job as German required. A language offered as courses or a benefit is not a requirement.
_OFFERED = re.compile(
    r"\b(?:courses?|lessons?|classes|tuition|tutoring)\b|\blanguage\s+(?:training|learning)\b"
    r"|\btraining\s+in\s+(?:the\s+)?\w+\s+language\b|\bwe\s+offer\b|\bbenefits?\b|\bperks?\b"
)
# "English and German" counts only next to a word that asks for it ("fluent", "required",
# "C1", "speaking"): "Fluent English and German required" is German.
_ASKS = rf"(?:{_LEVEL}|{_REQUIRED}|fluently|proficien\w*|fluency|skills|spoken|written|" \
        r"speak\w*|writing|communication|b2|c1|c2)"


def _language_patterns(english: str, own: list[str]) -> list[re.Pattern[str]]:
    return [
        re.compile(rf"\b{_LEVEL}\s+(?:\w+\s+){{0,3}}{english}\b{_NOT_LANGUAGE}"),
        re.compile(rf"\b{english}\s+(?:language\s+)?(?:skills\s+)?(?:is\s+|are\s+)?{_REQUIRED}"),
        re.compile(rf"\b{english}\s*(?:language)?\s*[(:\-]?\s*(?:at\s+)?(?:b2|c1|c2)\b"),
        re.compile(rf"\b(?:knowledge|command|fluency|proficiency)\s+(?:of|in)\s+(?:the\s+)?"
                   rf"{english}\b"),
        re.compile(rf"\b{_ASKS}\s+(?:\w+\s+){{0,2}}(?:{english}\s+(?:and|&)\s+english|english\s+"
                   rf"(?:and|&)\s+{english})\b|\b(?:{english}\s+(?:and|&)\s+english|english\s+"
                   rf"(?:and|&)\s+{english})\b\W{{0,3}}(?:\w+\s+){{0,2}}{_ASKS}\b"),
        *(re.compile(p) for p in own),
    ]


# Other languages than Polish and Dutch: the English wording only.
OTHER_LANGUAGES = ("German", "French", "Spanish", "Italian", "Portuguese", "Czech", "Slovak",
                   "Hungarian", "Romanian", "Swedish", "Danish", "Norwegian", "Finnish",
                   "Russian", "Ukrainian", "Turkish", "Greek", "Hebrew", "Arabic", "Japanese",
                   "Korean", "Chinese", "Mandarin")
# The Job Opportunities "Skip reason" options for languages; any other language is "Other".
LANGUAGE_REASONS = ("Polish required", "Dutch required")

_REQUIRES = {
    "Polish": _language_patterns("polish", [
        r"j[eę]zyk(?:a|iem)?\s+polsk",
        r"znajomo[sś][cć]\s+(?:\w+\s+){0,2}polskiego",
        r"\bpolski(?:ego)?\s+(?:na\s+poziomie|[(:\-]?\s*(?:b2|c1|c2))",
    ]),
    "Dutch": _language_patterns("dutch", [
        r"\bnederlands(?:e taal)?\s+(?:\w+\s+){0,2}(?:vereist|verplicht|noodzakelijk|een must)",
        r"vloeiend\s+(?:\w+\s+){0,2}nederlands",
        r"beheersing\s+van\s+(?:de|het)\s+nederlands",
        r"\bnederlandstalig",
        r"\bnederlands\s+op\s+(?:b2|c1|c2)",
    ]),
    **{lang: _language_patterns(lang.lower(), []) for lang in OTHER_LANGUAGES},
}
_TITLE_LANGUAGES = {lang.lower(): lang for lang in ("Polish", "Dutch", *OTHER_LANGUAGES)}

# Common short words: a posting that uses many more of one language's words than English
# words is written in that language.
_STOPWORDS = {
    "English": frozenset("the and to of you with for our we are is your in will on".split()),
    "Polish": frozenset("i w z na do oraz jest sie dla lub jak od po przy nasz twoj".split()),
    "Dutch": frozenset("de het een en van voor met je wij jouw bij ons naar zijn is".split()),
}
MIN_WORDS = 15  # fewer common words than this: too short to tell
# A short text (an Adzuna snippet) needs fewer words but a clearer lead over English
# (1 Oct test T6: a Dutch and a Polish snippet were saved).
MIN_WORDS_SHORT = 5
SHORT_LEAD = 3
# Words of a job title that only a Polish or Dutch title has ("Inżynier DevOps (k/m)").
_TITLE_WORDS = {
    "Polish": re.compile(r"\b(?:in[z\u017c]ynier\w*|specjalist\w*|programist\w*|"
                         r"administrator\w* system\w*|ds\.)", re.IGNORECASE),
    "Dutch": re.compile(r"\b(?:medewerker|beheerder|ontwikkelaar|adviseur)\b", re.IGNORECASE),
}


def _counts(text: str | None) -> dict[str, int]:
    words = canon(text).split()
    return {lang: sum(w in stop for w in words) for lang, stop in _STOPWORDS.items()}


# SCREEN-07 (14 Dec, Schuberg Philis): an advert written in Dutch ended with two English
# diversity paragraphs, so its common words were 54 Dutch against 35 English and it was not
# "written in Dutch". Line by line it was clear: 9 Dutch lines, 3 English ones.
LINE_WORDS = 2  # a line with fewer common words says nothing about its language
MIN_LINES = 3


def _lines_in(text: str, lang: str) -> bool:
    """Most lines of a text with line breaks are written in `lang`."""
    mine = english = 0
    for line in text.splitlines():
        counts = _counts(line)
        if counts[lang] >= LINE_WORDS and counts[lang] > counts["English"]:
            mine += 1
        elif counts["English"] >= LINE_WORDS and counts["English"] > counts[lang]:
            english += 1
    return mine >= MIN_LINES and mine >= 2 * english


def written_in(text: str | None) -> str | None:
    """"Polish" or "Dutch" when the text is clearly written in it, else None."""
    counts = _counts(text)
    for lang in ("Polish", "Dutch"):
        if counts[lang] >= MIN_WORDS and counts[lang] >= 2 * counts["English"]:
            return lang
        if counts[lang] >= MIN_WORDS_SHORT and counts[lang] >= SHORT_LEAD * max(
                counts["English"], 1):
            return lang
        if counts[lang] >= MIN_WORDS and _lines_in(str(text), lang):
            return lang
    return None


def title_written_in(title: str | None) -> str | None:
    """"Polish" or "Dutch" for a title written in that language, else None."""
    for lang, pattern in _TITLE_WORDS.items():
        if title and pattern.search(title):
            return lang
    return None


def _required_segments(text: str) -> list[str]:
    return [seg for seg in segments(text)
            if not _OPTIONAL.search(seg) and not _OFFERED.search(seg)]


def title_language(title: str | None) -> str | None:
    """A language named in the title ("macOS Engineer (German-Speaking)", "L1, French")."""
    for word in canon(title).split():
        if word in _TITLE_LANGUAGES:
            return _TITLE_LANGUAGES[word]
    return None


# SCREEN-21 (29 Dec, TeamQuest): the advert has a list "Języki" with the lines "Polski" and
# "Angielski", no other word. Each line of such a list is a language the job asks for.
_LIST_HEAD = re.compile(
    r"^\W*(?:(?:wymagane|znajomo[sś][cć])\s+)?(?:j[eę]zyki(?:\s+obce)?|languages?(?:\s+"
    r"(?:skills|requirements?|required))?|required\s+languages?|talen(?:kennis)?)"
    r"\s*(?:[:\-]\s*(?P<rest>.*))?$", re.IGNORECASE)
_LIST_NAMES = {
    "polski": "Polish", "angielski": "English", "niemiecki": "German", "francuski": "French",
    "holenderski": "Dutch", "niderlandzki": "Dutch", "hiszpanski": "Spanish",
    "nederlands": "Dutch", "engels": "English", "duits": "German", "frans": "French",
    "english": "English", **{lang.lower(): lang for lang in ("Polish", "Dutch",
                                                             *OTHER_LANGUAGES)}}
_LIST_STRONG = re.compile(
    r"\b(?:b2|c1|c2|native|mother tongue|fluent|proficient|advanced|bieg[lł]\w*|ojczyst\w*|"
    r"zaawansowan\w*|vloeiend|moedertaal)\b", re.IGNORECASE)
MAX_LIST_LINE = 40  # a longer line is a sentence, not an item of the list


def listed_languages(description: str | None) -> dict[str, tuple[str, str]]:
    """The languages of a list under "Języki" or "Languages": {language: (level, its line)}.
    The level: "strong" (B2 or more, fluent, native), "optional" (nice to have) or ""."""
    found: dict[str, tuple[str, str]] = {}

    def read(item: str) -> bool:
        words = canon(item).split()
        lang = _LIST_NAMES.get(words[0]) if words and len(item) <= MAX_LIST_LINE else None
        if lang is None or _OFFERED.search(item.lower()):
            return False
        level = ("optional" if _OPTIONAL.search(item.lower()) or "mile widzian" in item.lower()
                 else
                 "strong" if _LIST_STRONG.search(item) else "")
        found.setdefault(lang, (level, " ".join(item.split())))
        return True

    inside = False
    for line in re.sub(r"<br\s*/?>", "\n", description or "").splitlines():
        text = line.strip(" \t\u2022*-\u00b7")
        if not text:
            continue
        head = _LIST_HEAD.match(text)
        if head:
            items = [i for i in re.split(r"[,;/]|\bi\b|\band\b|\ben\b", head["rest"] or "")
                     if i.strip()]
            inside = not items  # "Języki: Polski, Angielski" on one line
            for item in items:
                read(item.strip())
        elif inside:
            inside = read(text)
    return found


def language_block(description: str | None, title: str | None = None) -> str | None:
    """The language the job needs that is not English ("Polish", "German"), else None."""
    lang = title_language(title) or title_written_in(title)
    if lang or not description:
        return lang
    segments = _required_segments(description)
    for lang, patterns in _REQUIRES.items():
        if any(p.search(seg) for seg in segments for p in patterns):
            return lang
    for lang, (level, _line) in listed_languages(description).items():
        if lang != "English" and level == "strong":  # SCREEN-21
            return lang
    return written_in(description)


_B2B = re.compile(r"\bb2b\b|\+\s*vat\b|\bnetto\s*\+|\bnet\s*\+\s*vat\b")
_EMPLOYMENT = re.compile(
    r"umow[aąęy]\s+o\s+prac|\buop\b|employment contract|contract of employment|"
    r"permanent contract|permanent (?:role|position|employment)|full[\s-]time employment|"
    r"umow[aąęy]\s+zlecen|any form of cooperation|dowoln[aą]\s+form[aąe]\s+wsp[oó]lpracy|"
    r"forma zatrudnienia do wyboru|b2b\s*(?:or|lub|/|,)\s*(?:uop|umowa|employment)|"
    r"(?:uop|umowa o prac[eę]|employment)\s*(?:or|lub|/|,)\s*b2b"
)


def b2b_only(country: str | None, description: str | None, salary: str | None = None) -> bool:
    """True for a job in Poland that clearly offers only a B2B contract."""
    if country != "Poland":
        return False
    text = f"{description or ''}\n{salary or ''}".lower()
    return bool(_B2B.search(text)) and not _EMPLOYMENT.search(text)


_WORK_RIGHT = r"(?:right to work|work permit|work authori[sz]ation|work visa|" \
              r"eligib\w* to work|authori[sz]ed to work|permission to work)"
_EU = r"(?:eu|eea|eu/eea|european\s+union|european\s+economic\s+area)"
_NO_SPONSORSHIP = re.compile(
    r"\bno\s+(?:visa\s+)?sponsor(?:ship|ing)\b"
    r"|\b(?:visa\s+)?sponsorship\s+(?:is\s+)?(?:not|un)\s*(?:available|provided|offered|possible)"
    r"|\b(?:unable|not able|cannot|can\s*not|can't|do not|don't|will not|won't|does not|"
    r"doesn't)\s+(?:to\s+)?(?:offer\s+|provide\s+|support\s+)?(?:visa\s+)?sponsor"
    # SCREEN-19 (29 Dec, EY Dublin: "Available for Work Visa Sponsorship: NO"): a label with
    # the answer no. Never "Not stated", "No problem" or a yes after another no.
    r"|\bsponsorship(?:\s+(?!no\b|not\b)[a-z]+){0,2}[\s*_]*(?::|=|\s[-\u2013]\s)[\s*_]*"
    r"(?:(?:no|none)[\s*_]*(?=[.,;|)\]/\n]|$)|not\s+(?:available|provided|offered|possible)\b)"
    r"|\bwithout\s+(?:the\s+need\s+for\s+|requiring\s+)?(?:visa\s+|employer\s+)?sponsorship"
    rf"|\bmust\s+(?:already\s+)?(?:have|hold|possess|be)\s+(?:\w+\s+){{0,4}}{_WORK_RIGHT}"
    rf"|\b(?:eu|eea|eu/eea|eu\s+eea|european)\s+{_WORK_RIGHT}\s+(?:is\s+)?(?:required|mandatory|"
    r"needed|a must)"
    rf"|\b{_WORK_RIGHT}\s+(?:in\s+the\s+(?:eu|eea)\s+)?(?:is\s+)?(?:required|mandatory|a must)"
    r"|\brelocation\s+(?:provided|assistance|support|package|offered)\W{0,12}"
    r"(?:none|no|not\s+(?:provided|available|offered))\b"
    # Only EU nationals or citizens (Phase 19 A-04, 3 Nov: "must be a national of an EU
    # member state" was screened Apply high with "Sponsorship: Stated yes").
    rf"|\bnationals?\s+of\s+(?:an?\s+)?{_EU}\s+(?:member\s+)?(?:states?|countr(?:y|ies))"
    rf"|\b(?:must|need\s+to|have\s+to|required\s+to|requires\s+(?:you|candidates)\s+to)"
    rf"\s+(?:already\s+)?be\s+(?:an?\s+)?{_EU}\s+(?:nationals?|citizens?)\b"
    rf"|\b{_EU}\s+(?:citizenship|nationality)\s+(?:is\s+)?(?:required|mandatory|needed|a must)"
    rf"|\b(?:only\s+(?:open\s+to\s+)?{_EU}\s+(?:citizens|nationals)"
    rf"|{_EU}\s+(?:citizens|nationals)\s+only)\b"
    # SCREEN-02 (9 Dec, Schuberg Philis): "not able to consider candidates who are not living
    # and working in the Netherlands. At this moment we are not providing relocation
    # sponsorships" was Apply low: residents only is no sponsorship for you.
    r"|\b(?:not\s+able\s+to|unable\s+to|cannot|can\s*not|can't|do\s+not|don't|will\s+not|"
    r"won't)\s+consider\s+(?:candidates|applicants|applications)\s+(?:who|that)\s+"
    r"(?:are|do)\s+not\s+(?:currently\s+|already\s+)?(?:living|live|residing|reside|based|"
    r"located)\b"
    r"|\b(?:only|exclusively)\s+(?:consider|accept|open\s+to)\s+(?:candidates|applicants|"
    r"applications)\s+(?:who\s+are\s+)?(?:currently\s+|already\s+)?(?:living|residing|based|"
    r"located)\s+in\b"
    r"|\b(?:candidates|applicants|you)\s+(?:must|need\s+to)\s+(?:already|currently)\s+"
    r"(?:live|reside|be\s+(?:based|living|residing|located))\s+in\b"
    r"|\bnot\s+(?:providing|offering|able\s+to\s+(?:offer|provide))\s+(?:any\s+)?"
    r"relocation\s+(?:sponsorships?|support|assistance|packages?)\b"
)


def no_sponsorship(description: str | None) -> bool:
    """True when the posting says there is no visa sponsorship or relocation, or that you
    must already have the right to work there."""
    if not description:
        return False
    text = re.sub(r"<br\s*/?>", "\n", description.lower())
    return bool(_NO_SPONSORSHIP.search(text))


# SCREEN-22 (31 Dec, Rabobank's Early Career Program, Apply high): "You currently live in the
# Netherlands" and "Recently graduated ..., and after that no more than 2 years of work
# experience" were must-haves. You live abroad and have more years than that.
RESIDENTS = "Only for people who live there already"
GRADUATES = "For recent graduates"
_COUNTRY_NAMES = {"Netherlands": r"(?:the\s+)?(?:netherlands|nederland|holland)",
                  "Poland": r"(?:poland|polsce)",
                  "Ireland": r"(?:the\s+)?(?:republic\s+of\s+)?ireland"}
_NOW = r"(?:currently|already|at\s+present|presently)"
_LIVING = r"(?:living|residing|based|located|resident)"
# {c}: the job's country. "You will be based in" is where the work is, not where you live now.
_LIVES = (
    rf"\b(?:you|candidates?|applicants?)\s+(?:(?:must|should|need\s+to|have\s+to|are\s+required"
    rf"\s+to)\s+)?(?:{_NOW}\s+)?(?:live|reside)\s+(?:{_NOW}\s+)?in\s+{{c}}\b",
    rf"\b(?:you\s+are|you're|you\s+must\s+be|candidates\s+must\s+be|applicants\s+must\s+be)\s+"
    rf"(?:{_NOW}\s+{_LIVING}|living|residing|resident)\s+in\s+{{c}}\b",
    r"\b(?:you\s+are|you're)\s+(?:based|located)\s+in\s+{c}\b",
    rf"^\W*(?:{_NOW}\s+{_LIVING}|(?:must\s+)(?:{_NOW}\s+)?(?:live|reside))\s+in\s+{{c}}\b",
    r"\b(?:je|jij|u)\s+(?:woont|bent\s+woonachtig)\s+(?:\w+\s+)?in\s+{c}\b",
    r"\bwoonachtig\s+in\s+{c}\b",
)
# A question, a condition, or a line that also takes people who move there.
_MAY_MOVE = re.compile(r"\bif\s+you\b|\bdo\s+you\b|\bwhether\b|\bwhen\s+you\b|\bonce\s+you\b"
                       r"|\brelocat|\bwilling\b|\bmove\s+to\b|\bmoving\b|\bverhui[sz]|\bals\s+je\b"
                       r"|\bnot\s+(?:have|need|required)\b|\bunless\b")
# The posting helps you to come: the AI judges it.
_HELPS_YOU_MOVE = re.compile(
    r"\b(?:we|wij)\s+(?:\w+\s+){0,3}(?:offer|provide|support|help|arrange|sponsor|cover)\w*\s+"
    r"(?:\w+\s+){0,5}(?:relocat\w*|visas?|sponsorship|work\s+permits?)\b"
    r"|\b(?:relocation|visa)\s+(?:support|assistance|package|help|sponsorship)\s+"
    r"(?:is\s+)?(?:available|provided|offered|included|possible)\b")


def residents_only(description: str | None, country: str | None) -> bool:
    """The posting asks that you live in the job's country now."""
    name = _COUNTRY_NAMES.get(country or "")
    if not description or name is None or _HELPS_YOU_MOVE.search(description.lower()):
        return False
    patterns = [re.compile(p.replace("{c}", name)) for p in _LIVES]
    return any(p.search(seg) for seg in _required_segments(description)
               if not _MAY_MOVE.search(seg) for p in patterns)


_FEW = r"(?:one|two|1|2)"
_KIND = r"(?:(?:relevant|work(?:ing)?|professional|job|practical|prior|full[\s-]time)\s+){0,3}"
_FOR_GRADUATES = re.compile(
    r"^\W*(?:you(?:\s+have|\s+are|'ve|'re)?\s+)?(?:an?\s+)?recent(?:ly)?\s+(?:graduated?\b)"
    r"|\byou(?:\s+have|\s+are|'ve|'re)\s+(?:an?\s+)?recent(?:ly)?\s+graduated?\b"
    r"|\b(?:only|exclusively)\s+(?:for|open\s+to)\s+recent\s+graduates\b"
    r"|\b(?:open|intended|meant|designed)\s+(?:for|to)\s+recent\s+graduates\s+only\b"
    rf"|\b(?:no|not)\s+more\s+than\s+{_FEW}\s+years?['\u2019]?\s+(?:of\s+)?{_KIND}experience\b"
    rf"|\b(?:at\s+most|a?\s*maximum(?:\s+of)?|max\.?|up\s+to)\s+{_FEW}\s+years?['\u2019]?\s+"
    rf"(?:of\s+)?{_KIND}experience\b"
    rf"|\bgraduated\s+(?:\w+\s+){{0,6}}(?:in|within)\s+the\s+(?:last|past)\s+"
    rf"(?:{_FEW}\s+)?(?:years?|\d+\s+months)\b")
_NOT_ONLY_GRADUATES = re.compile(
    r"\bnot\s+(?:be\s+)?considered\b|\bor\s+(?:more|experienced|(?:an?\s+)?experienced)\b"
    r"|\bas\s+well\s+as\b|\bminimum\b|\bat\s+least\b|\bwhether\b|\bif\s+you\b")


def graduates_only(description: str | None) -> bool:
    """The posting is for people who graduated just now, with at most two years of work."""
    return bool(description) and any(
        _FOR_GRADUATES.search(seg) for seg in _required_segments(str(description))
        if not _NOT_ONLY_GRADUATES.search(seg))


# A title that says it is a programme for starters: you look yourself, never Apply high.
_EARLY_CAREER = re.compile(r"\bearly\s+careers?\b|\bgraduate\b|\btrainee(?:ship)?\b"
                           r"|\byoung\s+(?:professional|talent)s?\b")


def early_career(title: str | None) -> bool:
    return bool(_EARLY_CAREER.search(canon(title)))


# "This is not a fully remote role" is not a remote job; "hybrid" or an office anywhere keeps it.
_FULLY_REMOTE = re.compile(
    r"(?<!not )(?<!not a )\b(?:fully|completely|100\s*%)[\s-]*remote\b|\bremote[\s-]only\b"
    r"|\b100\s*%\s*zdaln|\bw\s+pe[lł]ni\s+zdaln|\bvolledig\s+(?:remote|op\s+afstand)"
)
_OFFICE = re.compile(
    r"\bhybrid|\bhybryd|\bhybride\b|\bon[\s-]?site\b|\bin[\s-]office\b|\bin the office\b"
    r"|\b(?:from|at|in) (?:the|our) office|\boffice[\s-]based\b|\bw biurze\b|\bstacjonarn"
    r"|\bop kantoor\b|\bop locatie\b"
)


def fully_remote(description: str | None) -> bool:
    """True when the posting says the job is fully remote and names no hybrid or office work."""
    if not description:
        return False
    text = description.lower()
    return bool(_FULLY_REMOTE.search(text)) and not _OFFICE.search(text)


NO_SPONSORSHIP = "No visa sponsorship"
B2B_ONLY = "B2B only"
FULLY_REMOTE = "Fully remote"
LOCATION = "Location"  # SCREEN-02: the job is on site in another country

# SCREEN-02 (9 Dec, Air Apps): the row said Amsterdam (the LinkedIn alert) and the description
# "fully onsite position, based at our office in Lisbon". On-site places outside your
# countries, as the description names them.
ABROAD_PLACES: dict[str, tuple[str, ...]] = {
    "Portugal": ("portugal", "lisbon", "lisboa", "porto"),
    "Spain": ("spain", "madrid", "barcelona", "valencia", "malaga"),
    "Germany": ("germany", "berlin", "munich", "hamburg", "frankfurt", "cologne"),
    "France": ("france", "paris", "lyon"),
    "United Kingdom": ("united kingdom", "london", "manchester", "edinburgh"),
    "Belgium": ("belgium", "brussels", "antwerp"),
    "Czechia": ("czechia", "czech republic", "prague", "brno"),
    "Romania": ("romania", "bucharest", "cluj"),
    "Italy": ("italy", "milan", "rome", "turin"),
    "Switzerland": ("switzerland", "zurich", "geneva", "basel"),
    "Austria": ("austria", "vienna"),
    "Sweden": ("sweden", "stockholm"),
    "Denmark": ("denmark", "copenhagen"),
    "Norway": ("norway", "oslo"),
    "Finland": ("finland", "helsinki"),
    "Hungary": ("hungary", "budapest"),
    "Greece": ("greece", "athens"),
    "Bulgaria": ("bulgaria", "sofia"),
    "Serbia": ("serbia", "belgrade"),
    "Lithuania": ("lithuania", "vilnius"),
    "Estonia": ("estonia", "tallinn"),
    "Latvia": ("latvia", "riga"),
    "India": ("india", "bangalore", "bengaluru", "pune", "hyderabad", "chennai", "mumbai"),
    "United States": ("united states", "new york", "san francisco", "seattle", "austin"),
}
_ONSITE_WORDS = re.compile(r"\b(?:fully\s+)?on[\s-]?site\b|\boffice[\s-]based\b"
                           r"|\bin[\s-]office\b|\bat\s+our\s+office\b")
_ONSITE_AT = re.compile(
    r"\b(?:based\s+(?:at|in|out\s+of)|located\s+(?:at|in)|work(?:ing)?\s+from|"
    r"on[\s-]?site\s+(?:at|in)|offices?\s+in)\s+(?:our\s+|the\s+)?"
    r"(?:(?:main\s+)?office\s+in\s+|offices\s+in\s+|hq\s+in\s+|headquarters\s+in\s+)?"
    r"([a-z][a-z .'-]{1,40})")


def onsite_abroad(description: str | None, country: str | None,
                  city: str | None = None) -> str | None:
    """The other country an on-site posting places the job in ("based at our office in
    Lisbon" -> Portugal), or None. Only when the description says on site and does not name
    the row's own city or country."""
    if not description or not country:
        return None
    text = " ".join(description.lower().split())
    if not _ONSITE_WORDS.search(text):
        return None
    own = [w for w in (city, country) if w and w.lower() not in ("remote", "")]
    if any(re.search(rf"\b{re.escape(w.lower())}\b", text) for w in own):
        return None  # "Lisbon or Amsterdam": your place is named too
    for match in _ONSITE_AT.finditer(text):
        phrase = f" {match.group(1)} "
        for place, names in ABROAD_PLACES.items():
            if place != country and any(f" {name} " in phrase or phrase.startswith(f" {name}")
                                        for name in names):
                return place
    return None


# SCREEN-07 (14 Dec, Schuberg Philis "Freelance Windows DevOps Engineer", "Contract: Freelance /
# ZZP"): a freelance-only job was Apply normal. On a work permit you are employed, so a job
# offered only as freelance (ZZP, contractor, interim) cannot be taken.
FREELANCE_ONLY = "Freelance only"
_FREELANCE_WORD = r"(?:freelance(?:r)?|zzp(?:'?er)?|self[- ]employed|interim|contractor)"
_FREELANCE_TITLE = re.compile(rf"\b{_FREELANCE_WORD}\b")
# Read on canon() text, where "Contract: Freelance / ZZP" is "contract freelance zzp".
_FREELANCE_TERMS = re.compile(
    rf"\b(?:contract(?:\s+type)?|type of contract|employment type|dienstverband|contractvorm"
    rf"|soort contract)\s+{_FREELANCE_WORD}\b")
# Employment offered too. Not "employment" alone: "equal employment opportunity" is in many
# footers.
_ALSO_EMPLOYED = re.compile(
    r"\b(?:permanent|employment contract|contract of employment|full[- ]time employment"
    r"|loondienst|vast(?:e)?\s+(?:dienstverband|contract|baan)|in dienst|payroll"
    r"|fixed[- ]term)\b")


def freelance_only(description: str | None, title: str | None = None) -> bool:
    """The job is offered only as freelance work: its title or its contract line says so,
    and the text names no employment as well ("freelance or permanent")."""
    text = canon(description)
    named = bool(_FREELANCE_TITLE.search(canon(title))) or bool(_FREELANCE_TERMS.search(text))
    return named and not _ALSO_EMPLOYED.search(text)


def cannot_take(country: str | None, description: str | None, salary: str | None = None,
                title: str | None = None, remote_ok: bool = True) -> str | None:
    """Why a free check rules the job out ("German required", "B2B only", "No visa
    sponsorship", "Fully remote" when remote_ok is False), else None. skip_reason() gives the
    Job Opportunities option for it."""
    lang = language_block(description, title)
    if lang:
        return f"{lang} required"
    if b2b_only(country, description, salary):
        return B2B_ONLY
    if freelance_only(description, title):
        return FREELANCE_ONLY
    if no_sponsorship(description):
        return NO_SPONSORSHIP
    if residents_only(description, country):
        return RESIDENTS
    if graduates_only(description):
        return GRADUATES
    if not remote_ok and fully_remote(description):
        return FULLY_REMOTE
    return None


NO_SPONSORSHIP_REASON = "No sponsorship"  # the Skip reason option for NO_SPONSORSHIP


def skip_reason(label: str) -> str:
    """The Job Opportunities "Skip reason" option for a cannot_take() label: the language,
    B2B and no-sponsorship options exist, anything else is "Other" (the schema is never
    changed here: the "No sponsorship" option is added to the column by hand)."""
    if label in (NO_SPONSORSHIP, RESIDENTS):  # residents only is no sponsorship for you
        return NO_SPONSORSHIP_REASON
    # SCREEN-02 (9 Dec, Dot Collective): a remote job's Skip reason was "Other".
    return label if label in (*LANGUAGE_REASONS, B2B_ONLY, FULLY_REMOTE, LOCATION) else "Other"
