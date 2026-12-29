"""Strategy gate (spec section 7): /fetch is blocked when the strategy is stale."""

from __future__ import annotations

from datetime import date
from typing import Any

from jobengine.config_store import ConfigStore

STAMP_KEY = "last_strategy_update"
BLOCKED = "/fetch is blocked"  # how every message of a closed gate starts


def last_update(config: ConfigStore, state: Any = None, s: Any = None) -> date | None:
    """Config last_strategy_update. Outside prod, a newer bot_state date (stamped by /update,
    Config is not writable there) wins. In prod only Config counts."""
    updated = config.get_date_prefix(STAMP_KEY)
    if state is None or s is None or s.app_env == "prod":
        return updated
    try:
        stamped = date.fromisoformat(str((state.get(STAMP_KEY) or {}).get("date") or ""))
    except ValueError:
        return updated
    return stamped if updated is None or stamped > updated else updated


def _what_to_do(state: Any) -> str:
    """LOG-21 B (29 Dec): after /update the message still said "Run /update first"; the tips
    of that review were open."""
    from jobengine.strategy.runner import RUN_KEY, undecided

    try:
        left = undecided((state.get(RUN_KEY) if state is not None else None) or {})
    except Exception:  # Bot State did not answer: the short text
        left = 0
    if left:
        tips = "1 tip of your /update review waits" if left == 1 else (
            f"{left} tips of your /update review wait")
        return (f"{tips} for Adopt or Reject; /fetch opens when every tip is decided. /update "
                "shows them.")
    return "Run /update first."


def strategy_gate(config: ConfigStore, today: date, state: Any = None,
                  s: Any = None) -> str | None:
    """None when the sweep may run, otherwise the message explaining why not.

    Reads Config last_strategy_update (leading YYYY-MM-DD) and strategy_refresh_days.
    """
    updated = last_update(config, state, s)
    refresh_days = config.get_int("strategy_refresh_days")
    if updated is None or refresh_days is None:
        return (
            f"{BLOCKED}: Config last_strategy_update or strategy_refresh_days is "
            f"missing or invalid. {_what_to_do(state)}"
        )
    if (today - updated).days > refresh_days:
        return (
            f"{BLOCKED}: strategy last updated {updated.isoformat()}, "
            f"older than {refresh_days} days. {_what_to_do(state)}"
        )
    return None
