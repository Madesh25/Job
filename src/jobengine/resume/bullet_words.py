"""RESUME-11 (15 Dec, Aptiv version 2): which of your words belong in which experience bullet.

The AI hung tools on bullets that do not say you used them there ("... monitoring with
Prometheus and Grafana ..., with Python"). The gate only checked that the skill is yours. A
word now goes into a bullet only when

1. the bullet already names it,
2. it is the kind of something the bullet names ("infrastructure as code": Terraform),
3. you listed it for that bullet (Config resume.bullet_tools), or
4. you asked for it in a correction that speaks of a bullet.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping

from jobengine.reference import OWNED_LEVELS, Reference, canon_term, skill_aliases, term_keys
from jobengine.resume.models import MasterResume
from jobengine.sweep.normalize import canon

log = logging.getLogger(__name__)

ANY = "*"  # a word you asked for without saying which bullet
MAX_TERM_WORDS = 4
Allowed = Mapping[str, Iterable[str]]

# Kinds that only some tools of their category are: Terraform is no configuration management
# and Docker alone orchestrates nothing.
_ORCHESTRATORS = ("kubernetes", "kubeadm", "eks", "aks", "gke", "openshift", "ecs")
_CONFIGURATION = ("ansible", "puppet", "chef", "saltstack")
KIND_NEEDS = {
    "container orchestration": _ORCHESTRATORS,
    "configuration management": _CONFIGURATION,
    "configuration management tools": _CONFIGURATION,
}


def in_text(phrase: str, text: str) -> bool:
    key = canon(phrase)
    return bool(key) and f" {key} " in f" {canon(text)} "


def kind_named(phrase: str, text: str, reference: Reference) -> bool:
    """The bullet names a skill of yours that is of this kind ("Observability": Grafana)."""
    backing = reference.category_backing(phrase)
    if backing is None:
        return False
    needs = next((KIND_NEEDS[k] for k in term_keys(phrase) if k in KIND_NEEDS), None)
    if needs is not None:
        return any(in_text(n, text) for n in needs)
    category = next((s.category for s in reference.skills if s.row_id == backing.row_id), None)
    return any(in_text(name, text)
               for s in reference.skills
               if s.category == category and s.level in OWNED_LEVELS
               for name in (s.name, *skill_aliases(s.name)))


def fits(bullet_id: str, phrase: str, text: str, reference: Reference, allowed: Allowed) -> bool:
    """The phrase may go into this bullet, whose own text is `text`."""
    if in_text(phrase, text) or kind_named(phrase, text, reference):
        return True
    key = canon_term(phrase)
    return bool(key) and any(canon_term(w) == key
                             for w in (*allowed.get(bullet_id, ()), *allowed.get(ANY, ())))


def merge(*parts: Allowed) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for part in parts:
        for bullet_id, words in part.items():
            have = out.setdefault(bullet_id, [])
            have.extend(w for w in words if w not in have)
    return out


def _bullet_ids(master: MasterResume, company: str | None, number: int | None) -> list[str]:
    """The bullets as the preview counts them: "XERAGO bullet 1" is that company's first."""
    return [b.id for b in master.bullets
            if (company is None or canon(b.company) == canon(company))
            and (number is None or int(b.id.rpartition("b")[2]) + 1 == number)]


LINE = re.compile(r"^(?P<company>.+?)\s+(?:bullet\s+)?(?P<number>\d+)\s*:\s*(?P<words>.+)$", re.I)


def from_config(raw: str | None, master: MasterResume) -> dict[str, list[str]]:
    """Config resume.bullet_tools: "XERAGO 1: Docker, Helm; PDSVISION 4: Python"."""
    out: dict[str, list[str]] = {}
    for line in re.split(r"[;\n]+", raw or ""):
        if not line.strip():
            continue
        match = LINE.match(line.strip())
        ids = _bullet_ids(master, match["company"], int(match["number"])) if match else []
        if match is None or not ids:
            log.warning("resume.bullet_tools: no bullet for %r", line.strip())
            continue
        words = [w.strip() for w in match["words"].split(",") if w.strip()]
        out = merge(out, {i: words for i in ids})
    return out


# One request each: "remove using Bash from XERAGO bullet 4 and add Python to ..."
_PARTS = re.compile(r"[;\n]+|\.\s+|,?\s+(?:and|but|then)\s+(?=(?:add|put|use|say|write|mention|"
                    r"insert|remove|drop|delete|take|keep|leave)\b)", re.I)
_ABOUT_BULLETS = re.compile(r"\bbullets?\b|\bexperience\b", re.I)
_TAKES_AWAY = re.compile(r"\b(?:remove|drop|delete|without|never|not|no|take out|leave out)\b"
                         r"|n't\b", re.I)


def from_correction(
    text: str | None, master: MasterResume, reference: Reference,
) -> dict[str, list[str]]:
    """The skills your correction wants in a bullet. "Put Terraform first in the skills" and
    "remove using Bash from bullet 4" allow nothing."""
    out: dict[str, list[str]] = {}
    for part in _PARTS.split(text or ""):
        company = next((c for c in dict.fromkeys(master.companies) if in_text(c, part)), None)
        if _TAKES_AWAY.search(part) or not (company or _ABOUT_BULLETS.search(part)):
            continue
        number = re.search(r"\bbullet\s+(\d+)", part, re.I)
        ids = (_bullet_ids(master, company, int(number[1]) if number else None)
               if company or number else [ANY])
        words = _owned_phrases(part, reference)
        if words:
            out = merge(out, {i: words for i in ids})
    return out


def _owned_phrases(text: str, reference: Reference) -> list[str]:
    tokens = [t for t in (w.strip(".,;:()[]\"'!?") for w in text.split()) if t]
    found: list[str] = []
    i = 0
    while i < len(tokens):
        for n in range(min(MAX_TERM_WORDS, len(tokens) - i), 0, -1):
            phrase = " ".join(tokens[i:i + n])
            if reference.lookup(phrase) or reference.category_backing(phrase):
                found.append(phrase)
                i += n
                break
        else:
            i += 1
    return found


def for_the_job(
    master: MasterResume, keywords: list[str] | None, reference: Reference, allowed: Allowed,
) -> dict[str, list[str]]:
    """Bullet id -> the job's keywords that may go into it and that no bullet names yet."""
    from jobengine.apply import cover

    everything = "\n".join(b.text for b in master.bullets)
    new = [k for k in dict.fromkeys(keywords or []) if not cover._names(k, everything)]
    out = {b.id: [k for k in new if fits(b.id, k, b.text, reference, allowed)]
           for b in master.bullets}
    return {bullet_id: words for bullet_id, words in out.items() if words}


def used(master: MasterResume, edits: Iterable[tuple[str, str]], allowed: Allowed,
         ) -> dict[str, list[str]]:
    """The allowed words each edited bullet now has, kept with the plan: a word you asked for
    stays when you change something else, and only in that bullet."""
    out: dict[str, list[str]] = {}
    for bullet_id, text in edits:
        bullet = master.bullet(bullet_id)
        words = [w for w in (*allowed.get(bullet_id, ()), *allowed.get(ANY, ()))
                 if in_text(w, text) and bullet is not None and not in_text(w, bullet.text)]
        if words:
            out[bullet_id] = list(dict.fromkeys(words))
    return out
