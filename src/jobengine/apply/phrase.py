"""A job-page detail as a phrase that fits "The role's focus on {detail}" and "I especially
enjoyed hearing about {detail}" (F25-02, 3 Dec).

The stored details are fragments cut from the job page. Some start with a bare verb
("simplify our large-scale infrastructure"), which reads wrong after "focus on" or "hearing
about"; as a gerund ("simplifying our large-scale infrastructure") it reads right. A detail
that still is not a phrase (it starts with "you will", "we are", "must", ...) is left out.
"""

from __future__ import annotations

import re

# Verbs a job page starts a duty with. Only these are turned into "-ing": an unknown first
# word is kept as it is (most details are noun phrases: "Kubernetes on AWS").
VERBS = frozenset("""
accelerate administer advance align analyse analyze architect assess automate build
champion coach collaborate configure connect contribute coordinate create debug define
deliver deploy design develop document drive empower enable engineer enhance ensure
establish evaluate evolve expand help identify implement improve increase integrate keep
launch lead maintain make manage mentor migrate modernise modernize monitor operate
optimise optimize own partner plan prevent protect provide reduce refine run scale secure
set shape ship simplify streamline strengthen support take test transform troubleshoot
unify upgrade work write
""".split())
DOUBLE = frozenset({"plan", "run", "set", "ship", "debug"})
# A fragment that starts with these is a clause, not a phrase: left out.
NOT_A_PHRASE = frozenset("""
you we they he she it i is are was were be been will would should must can could may
might shall do does did has have had and or but if when while which who that because so
""".split())


def gerund(verb: str) -> str:
    word = verb.lower()
    if word in DOUBLE:
        return word + word[-1] + "ing"
    if word.endswith("ie"):
        return word[:-2] + "ying"
    if word.endswith("e") and not word.endswith(("ee", "ye", "oe")):
        return word[:-1] + "ing"
    return word + "ing"


def as_phrase(detail: str | None) -> str | None:
    """`detail` ready to follow "focus on" or "hearing about", or None when it cannot."""
    text = " ".join(str(detail or "").split()).strip(" .,;:-")
    text = re.sub(r"^(?:to|and|or)\s+", "", text, flags=re.I)
    if not text:
        return None
    first, _, rest = text.partition(" ")
    word = first.lower()
    if word in NOT_A_PHRASE:
        return None
    if word in VERBS and rest:
        text = f"{gerund(word)} {rest}"
    return _joined_verbs(text)


def _joined_verbs(text: str) -> str:
    """P10 / F25-22 (4 Dec, EY): "building and maintain Azure DevOps YAML pipelines": a verb
    joined to a gerund by "and" or "or" takes the -ing form too."""
    def turn(m: re.Match[str]) -> str:
        return f"{m.group(1)} {m.group(2)} {gerund(m.group(3))}"
    return re.sub(r"\b(\w+ing) (and|or) (\w+)\b",
                  lambda m: turn(m) if m.group(3).lower() in VERBS else m.group(0), text)


def first_phrase(details: list[str]) -> str | None:
    """The first detail that reads as a phrase."""
    return next((p for p in (as_phrase(d) for d in details) if p), None)
