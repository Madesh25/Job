"""FEAT-05 (your choice, 8 Dec): tell you what needs you, without a daily email.

1. Urgent: a Telegram message at once, with sound (your phone shows a banner; a bot cannot
   open a pop-up), when one of these appears:
   - the AI stopped (no Anthropic credit, or the key refused),
   - a Gmail token does not work (m02 or mm),
   - auto-apply forms wait for a question the bot has no answer for,
   - a country has no salary figure in Notion Config (FEAT-04).
2. One pinned "To do now" message with every open item. It is refreshed at the morning check
   and whenever the bot's regular calls find something new; an item leaves the list by itself
   when it is fixed; a Done button only for what the bot cannot check (the LinkedIn
   connections export older than 30 days). Pinned without a sound, unpinned when empty.
   Optional: Notion Config anthropic.key_ends (YYYY-MM-DD) warns 7 days before the Claude
   key ends.
3. The bot itself down: healthchecks.io emails you (heartbeat.py, the healthcheck-url secret).

Here: the list (items), its text and buttons, and what Bot State remembers.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

KEY = "todo.now"  # bot_state: {"message_id", "keys", "body", "at"}
DONE_KEY = "todo.done"  # bot_state: {item key: "YYYY-MM" marked done}
TOKENS_KEY = "todo.gmail"  # bot_state: {"day": iso, "problems": {account: reason}}
KEY_ENDS = "anthropic.key_ends"  # Notion Config: the day the Claude key stops working
KEY_ENDS_DAYS = 7
FORMS_DAYS = 7  # dry runs older than this no longer count as waiting
EVERY_MINUTES = 10  # long polling: at most this often
TITLE = "📌 To do now"
URGENT = "🔴 Needs you now: {text}"
EMPTY = "✅ Nothing needs you now."
DONE_PREFIX = "td:"


@dataclass(frozen=True)
class Item:
    key: str
    text: str
    urgent: bool = False
    done_button: str = ""  # the button label when only you can say it is done


def ai_item(state: Any) -> Item | None:
    from jobengine.llm import credit_problem

    problem = credit_problem(state)
    return Item("ai", f"AI stopped: {problem}.", urgent=True) if problem else None


def gmail_items(state: Any) -> list[Item]:
    problems = ((state.get(TOKENS_KEY) or {}).get("problems") or {}) if state else {}
    return [Item(f"gmail.{account}", f"Gmail token {account} does not work ({reason}): "
                 "/gmailtoken shows how to replace it.", urgent=True)
            for account, reason in sorted(problems.items()) if reason]


def check_tokens(state: Any, s: Any, today: date,
                 check: Callable[[str | None], str | None] | None = None) -> None:
    """Once a day: which Gmail tokens do not work (a refresh call each)."""
    from jobengine import gmail_renew

    saved = state.get(TOKENS_KEY) or {}
    if saved.get("day") == today.isoformat():
        return
    check = check or gmail_renew.refresh_error
    problems = {}
    for account in gmail_renew.ACCOUNTS:
        token = gmail_renew.current_token(s, account)
        if token:  # a mailbox you have not set up is not a problem
            problems[account] = check(token)
    state.set(TOKENS_KEY, {"day": today.isoformat(), "problems": problems})


def forms_item(state: Any, now: datetime) -> Item | None:
    from jobengine.apply import form_review

    runs = form_review.waiting_for_you(state, now - timedelta(days=FORMS_DAYS))
    if not runs:
        return None
    first = runs[0]
    question = (first.get("open") or ["?"])[0]
    more = f" and {len(runs) - 1} more form(s)" if len(runs) > 1 else ""
    return Item("forms", f"Auto-apply: {first.get('job') or 'a form'}{more} waits for an "
                         f"answer the bot does not have (\"{question[:80]}\"). Save it with "
                         "/answer <question> = <answer>, then send /autoapply.", urgent=True)


def salary_item(s: Any, config: Any) -> Item | None:
    from jobengine.apply import salary

    countries = list((getattr(s, "apply_pack", None) or {}).get("countries") or {})
    missing = [c for c in countries if salary.missing_figure(config, c, s)]
    if not missing:
        return None
    keys = ", ".join(salary.CONFIG_KEY.format(country=c.lower()) for c in missing)
    return Item("salary", f"No salary figure in Notion Config for {', '.join(missing)}: add "
                          f"{keys} (for example \"EUR 65000 a year\"). Used when a posting "
                          "gives no range.", urgent=True)


def linkedin_item(state: Any, today: date) -> Item | None:
    from jobengine.contacts import connections

    when, _count = connections.last_import(state)
    if when is None or (today - when).days < connections.REFRESH_DAYS:
        return None
    if (state.get(DONE_KEY) or {}).get("linkedin") == today.strftime("%Y-%m"):
        return None
    return Item("linkedin", f"LinkedIn connections export is {(today - when).days} days old: "
                            "send a new one (/connections says how).",
                done_button="Done: LinkedIn export")


def key_end_item(config: Any, today: date) -> Item | None:
    value = str((config.get(KEY_ENDS) if config is not None else None) or "").strip()
    try:
        ends = date.fromisoformat(value[:10])
    except ValueError:
        return None
    left = (ends - today).days
    if left > KEY_ENDS_DAYS:
        return None
    when = "has ended" if left < 0 else f"ends on {ends:%d %b}"
    return Item("keyend", f"The Claude key {when}: make a new one, add it as a new version of "
                          "the Anthropic secret and redeploy, then change Notion Config "
                          f"{KEY_ENDS}.")


def items(state: Any, s: Any, config: Any, now: datetime) -> list[Item]:
    today = now.date()
    found = [ai_item(state), *gmail_items(state), forms_item(state, now),
             salary_item(s, config), linkedin_item(state, today), key_end_item(config, today)]
    return [i for i in found if i is not None]


def body(found: list[Item]) -> str:
    return "\n".join(f"{n}. {item.text}" for n, item in enumerate(found, 1))


def text(found: list[Item], now: datetime) -> str:
    return f"{TITLE} (updated {now:%d %b %H:%M})\n{body(found)}"


def buttons(found: list[Item]) -> list[tuple[str, str]]:
    return [(i.done_button, f"{DONE_PREFIX}{i.key}") for i in found if i.done_button]


def mark_done(state: Any, key: str, today: date) -> None:
    done = dict(state.get(DONE_KEY) or {})
    done[key] = today.strftime("%Y-%m")
    state.set(DONE_KEY, done)


def due(state: Any, now: datetime, minutes: int = EVERY_MINUTES) -> bool:
    """Long polling calls every few seconds: refresh at most every `minutes`."""
    try:
        last = datetime.fromisoformat(str((state.get(KEY) or {}).get("at")))
    except ValueError:
        return True
    return now.replace(tzinfo=None) - last.replace(tzinfo=None) >= timedelta(minutes=minutes)
