"""A job page whose data is about another job than its heading (FETCH-41 C, 28 Dec).

JustRelate's page has the heading "DevOps Engineer (m/f/d)", but its JobPosting data says
"Senior Account Manager (m/f/d)" in Paris, with that job's text. The bot reads the data first,
so /jd (and the look-up in /fetch) would have saved the wrong job.

When the page's only h1 is a job title and the data's title is a different one, that data is
left out: title, place and text come from the page itself. A heading that is no job title
("Join our team"), several headings, or no heading: the data counts, as before. Two titles are
one job when most words that say what the job is are the same ("Inzynier DevOps" and "DevOps
Engineer", "Cloud Engineer" and "Cloud Engineer - Remote, Poland") with the same level words.
"""

from __future__ import annotations

import json
import logging
from typing import Any

log = logging.getLogger("jobengine.sweep")

LD_JSON = "application/ld+json"
MAX_HEADING = 120
# Words that say little about which job it is.
GENERIC = frozenset("engineer inzynier developer specialist specjalista consultant technician "
                    "expert and with for the of in at m w f d k x v h".split())
SAME_LEVEL = {"sr": "senior", "jr": "junior"}


def heading(soup: Any) -> str:
    """The page's only h1 when it is a job title, else ""."""
    from jobengine.sweep.job_links import JOB_WORDS

    heads = [h.get_text(" ", strip=True) for h in soup.find_all("h1")]
    heads = [h for h in dict.fromkeys(heads) if h]
    if len(heads) != 1 or len(heads[0]) > MAX_HEADING or not JOB_WORDS.search(heads[0]):
        return ""
    return heads[0]


def same_job(a: str, b: str) -> bool:
    """Two titles of one page name the same job (see above)."""
    from jobengine.sweep.crossmatch import title_key
    from jobengine.sweep.job_links import NEVER_EXTRA, same_title

    if same_title(a, b):
        return True
    left, right = ({SAME_LEVEL.get(w, w) for w in title_key(t).split()} for t in (a, b))
    if left & NEVER_EXTRA != right & NEVER_EXTRA:
        return False
    left, right = left - NEVER_EXTRA - GENERIC, right - NEVER_EXTRA - GENERIC
    if not left or not right:
        return True  # "Engineer" says too little to call the data wrong
    return 2 * len(left & right) > min(len(left), len(right))


def drop_other_job(soup: Any) -> str:
    """Take the JobPosting data of another job out of `soup`. Returns the heading when the
    page is left with no JobPosting data because of it, else ""."""
    from jobengine.sweep.fulltext import _is_job_posting, _walk

    scripts = []
    for script in soup.find_all("script", type=LD_JSON):
        try:
            data = json.loads(script.string or script.get_text() or "")
        except ValueError:
            continue
        titles = [str(node.get("title") or "") for node in _walk(data)
                  if _is_job_posting(node)]
        if titles:
            scripts.append((script, titles))
    if not scripts:
        return ""
    title = heading(soup)
    if not title:
        return ""
    # a title that is missing says nothing against the data
    other = [(script, titles) for script, titles in scripts
             if all(t and not same_job(title, t) for t in titles)]
    for script, titles in other:
        log.info("page data of another job left out: the heading is %r, the data says %r",
                 title, titles[0])
        script.decompose()
    return title if len(other) == len(scripts) else ""
