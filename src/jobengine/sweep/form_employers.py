"""More employers whose form the autopilot can fill (FETCH-44, 29 Dec, your request).

Most postings found are copies on job boards: of 657 different ones on 29 Dec, 608 did not show
where the original is, and 23 were on a form system the bot can fill. After a /fetch the companies
behind such copies (the open suggestions of /newcompanies) are looked for on Greenhouse, Lever,
Ashby, Recruitee, Teamtailor, Workable and Personio, by their name on these public job lists.

- A list counts only when it has one of the very jobs seen (same title, same country): another
  company can have the same short name.
- /newcompanies then names the form system and how many open jobs there fit your filters, and shows
  these companies first. Adding stays your tap.
- At most MAX_COMPANIES a /fetch and MAX_SECONDS; a company without such a list is asked again
  after RETRY_DAYS days. Only public job lists, with the limits the bot has for them already.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

from jobengine.sweep import discover

log = logging.getLogger("jobengine.sweep")

MAX_COMPANIES = 12
MAX_SECONDS = 60
RETRY_DAYS = 14

Keep = Callable[[str, str], bool]


def _due(item: dict[str, Any], today: date) -> bool:
    if item.get("form_url"):
        return False
    _url, platform = discover.site_of(item.get("urls") or [])
    if platform not in ("Unknown", "Custom"):
        return False  # its own link shows the job board already
    asked = str(item.get("form_asked") or "")
    return not asked or asked <= (today - timedelta(days=RETRY_DAYS)).isoformat()


def _proven(postings: list[Any], item: dict[str, Any]) -> bool:
    """The list has one of the jobs the /fetch saw for this company."""
    from jobengine.sweep.job_links import in_place, same_title

    return any(same_title(p.title, role, None, country)
               and (p.location_text or "").strip() and in_place(p.location_text, None, country)
               for p in postings for role in item.get("roles") or []
               for country in item.get("countries") or [])


def look(deps: Any, keep: Keep, clock: Callable[[], float] = time.monotonic) -> list[str]:
    """Look for the suggestions' own job lists; "Company (Greenhouse, 3 jobs)" for each found."""
    from jobengine.apply.form_finder import FILLABLE
    from jobengine.screen.add_link import board_link
    from jobengine.sweep import job_links
    from jobengine.sweep.models import TargetCompany
    from jobengine.sweep.sources import ats

    state = deps.state
    if state is None or deps.get is None:
        return []
    items = dict(((state.get(discover.KEY) or {}).get("items")) or {})
    todo = sorted((k for k, v in items.items() if _due(v, deps.today)),
                  key=lambda k: (-len(items[k].get("roles") or []), k))
    found: list[str] = []
    end, cache = clock() + MAX_SECONDS, {}
    for key in todo[:MAX_COMPANIES]:
        if clock() > end:
            break
        item, name = items[key], str(items[key].get("name") or "")
        country = next(iter(item.get("countries") or []), None)
        try:
            detector = ats.Detector(deps.s, None, deps.get, None, deps.today)
            board = detector.guess(TargetCompany(name, "", "Unknown", True, country))
            if getattr(detector, "unsure", False) and board is None:
                continue  # a system did not answer: asked again next time
            item["form_asked"] = deps.today.isoformat()
            if board is None or board.ats not in FILLABLE:
                continue
            postings = job_links.board_postings(deps, name, board, "", cache)
        except Exception:  # one company never stops the /fetch
            log.exception("job list of %s not looked for", name)
            continue
        if not _proven(postings, item):
            log.info("%s: a %s list with its name has none of its jobs, left out", name,
                     board.ats)
            continue
        fits = sum(1 for p in postings if p.title and keep(p.title, p.location_text or ""))
        item.update(form=FILLABLE[board.ats], form_url=board_link(board), fits=fits)
        found.append(f"{name} ({item['form']}, {fits} job{'' if fits == 1 else 's'})")
    if todo:
        state.set(discover.KEY, {"items": items})
    return found
