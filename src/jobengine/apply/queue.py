"""The auto-apply queue (Autopilot H8 step 4, 25 Oct): which jobs get a dry run, where the
browser runs, and how many forms at once.

- `/autoapply` (or the autopilot with Config `apply.auto` = true) puts the jobs whose resume
  is built (Status "Resume built") in the queue, at most DAILY_LIMIT (50 since 27 Oct, was
  30) a day (Config `apply.daily_limit`).
- Where the browser runs (your idea of 25 Oct, to keep Cloud Run cheap): a laptop worker
  (the bot on your laptop with APPLY_WORKER=laptop) marks itself as seen at every tick and
  takes the queue for free. The bot on Cloud Run asks "Is your laptop on?" when jobs wait
  and the laptop was not seen lately: Yes leaves them to the laptop for LAPTOP_WAIT (15
  minutes); No, no answer, or the laptop not taking them in time: Cloud Run fills them.
  AUTO-MON-03 B (16 Dec): Notion Config `apply.worker` = cloud skips the question, and Cloud
  Run fills them at once (for the DEV autopilot watch, when no laptop runs the bot).
- One worker fills PARALLEL (3) forms at a time (one browser each), never more.
- Each job is a dry run: filled, never submitted, until the auto-submit gate opens
  (`submit_block`, step 5, 27 Oct: prod with DRY_RUN false, Config `apply.submit` = true,
  `apply.approvals_needed` (10) approved dry runs and none wrong in the last 10 (3 Nov: and
  `apply.approvals_per_site` (3) of the form's own site type), today's
  submits under the daily limit). Then a complete form is submitted (apply/form_submit.py)
  and the rest come to you as Apply by hand.

Bot State `apply.queue` holds the jobs: {"items": [{"job", "added", "state", "by", "at"}],
"day": {"date", "count"}, "laptop": "<last seen>", "asked": "<when>", "answer": "yes|no"}.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any

log = logging.getLogger("jobengine.apply")

KEY = "apply.queue"
DAILY_LIMIT = 50  # 27 Oct, your decision (was 30): Config apply.daily_limit wins
PARALLEL = 3
LAPTOP_SEEN = timedelta(minutes=10)  # a laptop worker seen this recently takes the queue
LAPTOP_WAIT = timedelta(minutes=15)  # after "Yes", Cloud Run waits this long
LEASE = timedelta(minutes=20)  # a job taken but not finished in this time is free again
APPROVALS_NEEDED = 10
WAITING, TAKEN, DONE = "waiting", "taken", "done"


def _get(state: Any) -> dict[str, Any]:
    return dict((state.get(KEY) if state is not None else None) or {})


def _set(state: Any, value: dict[str, Any]) -> None:
    if state is not None:
        state.set(KEY, value)


def _limit(config: Any) -> int:
    try:
        return max(0, int(str(config.get("apply.daily_limit") or DAILY_LIMIT).strip()))
    except ValueError:
        return DAILY_LIMIT


def add(state: Any, config: Any, job_ids: Sequence[str], now: datetime,
        gate_open: bool = False) -> tuple[int, int]:
    """Queue jobs not queued yet, within today's limit. (added, left today).
    16 Nov: a job already filled stays out (a dry run leaves it "Resume built"; it was
    filled again at every tick). It gets one more run only when auto-submit (`gate_open`)
    opened after its last run, so it can be submitted."""
    value = _get(state)
    items = list(value.get("items") or [])
    day = value.get("day") or {}
    count = int(day.get("count") or 0) if day.get("date") == now.date().isoformat() else 0
    room = max(_limit(config) - count, 0)
    known = {i["job"] for i in items
             if i.get("state") != DONE or i.get("gate") or not gate_open}
    added = 0
    for job in job_ids:
        if added >= room:
            break
        if job in known:
            continue
        items.append({"job": job, "added": now.isoformat(timespec="seconds"),
                      "state": WAITING})
        known.add(job)
        added += 1
    value.update(items=items[-200:], day={"date": now.date().isoformat(),
                                         "count": count + added})
    _set(state, value)
    return added, room - added


def waiting(state: Any, now: datetime) -> list[str]:
    """Jobs to fill: waiting, or taken longer than LEASE ago (a worker that stopped)."""
    out = []
    for item in _get(state).get("items") or []:
        if item.get("state") == WAITING:
            out.append(item["job"])
        elif item.get("state") == TAKEN:
            try:
                if now - datetime.fromisoformat(item.get("at") or "") > LEASE:
                    out.append(item["job"])
            except (ValueError, TypeError):
                out.append(item["job"])
    return out


def parallel_for(s: Any) -> int:
    """How many browsers at once: PARALLEL on your PC, 1 on Cloud Run (P1, 4 Dec: one
    browser already went over the instance's 2 GiB)."""
    return PARALLEL if getattr(s, "app_env", "local") == "local" else 1


TICK_MINUTES = 15  # the auto-apply task runs every 15 minutes (Cloud Scheduler)


def cloud_time(waiting_jobs: int) -> str:
    """AUTO-MON-04 (16 Dec): how long Cloud Run takes for the waiting jobs, one form per
    15-minute run ("about 1 h 30 min")."""
    minutes = max(waiting_jobs, 0) * TICK_MINUTES
    hours, rest = divmod(minutes, 60)
    if not hours:
        return f"about {rest} min"
    return f"about {hours} h" + (f" {rest} min" if rest else "")


def take(state: Any, by: str, now: datetime, n: int = PARALLEL) -> list[str]:
    """Claim up to n jobs for this worker ("laptop" or "cloud")."""
    free = waiting(state, now)[:n]
    if not free:
        return []
    value = _get(state)
    value["items"] = [{**i, "state": TAKEN, "by": by, "at": now.isoformat(timespec="seconds")}
                      if i["job"] in free and i.get("state") != DONE else i
                      for i in value.get("items") or []]
    _set(state, value)
    return free


def prune(state: Any, keep: Sequence[str]) -> list[str]:
    """APPLY-04 (9 Dec retest): drop the waiting jobs not in `keep` (the jobs whose resume
    you approved, desk._apply_ready). APPLY-03 checked only what is added, so the 15 jobs
    queued before it stayed and would be filled without their CV. Returns the dropped jobs;
    Bot State is written only when one is dropped."""
    wanted = {_norm(job) for job in keep}
    value = _get(state)
    items = list(value.get("items") or [])
    dropped = [i["job"] for i in items
               if i.get("state") == WAITING and _norm(i["job"]) not in wanted]
    if dropped:
        value["items"] = [i for i in items
                          if not (i.get("state") == WAITING and i["job"] in dropped)]
        _set(state, value)
    return dropped


def _norm(job: str) -> str:
    return str(job).replace("-", "").lower()


def finish(state: Any, job: str, gate_open: bool = False) -> None:
    """The job is filled; `gate_open`: auto-submit was open for this run."""
    value = _get(state)
    value["items"] = [{**i, "state": DONE, "gate": gate_open} if i["job"] == job else i
                      for i in value.get("items") or []]
    _set(state, value)


def laptop_seen(state: Any, now: datetime) -> None:
    value = _get(state)
    value["laptop"] = now.isoformat(timespec="seconds")
    _set(state, value)


def _since(value: dict[str, Any], key: str, now: datetime) -> timedelta | None:
    try:
        return now - datetime.fromisoformat(value.get(key) or "")
    except (ValueError, TypeError):
        return None


WORKER_KEY = "apply.worker"  # Notion Config: "cloud" = Cloud Run fills at once, no question


def cloud_only(config: Any) -> bool:
    """Config `apply.worker` is "cloud" (any other value or none: ask about the laptop)."""
    try:
        return str(config.get(WORKER_KEY) or "").strip().lower() == "cloud"
    except Exception:  # a Config that cannot be read keeps the question
        return False


def cloud_decision(state: Any, now: datetime, config: Any = None) -> str:
    """What the Cloud Run bot does with waiting jobs: "none" (nothing waits), "laptop" (the
    laptop takes them), "ask" (send "Is your laptop on?"), "wait" (asked, waiting for the
    answer or the laptop), "cloud" (fill them here; at once with `apply.worker` = cloud)."""
    if not waiting(state, now):
        return "none"
    if config is not None and cloud_only(config):
        return "cloud"
    value = _get(state)
    seen = _since(value, "laptop", now)
    if seen is not None and seen <= LAPTOP_SEEN:
        return "laptop"
    asked = _since(value, "asked", now)
    if asked is None or asked > LAPTOP_WAIT * 4:  # a new question for a new batch
        return "ask"
    if value.get("answer") == "no" or asked > LAPTOP_WAIT:
        return "cloud"
    return "wait"


def asked(state: Any, now: datetime) -> None:
    value = _get(state)
    value.update(asked=now.isoformat(timespec="seconds"), answer="")
    _set(state, value)


def answer(state: Any, yes: bool) -> None:
    value = _get(state)
    value["answer"] = "yes" if yes else "no"
    _set(state, value)


def run_parallel(jobs: Sequence[str], fill: Callable[[str], Any],
                 parallel: int = PARALLEL) -> list[Any]:
    """Fill the jobs, at most `parallel` browsers at once; a failed job gives its error."""
    def safe(job: str) -> Any:
        try:
            return fill(job)
        except Exception as exc:  # one broken form never stops the others
            log.warning("auto-apply dry run of %s failed: %s", job, exc)
            return exc

    if not jobs:
        return []
    with ThreadPoolExecutor(max_workers=max(1, min(parallel, len(jobs)))) as pool:
        return list(pool.map(safe, jobs))


SUBMITTED_KEY = "apply.submitted"  # bot_state: {"date": <iso>, "count": <forms submitted>}
PER_SITE_KEY = "apply.approvals_per_site"  # Notion Config (3 Nov): approved runs per type
PER_SITE_NEEDED = 3


def _needed(config: Any) -> int:
    try:
        return int(str(config.get("apply.approvals_needed") or APPROVALS_NEEDED).strip())
    except ValueError:
        return APPROVALS_NEEDED


def submitted_today(state: Any, today: str) -> int:
    value = (state.get(SUBMITTED_KEY) if state is not None else None) or {}
    return int(value.get("count") or 0) if value.get("date") == today else 0


def count_submitted(state: Any, today: str) -> None:
    if state is not None:
        state.set(SUBMITTED_KEY, {"date": today, "count": submitted_today(state, today) + 1})


def per_site_needed(config: Any) -> int:
    try:
        return int(str(config.get(PER_SITE_KEY) or PER_SITE_NEEDED).strip())
    except ValueError:
        return PER_SITE_NEEDED


def submit_block(s: Any, config: Any, approved: int, recent_wrong: int,
                 done_today: int, site: str | None = None,
                 site_approved: int = 0) -> str | None:
    """Why auto-submit is closed now (None: open). Step 5, 27 Oct, your OK: prod with
    DRY_RUN false, Config apply.submit = true, enough approved dry runs and none wrong in the
    last 10, and today's submits under apply.daily_limit. 3 Nov: and `site` (the form's
    site type, form_review.site_key) has its own apply.approvals_per_site approved runs."""
    if getattr(s, "app_env", "") != "prod" or getattr(s, "dry_run", True):
        return "only the prod bot with DRY_RUN false submits"
    if (config.get("apply.submit") or "false").strip().lower() != "true":
        return "Config apply.submit is not true"
    needed = _needed(config)
    if approved < needed or recent_wrong:
        why = f"{approved} of {needed} dry runs approved"
        if recent_wrong:
            why += f", {recent_wrong} marked wrong in the last 10"
        return why
    if done_today >= _limit(config):
        return f"today's {_limit(config)} forms are submitted"
    if site is not None and site_approved < per_site_needed(config):
        return (f"{site} forms: {site_approved} of {per_site_needed(config)} dry runs "
                "approved (each site type needs its own)")
    return None


def site_line(config: Any, by_site: dict[str, int]) -> str:
    """Which site types may be submitted by the bot (3 Nov)."""
    need = per_site_needed(config)
    if not by_site:
        return (f"Per site type: none approved yet (each type, like Workday or Greenhouse, "
                f"needs {need} approved dry runs of its own).")
    parts = [f"{k} {n}/{need}{' ✅' if n >= need else ''}" for k, n in by_site.items()]
    return "Per site type: " + ", ".join(parts) + "."


def submit_status(config: Any, approved: int, recent_wrong: int, s: Any = None,
                  done_today: int = 0) -> str:
    """The /autoapply status line of the auto-submit gate."""
    needed = _needed(config)
    if approved < needed or recent_wrong:
        why = f"{approved} of {needed} dry runs approved"
        if recent_wrong:
            why += f", {recent_wrong} marked wrong in the last 10"
        return f"Auto-submit: off (dry runs only): {why}."
    if (config.get("apply.submit") or "false").strip().lower() != "true":
        return (f"Auto-submit: ready ({approved} dry runs approved, none wrong lately). Set "
                "Notion Config apply.submit = true to turn it on.")
    why = submit_block(s, config, approved, recent_wrong, done_today) if s is not None else None
    if why:
        return f"Auto-submit: on in Config, but not here: {why}."
    return (f"Auto-submit: on. {done_today} of {_limit(config)} forms submitted today; a form "
            "that is not complete comes to you as Apply by hand.")
