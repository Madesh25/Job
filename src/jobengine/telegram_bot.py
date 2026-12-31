"""Telegram bot: /start, /status, /help, /fetch, /pending, /jd, /done and /screen, answering
only the configured chat (messages and button presses alike).

Run with `python -m jobengine.telegram_bot`. It long-polls the Telegram Bot API using the
standard library only. Every outgoing message goes through safety.telegram_text so local and
dev messages carry their [LOCAL] or [DEV] prefix.

Run with `--fake` to use a dummy Telegram in the terminal instead: each line you type is a
message from your chat and the replies are printed. `tap <data>` presses a button, for
example `tap ap:pl-clean`. No token and no network are needed.
"""

from __future__ import annotations

import argparse
import faulthandler
import json
import logging
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from datetime import date, datetime
from pathlib import Path
from typing import Any, TextIO

from jobengine import gmail_renew, next_steps
from jobengine.apply import quick
from jobengine.jobctl import CONTROL, Stopped, end_text, home_time
from jobengine.main import banner
from jobengine.resume import builder as resume_builder
from jobengine.safety import SafetyError, check_startup, telegram_text
from jobengine.screen import autopilot
from jobengine.screen.desk import Desk, Reply, fake_desk, real_desk
from jobengine.settings import ROOT_DIR, Settings, get_settings, use_local_time
from jobengine.sweep import fakes
from jobengine.sweep.gate import BLOCKED
from jobengine.sweep.runner import fake_deps, real_deps, run_sweep
from jobengine.track import reports

log = logging.getLogger("jobengine.telegram_bot")

API_BASE = "https://api.telegram.org"
FILE_METHOD = "_file"  # transport call for a file download (not a Bot API method)
MAX_DOWNLOAD_BYTES = 20_000_000
FAKE_CHAT_ID = "1"
FAKE_FILES_DIR = ROOT_DIR / "out" / "fake"
POLL_TIMEOUT = 30

HELP_TEXT = (
    "Job Engine commands: as in the Command guide; start each day with /next.\n"
    "\n🔵 Find and screen\n"
    "/fetch - search for new jobs, then screen them\n"
    "/screen - screen today's new jobs; /screen week or /screen all for more\n"
    "/screen <url or id> - screen one job again\n"
    "/screen batch - send them at half price, answers later\n"
    "/screen collect - save the answers of that batch\n"
    "/jd <url> - reads a company job link; else paste the text, /done, or send the page\n"
    "/jd - jobs of the last 3 days without a description, by board: send each saved page\n"
    "/add <job link> - save a job from a company's own site, resume and Target Companies\n"
    "/newcompanies - companies hiring for your roles, not in Target Companies\n"
    "/fetchreport - where the last /fetch's postings went and why jobs were dropped\n"
    "/alertcheck - the job alert mails the next /fetch reads, and their jobs\n"
    "\n🟢 Review and apply\n"
    "/pending - pick a country, then today's jobs (/pending week, all, /pending poland)\n"
    "/applytoday - the 3 to 5 best fresh jobs to apply to now\n"
    "/applypack <url or id> - ready answers for a job's form (visa, notice, salary)\n"
    "/autofill - the bookmark that fills forms from the Apply pack\n"
    "/answer <question> = <answer> - save a form answer for every form\n"
    "/answers - saved answers (/answer delete N); /answers start: the common ones\n"
    "/copy - form answers to copy, or send one word: address, salary\n"
    "/dryrun <url or id> - fill the job's form in a browser, never submit\n"
    "/autoapply - fill forms of jobs with a resume; submit when it is on\n"
    "/gaps - skills jobs ask for that you lack, and certificates\n"
    "/keywords - the tools your best jobs name most, to add to LinkedIn\n"
    "\n🟠 Contacts and mails\n"
    "/fetchcontacts - contacts and Gmail drafts for today's applied jobs\n"
    "/contacts <url or id> - contacts for a job, and your LinkedIn connections there\n"
    "/drafts <url or id> - write Gmail drafts for a job's contacts again\n"
    "/connections - your LinkedIn connections; send the export zip to update\n"
    "/credits - contact credits left, asked from each provider\n"
    "/outreach - this week's budget: which approved jobs get contacts and cold mails\n"
    "/mailmode - draft (write Gmail drafts only) or send (check each mail, then send)\n"
    "/mailqueue - mails waiting for the recipient's morning\n"
    "/agencies - recruitment agencies by country; /agencies <name>: the intro mail\n"
    "\n🔴 Replies and interviews\n"
    "/today - run the daily check now (sent mails, replies, bounces, follow-ups)\n"
    "/followups - follow-up drafts waiting to be sent, and follow-ups due soon\n"
    "/prep <url or id> - interview prep: likely questions, gaps, what to ask\n"
    "/thanks <url or id> <name> - the thank-you mail after an interview\n"
    "/stats - applied, replies, reply rates; /stats works: what works by source\n"
    "/digest - the weekly digest now\n"
    "/spotcheck - 2 of the week's resumes to look at (/spotcheck notes)\n"
    "/screencheck - 10 of the week's verdicts to tick in Notion\n"
    "/report - today's daily report now (also every evening, by email)\n"
    "\n🟡 Strategy, health and control\n"
    "/update - monthly strategy research (opens /fetch); /update new again\n"
    "/rules - V16 rules and /fetch gate; /rules form, /rules test <words>\n"
    "/audit - the weekly self-audit now (it also comes every Sunday)\n"
    "/autopilot - fetch, screen, approve the best 10, resumes, contacts, drafts\n"
    "/autopilot when - its schedule and the next run\n"
    "/timetable - when everything runs, your time and theirs\n"
    "/runnow - run a scheduled step now, to test it\n"
    "/next - your day in order: what is done and what to do now\n"
    "/pause 5d - holiday mode: jobs found and screened, none approved or mailed\n"
    "/resume - end holiday mode now\n"
    "/gmailtoken - your Gmail tokens; /gmailtoken m02 or mm renews one\n"
    "/health - Notion, Gmail tokens, Anthropic key, last runs\n"
    "/bills - what is due, and when\n"
    "/bug <what> - report a problem\n"
    "/status - environment, safety, job and contact counts\n"
    "/sources - sweep sources, their secrets and the last counts\n"
    "/start - check that the bot is alive\n"
    "/end - stop the running command at its next step\n"
    "/restart - restart the bot\n"
    "/help - show this list"
)


MESSAGE_LIMIT = 4000  # Telegram allows 4096 characters per message
ENV_LABEL = re.compile(r"^(\[(?:DEV|LOCAL)\]) ")  # safety.telegram_text's label


def split_text(text: str, limit: int = MESSAGE_LIMIT) -> list[str]:
    """`text` in parts of at most `limit` characters, cut at line ends where possible."""
    parts: list[str] = []
    current = ""
    for line in text.split("\n"):
        while len(line) > limit:  # a single very long line: cut it
            if current:
                parts.append(current)
                current = ""
            parts.append(line[:limit])
            line = line[limit:]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit:
            parts.append(current)
            current = line
        else:
            current = candidate
    parts.append(current)
    return [p for p in parts if p.strip()] or [text[:limit]]


MENU_FIRST = ("start", "next", "status", "fetch", "autopilot")  # the / menu starts with these


# 23 Nov, your ask (FEAT-02): the / menu suggests only command names, never the words after
# a space ("/screen we" showed nothing). Each fixed sub-option is its own menu entry, listed
# right after its command: typing "/screen" shows /screen_week, /screen_all and the rest, and
# the bot reads "/screen_week" as "/screen week". Sub-options that need your own text (a job
# link, a company name, /pause 5d) cannot be menu entries. /mailmode send is left out on
# purpose: switching to real sending is never one tap from the menu.
SHORTCUTS: dict[str, tuple[str, str]] = {
    "screen_week": ("screen week", "screen the jobs of the last 7 days"),
    "screen_all": ("screen all", "screen every Unscreened job"),
    "screen_batch": ("screen batch", "send the jobs at half price, answers later"),
    "screen_collect": ("screen collect", "save the answers of the half-price batch"),
    "pending_poland": ("pending poland", "Poland's jobs to review"),
    "pending_netherlands": ("pending netherlands", "the Netherlands' jobs to review"),
    "pending_ireland": ("pending ireland", "Ireland's jobs to review"),
    "fetchreport_sources": ("fetchreport sources", "each source over all time: found, "
                            "approved, applied, answered"),
    "answers_start": ("answers start", "the common form questions to answer"),
    "autoapply_status": ("autoapply status", "the form queue and each site's dry runs"),
    "autopilot_when": ("autopilot when", "its schedule and the next run"),
    "bills_check": ("bills check", "ask each service now, and warn"),
    "stats_works": ("stats works", "what works: found to answered by source, country, verdict"),
    "spotcheck_notes": ("spotcheck notes", "your notes on the spot-checked resumes"),
    "update_new": ("update new", "monthly strategy research again"),
    "gmailtoken_m02": ("gmailtoken m02", "renew the madeshwaranm02 Gmail token"),
    "gmailtoken_mm": ("gmailtoken mm", "renew the madeshwaran.manikam Gmail token"),
}


def expand_shortcut(text: str) -> str:
    """"/screen_week" (a menu entry) as "/screen week"; any other text as it is."""
    name = parse_command(text)
    if name not in SHORTCUTS:
        return text
    rest = text.split(maxsplit=1)[1:]
    return "/" + SHORTCUTS[name][0] + (" " + rest[0] if rest else "")


def _expanded(update: dict[str, Any]) -> dict[str, Any]:
    message = update.get("message")
    text = (message or {}).get("text")
    if not isinstance(text, str) or expand_shortcut(text) == text:
        return update
    return {**update, "message": {**message, "text": expand_shortcut(text)}}


def bot_commands() -> list[dict[str, str]]:
    """The / menu Telegram shows while typing: one entry per command in HELP_TEXT, each
    followed by its fixed sub-options (SHORTCUTS)."""
    out: dict[str, str] = {name: "" for name in MENU_FIRST}
    for line in HELP_TEXT.splitlines():
        if not line.startswith("/"):  # the first line, group headings, blank lines
            continue
        head, _, description = line.partition(" - ")
        name = head.split()[0].lstrip("/")
        if not out.get(name):
            out[name] = description[:256]
    menu: dict[str, str] = {}
    for name, text in out.items():
        menu[name] = text
        for short, (full, what) in SHORTCUTS.items():
            if full.split()[0] == name:
                menu[short] = f"/{full}: {what}"[:256]
    return [{"command": name, "description": text} for name, text in menu.items()]


# Shown at once on a button tap (Telegram's small popup) while the work runs.
TAP_TOASTS = {"qa": "Here is the answer", "bp": "Moving the date...",
              "ap": "Checking the job link, then building your resume...",
              "sk": "Skipping...", "ab": "Approving, building your resume...",
              "xe": "Marking it expired...", "dm": "Using that domain...",
              "ln": "Writing the LinkedIn notes...",
              "nx": "Next job...", "pc": "Loading that country's jobs...",
              "ps": "Loading those jobs...",
              "fg": "Adding it and rebuilding...", "mk": "Adding them and rebuilding...",
              "fc": "Adding it and rebuilding...", "ct": "Finding contacts...",
              "dr": "Writing Gmail drafts...", "fx": "Finding contacts and writing drafts...",
              "fr": "Listing those jobs...", "li": "Working on that job...",
              "jl": "Reading the job page...",
              "jb": "Loading that board's jobs...", "jd": "Loading the boards...",
              "ro": "Bringing that version back...",
              "ra": "Saving the resume...", "rb": "Building the resume again...",
              "cl": "Building the resume again with Claude...",
              "rq": "Send what to change...", "ia": "Marking as applied...",
              "na": "Not applying...", "nr": "Saving the reason...",
              "gs": "Adding it to your skills...", "sc": "Screening...",
              "gt": "Updated", "gr": "Adding them and rebuilding...", "gp": "Listing them...",
              "tu": "Undoing...", "en": "Getting your first job...",
              "nj": "Getting the next job...", "sz": "Snoozing...", "dd": "Well done...",
              "fo": "Saving your approval...", "fw": "Listing the answers...",
              "lp": "Noted...", "aa": "Building your resume...",
              "dc": "Adding it to Target Companies...", "dn": "Noted...",
              "ai": "Allowing AI..."}
# Every other button: a tap always gets a sign that the bot is working (5 Oct test notes).
TAP_DEFAULT = "Working on it..."

DESK_COMMANDS = ("next", "pending", "add", "newcompanies", "report", "jd", "done", "screen",
                 "gaps", "contacts", "credits",
                 "outreach", "drafts", "answer", "answers", "autofill", "dryrun", "autoapply",
                 "fetchcontacts",
                 "alertcheck", "fetchreport", "linkedin", "today", "followups", "stats",
                 "sources", "health", "digest", "spotcheck", "screencheck", "applytoday",
                 "update", "rules",
                 "pause", "resume", "audit", "bug")

# (method, payload, http_timeout) -> decoded JSON response
Transport = Callable[[str, dict[str, Any], float], dict[str, Any]]
# Runs the sweep and returns its summary text. The argument receives progress lines.
Progress = Callable[[str], None]
Fetcher = Callable[[Progress], str]
PROGRESS_EDIT_SECONDS = 4


class TelegramError(Exception):
    """A Bot API call failed. The message never contains the bot token."""


class TelegramNetworkError(TelegramError):
    """The call did not reach Telegram or its answer was lost (SSL EOF, timeout, reset)."""


def http_transport(token: str) -> Transport:
    """Return a transport that POSTs JSON to the Bot API for the given token."""

    def call(method: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        if method == FILE_METHOD:
            return _download(token, payload["file_path"], timeout)
        if "_document" in payload:
            data, content_type = multipart(payload)
        else:
            data, content_type = json.dumps(payload).encode("utf-8"), "application/json"
        req = urllib.request.Request(
            f"{API_BASE}/bot{token}/{method}",
            data=data,
            headers={"Content-Type": content_type},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            # The Bot API returns a JSON error body; keep its description, drop the URL.
            try:
                body = json.loads(exc.read().decode("utf-8"))
                detail = body.get("description", "")
            except (ValueError, OSError):
                detail = ""
            message = f"{method} failed: HTTP {exc.code} {detail}".strip()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise TelegramNetworkError(
                f"{method} failed: {type(exc).__name__} {reason}".replace(token, "<token>")
            ) from None
        except ValueError:
            message = f"{method} failed: response was not valid JSON"
        raise TelegramError(message.replace(token, "<token>"))

    return call


def _download(token: str, file_path: str, timeout: float) -> dict[str, Any]:
    """A file you sent the bot (after getFile). The token is in the address, so it never
    reaches a log or an error message."""
    try:
        with urllib.request.urlopen(f"{API_BASE}/file/bot{token}/{file_path}",
                                    timeout=timeout) as resp:
            return {"ok": True, "result": resp.read(MAX_DOWNLOAD_BYTES + 1)}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise TelegramNetworkError(
            f"file download failed: {type(exc).__name__} {reason}".replace(token, "<token>")
        ) from None


def keyboard(buttons: list[tuple[str, str]], column: bool = False,
             copy: list[tuple[str, str]] | None = None, grid: int = 0) -> dict[str, Any]:
    """Inline buttons: one row, or one button per row (a list to pick from). No buttons: no
    row, which removes the buttons of an edited message (F26-12)."""
    keys = [{"text": label, "callback_data": data} for label, data in buttons]
    # APPLY-24: a copy button puts its text on your clipboard; nothing reaches the bot
    copies = [{"text": label, "copy_text": {"text": text}} for label, text in copy or []]
    rows = [copies[i:i + 2] for i in range(0, len(copies), 2)]
    if grid:
        rows += [keys[i:i + grid] for i in range(0, len(keys), grid)]
    else:
        rows += [[k] for k in keys] if column else ([keys] if keys else [])
    return {"inline_keyboard": rows}


def register_menu(client: TelegramClient, s: Settings) -> None:
    """The / menu Telegram suggests while you type. Set for every chat and for your chat:
    Telegram shows a chat's own menu before the default one, so an older menu set for your
    chat hid new commands (23 Oct: /connections was not suggested). Read back and logged."""
    commands = bot_commands()
    scope = {"type": "chat", "chat_id": str(s.telegram_chat_id)}
    try:
        client.set_commands(commands)
        client.set_commands(commands, scope)
        shown = {c.get("command") for c in client.get_commands(scope)}
    except TelegramError as exc:  # the menu is a convenience: never stop the bot over it
        log.warning("could not set the / menu: %s", exc)
        return
    missing = [c["command"] for c in commands if c["command"] not in shown]
    if missing:
        log.warning("/ menu: Telegram shows %d of %d commands; missing: %s",
                    len(commands) - len(missing), len(commands), ", ".join(missing))
    else:
        log.info("/ menu: %d commands set (every chat and yours)", len(commands))


def multipart(payload: dict[str, Any]) -> tuple[bytes, str]:
    """multipart/form-data body for sendDocument: the file plus the other fields."""
    boundary = uuid.uuid4().hex
    name, data = payload["_document"]
    parts: list[bytes] = []
    for key, value in payload.items():
        if key == "_document":
            continue
        text = value if isinstance(value, str) else json.dumps(value)
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n'
                     f"{text}\r\n".encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="document"; '
                 f'filename="{name}"\r\nContent-Type: application/pdf\r\n\r\n'.encode()
                 + data + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def console_transport(
    chat_id: str, stdin: TextIO, stdout: TextIO, files_dir: Path = FAKE_FILES_DIR,
) -> Transport:
    """Dummy Telegram: stdin lines become messages from chat_id, replies go to stdout.

    `tap <data>` presses a button, `reply <message number> <text>` replies to a message
    (for resume corrections) and `file <path>` sends a file from your disk (the LinkedIn
    export). Documents are saved to out/fake/. getUpdates raises EOFError when the input
    ends, which stops the bot.
    """
    next_id = 0  # update ids
    message_id = 0  # bot message numbers, shown with documents for `reply <n> <text>`
    sent: dict[int, str] = {}  # message number -> text or caption, for replies
    menus: dict[str, Any] = {}  # the / menu per scope (setMyCommands, getMyCommands)

    def call(method: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        nonlocal next_id, message_id
        if method in ("sendMessage", "sendDocument"):
            message_id += 1
            text = payload.get("text") or payload.get("caption") or ""
            sent[message_id] = text
            if method == "sendDocument":
                name, data = payload["_document"]
                files_dir.mkdir(parents=True, exist_ok=True)
                (files_dir / name).write_bytes(data)
                path = files_dir / name
                where = (path.relative_to(ROOT_DIR) if path.is_relative_to(ROOT_DIR)
                         else path).as_posix()
                print(f"bot [message {message_id}, document {where}]> {text}", file=stdout,
                      flush=True)
            elif any(ref in text for ref in ("Ref JOB-", "Ref ST-", "Ref SPOT-", "Ref DRY-")):
                # answer with `reply <n> <text>`
                print(f"bot [message {message_id}]> {text}", file=stdout, flush=True)
            else:
                print(f"bot> {text}", file=stdout, flush=True)
            rows = (payload.get("reply_markup") or {}).get("inline_keyboard") or []
            keys = [f"[{b['text']}: tap {b['callback_data']}]" if "callback_data" in b
                    else f"[{b['text']}: copies]" for row in rows for b in row]
            if keys:
                print("     " + " ".join(keys), file=stdout, flush=True)
            return {"ok": True, "result": {"message_id": message_id}}
        if method == "setMyCommands":
            menus[str(payload.get("scope"))] = payload["commands"]
            return {"ok": True, "result": True}
        if method == "getMyCommands":
            return {"ok": True, "result": menus.get(str(payload.get("scope")), [])}
        if method in ("answerCallbackQuery", "sendChatAction", "deleteMessage"):
            return {"ok": True, "result": True}
        if method == "editMessageText":
            print(f"bot (updated)> {payload['text']}", file=stdout, flush=True)
            rows = (payload.get("reply_markup") or {}).get("inline_keyboard") or []
            keys = [f"[{b['text']}: tap {b['callback_data']}]" for row in rows for b in row]
            if keys:
                print("     " + " ".join(keys), file=stdout, flush=True)
            return {"ok": True, "result": {}}
        if method == "getFile":
            return {"ok": True, "result": {"file_path": payload["file_id"]}}
        if method == FILE_METHOD:
            return {"ok": True, "result": Path(payload["file_path"]).read_bytes()}
        if method == "getUpdates":
            print("you> ", end="", file=stdout, flush=True)
            line = stdin.readline()
            if not line:
                print(file=stdout)
                raise EOFError
            if not stdin.isatty():
                # Piped input is not echoed by the terminal, so show it.
                print(line.rstrip("\n"), file=stdout, flush=True)
            next_id += 1
            text = line.rstrip("\n")
            if text.startswith("file "):
                path = text[5:].strip().strip('"')
                document = {"file_id": path, "file_name": Path(path).name}
                return {"ok": True, "result": [{"update_id": next_id, "message": {
                    "chat": {"id": chat_id}, "document": document}}]}
            if text.startswith("tap "):
                # A button press: "tap ap:<page id>".
                query = {"id": str(next_id), "from": {"id": chat_id},
                         "message": {"chat": {"id": chat_id}}, "data": text[4:].strip()}
                return {"ok": True, "result": [{"update_id": next_id, "callback_query": query}]}
            message: dict[str, Any] = {"chat": {"id": chat_id}, "text": text}
            reply = re.match(r"reply (\d+) (.+)", text, re.DOTALL)
            if reply:
                number = int(reply.group(1))
                message = {"chat": {"id": chat_id}, "text": reply.group(2),
                           "reply_to_message": {"message_id": number,
                                                "caption": sent.get(number, "")}}
            return {"ok": True, "result": [{"update_id": next_id, "message": message}]}
        return {"ok": False, "description": f"{method} is not supported by the fake"}

    return call


SEND_RETRY_SECONDS = 2  # one more try after a lost connection (16 Oct: an SSL EOF lost a reply)


class TelegramClient:
    def __init__(self, transport: Transport, sleep: Callable[[float], None] = time.sleep):
        self._transport = transport
        self._sleep = sleep

    def _call(self, method: str, payload: dict[str, Any], timeout: float = 15) -> Any:
        try:
            data = self._transport(method, payload, timeout)
        except TelegramNetworkError as exc:
            if method == "getUpdates":  # the polling loop already waits and asks again
                raise
            # 19 Nov: a retry that then works is no problem (the Error Log pinged for it); a
            # second failure is raised to the caller.
            log.info("%s, retrying in %ss", exc, SEND_RETRY_SECONDS)
            self._sleep(SEND_RETRY_SECONDS)
            data = self._transport(method, payload, timeout)
        if not data.get("ok"):
            raise TelegramError(f"{method} failed: {data.get('description', 'unknown error')}")
        return data.get("result")

    def get_updates(self, offset: int | None, timeout: int = POLL_TIMEOUT) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {
            "timeout": timeout, "allowed_updates": ["message", "callback_query"],
        }
        if offset is not None:
            payload["offset"] = offset
        return self._call("getUpdates", payload, timeout=timeout + 10) or []

    def send_message(
        self, chat_id: str, text: str, buttons: list[tuple[str, str]] | None = None,
        column: bool = False, silent: bool = False,
        copy: list[tuple[str, str]] | None = None, grid: int = 0, code: bool = False,
    ) -> int | None:
        """Send a message and return its message_id (None if Telegram did not say).
        `buttons` are (label, callback data) pairs shown in one row under the message. A text
        longer than Telegram allows goes as several messages (the buttons under the last);
        before 1 Oct long answers such as /alertcheck were cut off."""
        # F25-06 (3 Dec): only the first part of a long text started with [DEV]; each part
        # now carries the label safety.telegram_text put on the text.
        label = ENV_LABEL.match(text)
        tag = f"{label.group(1)} " if label else ""
        parts = split_text(text, MESSAGE_LIMIT - len(tag))
        parts = [parts[0], *(p if p.startswith(tag) else tag + p for p in parts[1:])]
        result: Any = None
        for i, part in enumerate(parts):
            payload: dict[str, Any] = {"chat_id": chat_id, "text": part}
            if silent:  # FEAT-05: the pinned To do now list arrives without a sound
                payload["disable_notification"] = True
            if code:  # APPLY-24: a code block is copied with one tap (offsets in UTF-16)
                payload["entities"] = [{"type": "pre", "offset": 0,
                                        "length": len(part.encode("utf-16-le")) // 2}]
            if (buttons or copy) and i == len(parts) - 1:
                payload["reply_markup"] = keyboard(buttons or [], column, copy, grid)
            result = self._call("sendMessage", payload)
        return (result or {}).get("message_id") if isinstance(result, dict) else None

    def send_document(
        self, chat_id: str, name: str, data: bytes, caption: str,
        buttons: list[tuple[str, str]] | None = None,
    ) -> int | None:
        payload: dict[str, Any] = {"chat_id": chat_id, "caption": caption[:1024],
                                   "_document": (name, data)}
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": [
                [{"text": label, "callback_data": value} for label, value in buttons]
            ]}
        result = self._call("sendDocument", payload, timeout=60)
        return (result or {}).get("message_id") if isinstance(result, dict) else None

    def download(self, file_id: str) -> bytes:
        """The bytes of a file sent to the bot (Telegram lets a bot download up to 20 MB)."""
        info = self._call("getFile", {"file_id": file_id}) or {}
        if not info.get("file_path"):
            raise TelegramError("getFile failed: Telegram gave no file path (over 20 MB?)")
        data = self._call(FILE_METHOD, {"file_path": info["file_path"]}, timeout=60)
        if not isinstance(data, bytes):
            raise TelegramError("file download failed: no file came back")
        return data

    def answer_callback(self, callback_id: str, text: str | None = None,
                        alert: bool = False) -> None:
        """The note on a tapped button; `alert`: a small window that stays until OK."""
        payload: dict[str, Any] = {"callback_query_id": callback_id}
        if text:
            payload["text"] = text
        if alert:
            payload["show_alert"] = True
        self._call("answerCallbackQuery", payload)

    def pin_message(self, chat_id: str, message_id: int) -> None:
        """Pin a message without a notification (FEAT-05, the To do now list)."""
        self._call("pinChatMessage", {"chat_id": chat_id, "message_id": message_id,
                                      "disable_notification": True})

    def unpin_message(self, chat_id: str, message_id: int) -> None:
        self._call("unpinChatMessage", {"chat_id": chat_id, "message_id": message_id})

    def delete_message(self, chat_id: str, message_id: int) -> None:
        """Delete a message (a bot may delete incoming messages in a private chat)."""
        self._call("deleteMessage", {"chat_id": chat_id, "message_id": message_id})

    def typing(self, chat_id: str) -> None:
        """Show "typing..." in the chat (Telegram clears it after about 5 seconds)."""
        self._call("sendChatAction", {"chat_id": chat_id, "action": "typing"})

    def set_commands(self, commands: list[dict[str, str]],
                     scope: dict[str, str] | None = None) -> None:
        payload: dict[str, Any] = {"commands": commands}
        if scope:
            payload["scope"] = scope
        self._call("setMyCommands", payload)

    def get_commands(self, scope: dict[str, str] | None = None) -> list[dict[str, str]]:
        result = self._call("getMyCommands", {"scope": scope} if scope else {})
        return [c for c in result or [] if isinstance(c, dict)] if isinstance(result, list) \
            else []

    def edit_message(self, chat_id: str, message_id: int, text: str,
                     buttons: list[tuple[str, str]] | None = None, column: bool = False) -> None:
        payload: dict[str, Any] = {"chat_id": chat_id, "message_id": message_id, "text": text}
        if buttons is not None:
            payload["reply_markup"] = keyboard(buttons, column)
        self._call("editMessageText", payload)


class ProgressMessage:
    """One Telegram message that shows the sweep's current step in plain words.

    It is edited at most every PROGRESS_EDIT_SECONDS so the chat is not flooded and
    Telegram rate limits are respected. A failed edit never stops the sweep.
    """

    def __init__(
        self,
        client: TelegramClient,
        chat_id: str,
        s: Settings,
        clock: Callable[[], float] = time.monotonic,
        name: str = "Job search",
        first: str = "Searching for jobs",
    ):
        self.client = client
        self.chat_id = chat_id
        self.s = s
        self.clock = clock
        self.name = name
        self.status = "Starting..."
        self.started = home_time()
        self.started_at = clock()
        self.message_id = client.send_message(
            chat_id,
            telegram_text(f"\U0001F50E {first} (started {self.started})...", s),
        )
        self.last_edit = clock()

    def _edit(self, text: str) -> None:
        if self.message_id is None:
            return
        try:
            self.client.edit_message(self.chat_id, self.message_id, telegram_text(text, self.s))
        except TelegramError as exc:
            log.warning("progress update failed: %s", exc)
        self.last_edit = self.clock()

    def update(self, status: str) -> None:
        CONTROL.check()  # a safe point: /end stops the run here
        self.status = status
        if self.clock() - self.last_edit >= PROGRESS_EDIT_SECONDS:
            self._edit(f"\U0001F50E {self.name} running (started {self.started})\n{status}")

    def elapsed(self) -> str:
        minutes = int((self.clock() - self.started_at) // 60)
        return "under a minute" if minutes < 1 else f"{minutes} min"

    def finish(self, ok: bool, note: str = "") -> None:
        """`note`: the whole result in this message (AUTO-MON-05: a quiet /runnow step)."""
        if ok and note:
            self._edit(f"\u2705 {self.name} done in {self.elapsed()}: {note}")
        elif ok:
            self._edit(f"\u2705 {self.name} done in {self.elapsed()}. Summary below.")
        else:
            self._edit(f"\u274C {self.name} stopped after {self.elapsed()}: {self.status}")

    def not_started(self) -> None:
        self._edit(f"\u26d4 {self.name} not started. The reason is below.")

    def stopped(self) -> None:
        """Stopped by /end on purpose: no ❌, the message below says the rest."""
        self._edit(f"\u23f9 {self.name} stopped by /end.")


def parse_command(text: str) -> str | None:
    """Return the command name for "/status" or "/status@MadeshDevBot args", else None."""
    if not text.startswith("/"):
        return None
    return text.split()[0][1:].split("@")[0].lower() or None


def status_text(s: Settings) -> str:
    model = s.force_model or ("DEV mix (config/dev.yaml)" if s.stage_models
                              else "from Notion Config")
    return f"{banner(s)}\nmodel={model}"


def reply_for(text: str, s: Settings, fetch: Fetcher | None = None) -> str:
    """Plain reply text (without the env prefix) for an incoming message."""
    command = parse_command(text)
    if command == "fetch":
        if fetch is None:
            return "/fetch is not available in this bot."
        try:
            return fetch(lambda line: None)
        except Exception as exc:  # report any sweep failure instead of stopping the bot
            log.exception("/fetch failed")
            return f"/fetch failed: {exc}"
    if command == "start":
        return f"Job Engine bot is running (env={s.app_env}).\n\n{HELP_TEXT}"
    if command == "status":
        return status_text(s)
    if command == "help":
        return HELP_TEXT
    if command == "end":
        return end_text()
    if command == "restart":  # F26-13 (G-06): no word about the --fake bot
        return ("/restart restarts the bot running on your PC. On Cloud Run each deploy starts "
                "the bot again.")
    if command == "bug":  # S2: needs the Error Log (Notion), which this bot does not have
        return "Not saved: a report needs Notion (the Error Log), and this bot has none."
    if command is None:
        return PLAIN_TEXT
    return unknown_text(command)


PLAIN_TEXT = ("I only understand commands for now. Send /help to see them, or /next for what "
              "to do now. A form answer? /copy shows the ones you have, and /answer <question> "
              "= <your answer> saves a new one.")  # APPLY-24: never guessed


def unknown_text(command: str) -> str:
    """F26-13 (7 Dec, Full test 1 G-07): /fetchh got only "Send /help"; the closest command
    is named when one is close."""
    import difflib

    names = [c["command"] for c in bot_commands()]
    close = difflib.get_close_matches(command.casefold(), names, n=1, cutoff=0.75)
    if close:
        return f"Unknown command /{command}. Did you mean /{close[0]}? Send /help for all."
    return f"Unknown command /{command}. Send /help to see the commands."


def handle_update(
    update: dict[str, Any], s: Settings, fetch: Fetcher | None = None
) -> tuple[str, str] | None:
    """Return (chat_id, text) to send for an update, or None to ignore it.

    Messages from any chat other than TELEGRAM_CHAT_ID are ignored.
    """
    message = _expanded(update).get("message") or {}
    chat_id = str((message.get("chat") or {}).get("id", ""))
    text = message.get("text")
    if not chat_id or text is None:
        return None
    if chat_id != str(s.telegram_chat_id):
        log.warning("Ignoring message from unknown chat %s", chat_id)
        return None
    return chat_id, telegram_text(reply_for(text, s, fetch), s)


# Commands that run for minutes or cost money. Telegram delivers a message again when the bot
# stopped before confirming it (Ctrl+C in the middle of /fetch), so one sent before this bot
# started is not run again by itself.
STALE_COMMANDS = ("fetch", "screen", "update", "autopilot", "restart", "runnow")


def _stale_command(update: dict[str, Any], started: float | None) -> str | None:
    message = update.get("message") or {}
    command = parse_command(expand_shortcut(message.get("text") or ""))
    if started is None or command not in STALE_COMMANDS:
        return None
    sent = message.get("date")  # Telegram always sets it; the terminal harness does not
    return command if sent is not None and int(sent) < int(started) else None


class WaitingTaps:
    """BOT-02 (31 Dec): the taps that wait behind a running job. The same button of the same
    message runs once, however often it is tapped meanwhile."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiting: set[tuple[Any, str]] = set()
        self._told = ""  # the running job whose first waiting tap got the window

    @staticmethod
    def _key(query: dict[str, Any]) -> tuple[Any, str]:
        return (query.get("message") or {}).get("message_id"), str(query.get("data") or "")

    def add(self, query: dict[str, Any]) -> bool:
        """False when this very button waits already."""
        with self._lock:
            key = self._key(query)
            if key in self._waiting:
                return False
            self._waiting.add(key)
            return True

    def starts(self, query: dict[str, Any]) -> None:
        with self._lock:
            self._waiting.discard(self._key(query))

    def first_for(self, job: str) -> bool:
        with self._lock:
            new, self._told = self._told != job, job
            return new


WAITING_TAPS = WaitingTaps()


def answer_tap_now(client: TelegramClient, s: Settings, update: dict[str, Any],
                   busy: bool = False) -> bool:
    """A button press is answered the moment it arrives, before it waits its turn (LOG-05,
    24 Nov: an Approve tapped while another job ran was answered minutes later and Telegram
    said "query is too old"). BOT-02 (31 Dec): the note that it waits was at the end of a line
    that is gone after a few seconds, and a Rebuild during /fetch looked dead. The first tap
    that waits for a job now gets a small window that stays until OK, the next ones the short
    note. `busy`: the bot does something without a name (it builds a resume). True when the
    tap is a second one on a button that waits already: it is not run again."""
    query = update.get("callback_query")
    if not isinstance(query, dict) or query.get("_answered"):
        return False
    if str((query.get("from") or {}).get("id", "")) != str(s.telegram_chat_id):
        return False  # handle_callback logs and ignores it
    text = TAP_TOASTS.get(str(query.get("data") or "").partition(":")[0], TAP_DEFAULT)
    job, window, again = CONTROL.running, False, False
    if job or busy:
        since = f", started {CONTROL.started}" if job and CONTROL.started else ""
        after = f"{job}{since}" if job else "what the bot does now"
        again = not WAITING_TAPS.add(query)
        text = (f"It waits already: it runs once, after {after}." if again
                else f"Waiting: this runs after {after}.")
        window = bool(job) and not again and WAITING_TAPS.first_for(after)
    query["_answered"] = True
    try:
        if window:
            client.answer_callback(str(query.get("id", "")), text, alert=True)
        else:
            client.answer_callback(str(query.get("id", "")), text)
    except TelegramError as exc:
        log.warning("answerCallbackQuery failed: %s", exc)
    return again


def end_reply(desk: Desk | None = None) -> str:
    """/end: stop the running command, and close an open /jd paste (F27-04)."""
    text = end_text()
    closed = None
    if desk is not None:
        try:
            closed = desk.close_paste()
        except Exception as exc:  # /end always answers
            log.warning("could not close the /jd paste: %s", exc)
    if closed is None:
        return text
    return closed if text == "Nothing is running." else f"{text}\n{closed}"


def end_now(client: TelegramClient, s: Settings, update: dict[str, Any],
            desk: Desk | None = None) -> bool:
    """The webhook answers /end at once, before the worker queue (where it would wait behind
    the very run it should stop). True when the update was /end from the configured chat."""
    message = update.get("message") or {}
    chat = str((message.get("chat") or {}).get("id", ""))
    if chat != str(s.telegram_chat_id) or parse_command(message.get("text") or "") != "end":
        return False
    client.send_message(chat, telegram_text(end_reply(desk), s))
    return True


def quick_job(client: TelegramClient, s: Settings, update: dict[str, Any],
              desk: Desk | None) -> Callable[[], None] | None:
    """APPLY-27 A (30 Dec): a quick word, /copy or one of its buttons, answered beside the
    running job instead of behind it ("phone" waited 14 minutes for a /fetch). None when the
    update is anything else. The answer only reads (saved answers, Config, the open job); the
    job's thread stays the only one that writes. No value is logged."""
    if desk is None:
        return None
    query = update.get("callback_query")
    if isinstance(query, dict):
        data = str(query.get("data") or "")
        if not data.startswith("qa:") or str((query.get("from") or {}).get("id", "")) != str(
                s.telegram_chat_id):
            return None

        def tapped() -> None:
            try:
                client.answer_callback(str(query.get("id", "")), TAP_TOASTS["qa"])
            except TelegramError as exc:
                log.warning("answerCallbackQuery failed: %s", exc)
            send_replies(client, s, str(s.telegram_chat_id), _guarded(
                "The quick answer", lambda: desk.quick_tap(data.removeprefix("qa:"))))

        return tapped
    message = update.get("message") or {}
    text = message.get("text") or ""
    if str((message.get("chat") or {}).get("id", "")) != str(s.telegram_chat_id) or not text:
        return None
    command = parse_command(text)
    word = quick.asked(text)
    if command != "copy" and (word is None or command is None and (
            message.get("reply_to_message") or desk.quick_waits())):
        return None  # a plain word can be the answer to a question of the bot
    answer = desk.copy_command if command == "copy" else (lambda: desk.quick_answer(*word))
    return lambda: send_replies(client, s, str(s.telegram_chat_id),
                                _guarded("The quick answer", answer))


def waiting_text(name: str, started: str = "") -> str:
    """A command that waits behind a running job (/fetch, a dry run)."""
    since = f", started {started}" if started else ""
    return f"Waiting: this runs after {name}{since} (/end stops {name})."


def waiting_now(client: TelegramClient, s: Settings, update: dict[str, Any]) -> bool:
    """BOT-01 (14 Dec, 21:41 IST): on Cloud Run /status, /mailmode, /mailqueue, /applytoday
    and /autoapply status, sent while /fetch ran, were answered 10 minutes later all together
    and nothing said they wait. The webhook now says so at once, as the bot on your PC does
    (Background.note); the command still runs after the job. True when it said so."""
    message = update.get("message") or {}
    chat = str((message.get("chat") or {}).get("id", ""))
    name = CONTROL.running
    if name is None or chat != str(s.telegram_chat_id) or not message.get("text"):
        return False
    client.send_message(chat, telegram_text(waiting_text(name, CONTROL.started), s))
    return True


class FetchGate:
    """P30 (F25-36, 5 Dec): the bot answers one update at a time, so a second /fetch waited
    in the queue and ran a whole second sweep after the first had ended; P22's "already
    running" check inside run_fetch came too late. A /fetch is now claimed when its update
    arrives (webhook and polling), and a second one is answered at once and dropped. The
    claim ends when run_fetch ends; one left by a crash counts for STALE seconds at most."""

    STALE = 3 * 3600

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._since: tuple[float, str] | None = None  # (clock, "18:47")

    def claim(self) -> str | None:
        """None when this /fetch may run (claimed now), else when the running one started."""
        with self._lock:
            now = self._clock()
            if self._since is not None and now - self._since[0] < self.STALE:
                return self._since[1]
            self._since = (now, home_time())
            return None

    def release(self) -> None:
        with self._lock:
            self._since = None


FETCH_GATE = FetchGate()


def fetch_busy_now(client: TelegramClient, s: Settings, update: dict[str, Any],
                   fetch: Fetcher | None) -> bool:
    """True when the update is a /fetch while another /fetch is running or waiting: it is
    answered here, before the queue, and not run. Without a fetcher nothing is claimed."""
    if fetch is None or not _is_fetch(update, s):
        return False
    started = FETCH_GATE.claim()
    if started is None:
        return False
    client.send_message(str(s.telegram_chat_id), telegram_text(
        f"/fetch is already running (started {started}). Its result comes here when it "
        "ends.", s))
    return True


class Restart(Exception):  # noqa: N818 (a request, not an error)
    """/restart was sent; `offset` confirms it to Telegram so it is not delivered again."""

    def __init__(self, offset: int) -> None:
        super().__init__("restart")
        self.offset = offset


def poll_once(
    client: TelegramClient,
    s: Settings,
    offset: int | None,
    fetch: Fetcher | None = None,
    desk: Desk | None = None,
    started: float | None = None,
    dispatch: Callable[[dict[str, Any]], None] | None = None,
    timeout: int = POLL_TIMEOUT,
) -> int | None:
    """Fetch one batch of updates, answer them, and return the next offset. With `started`
    (the bot's start time), /fetch, /screen and /update sent before it are not run. With
    `dispatch` (the bot's background thread) updates are handed over instead of answered
    here, except /end and /restart, which act at once. /restart raises Restart."""
    for update in client.get_updates(offset, timeout):
        offset = update["update_id"] + 1
        command = _stale_command(update, started)
        chat = str((update.get("message") or {}).get("chat", {}).get("id", ""))
        mine = chat == str(s.telegram_chat_id)
        now = parse_command((update.get("message") or {}).get("text") or "") if mine else None
        if now == "restart" and dispatch is not None:
            if command is None:
                raise Restart(offset)
            continue  # a /restart from before this start: already done
        if now == "end" and dispatch is not None:
            client.send_message(chat, telegram_text(end_reply(desk), s))
            continue
        if command and mine:
            log.info("not running /%s sent before the bot started", command)
            client.send_message(chat, telegram_text(
                f"Not running /{command}: it was sent before the bot started (maybe a run you "
                f"stopped). Send /{command} again to run it.", s))
            continue
        if dispatch is not None:
            if fetch_busy_now(client, s, update, fetch):  # P30: not queued behind
                continue
            beside = quick_job(client, s, update, desk) if CONTROL.running else None
            if beside is not None:  # APPLY-27 A: not behind the running job
                threading.Thread(target=beside, name="jobengine-quick", daemon=True).start()
                continue
            if answer_tap_now(client, s, update):  # LOG-05: before it waits its turn
                continue  # BOT-02: this button waits already
            dispatch(update)
        else:
            handle_one(client, s, update, fetch, desk)
    return offset


class Background:
    """Long polling answers each update on one background thread, so the bot keeps reading
    messages while a /fetch runs and /end can stop it. Updates that come meanwhile wait their
    turn, as before; one thread at a time keeps the bot's state single-threaded."""

    def __init__(self, handle: Callable[[dict[str, Any]], None],
                 note: Callable[[dict[str, Any], str], None] | None = None) -> None:
        self.handle, self.note = handle, note
        self.waiting: deque[dict[str, Any]] = deque()
        self.thread: threading.Thread | None = None

    def busy(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def idle(self) -> bool:
        return not self.busy() and not self.waiting

    def submit(self, update: dict[str, Any]) -> None:
        if CONTROL.running and self.note is not None and "message" in update:
            self.note(update, CONTROL.running)
        self.waiting.append(update)
        self.pump()

    def pump(self) -> None:
        """Start the next waiting update when the thread is free."""
        if self.busy() or not self.waiting:
            return
        update = self.waiting.popleft()
        self.thread = threading.Thread(target=self._run, args=(update,), name="jobengine-job",
                                       daemon=True)
        self.thread.start()

    def _run(self, update: dict[str, Any]) -> None:
        try:
            self.handle(update)
        except Exception:  # one failed update never stops the bot
            log.exception("answering an update failed")

    def join(self, timeout: float | None = None) -> None:
        if self.thread is not None:
            self.thread.join(timeout)


def handle_one(
    client: TelegramClient,
    s: Settings,
    update: dict[str, Any],
    fetch: Fetcher | None = None,
    desk: Desk | None = None,
) -> None:
    """Answer one update. Long polling and the webhook (jobengine.web) both call this, so the
    chat ID lock and every command behave the same in both modes. The Error Log gets what the
    command logged when it ends (20 Nov: only scheduled steps wrote it, and the problems of
    a /fetch were lost when the bot was stopped)."""
    from jobengine.track import run_log

    try:
        _handle_one(client, s, _expanded(update), fetch, desk)
    finally:
        run_log.flush_errors()


def _handle_one(client: TelegramClient, s: Settings, update: dict[str, Any],
                fetch: Fetcher | None, desk: Desk | None) -> None:
    _bind_notify(client, s, desk)
    if "callback_query" in update:
        handle_callback(client, s, update["callback_query"], desk)
        return
    if fetch is not None and _is_fetch(update, s):
        with Typing(client, str(s.telegram_chat_id)):  # "typing..." until the summary
            run_fetch(client, s, str(s.telegram_chat_id), fetch, desk=desk)
        return
    chat = str(s.telegram_chat_id)
    message = update.get("message") or {}
    if str((message.get("chat") or {}).get("id", "")) != chat:
        out = handle_update(update, s, fetch)  # logs and ignores other chats
        if out is not None:
            client.send_message(*out)
        return
    if message.get("document"):
        with Typing(client, chat):
            replies = _guarded("Reading the file", lambda: document_replies(
                client, message["document"], desk))
        send_replies(client, s, chat, replies)
        return
    text = message.get("text") or ""
    if parse_command(text) == "gmailtoken" or gmail_renew.looks_like_answer(text):
        gmail_token_message(client, s, message, desk)
        return
    if desk is not None and parse_command(text) == "end":  # F27-04: closes a /jd paste too
        client.send_message(chat, telegram_text(end_reply(desk), s))
        return
    if desk is not None and parse_command(text) == "autopilot":
        if text.split()[1:2] in (["when"], ["schedule"]):
            send_replies(client, s, chat, _guarded("/autopilot when", desk.autopilot_when))
        else:
            with Typing(client, chat):
                run_autopilot(client, s, chat, desk, fetch)
        return
    if desk is not None and parse_command(text) == "runnow":  # AUTO-MON-02
        with Typing(client, chat):
            run_now(client, s, chat, desk, fetch, " ".join(text.split()[1:]))
        return
    scope = _screen_scope(text) if desk is not None else None
    if desk is not None and scope is not None:
        choice = _guarded("/screen", lambda: [r for r in [desk.screen_choice(scope)] if r])
        if choice:  # more jobs wait than today's limit leaves: the buttons decide (P9-19)
            send_replies(client, s, chat, choice)
            return
        with Typing(client, chat):
            run_screen(client, s, chat, desk, scope=scope)
        return
    with Typing(client, chat), Working(client, s, chat) as working:
        replies = desk_replies(update, s, desk)
        out = None if replies is not None else handle_update(update, s, fetch)
    if replies is not None:
        working.deliver(with_next_step(text, replies))  # F26-03: into the working line
    elif out is not None:
        working.deliver_text(*out)  # already labelled by handle_update


EXPORT_TYPES = (".zip", ".csv")


def document_replies(client: TelegramClient, document: dict[str, Any],
                     desk: Desk | None) -> list[Reply]:
    """A file sent to the bot: a saved job page (.mhtml or .html) is the description of the
    /jd job; a LinkedIn export (zip or Connections.csv) updates the 🤝 LinkedIn Connections
    table; any other file is not read."""
    from jobengine.screen import saved_page

    name = str(document.get("file_name") or "file")
    if saved_page.is_saved_page(name):  # 10 Nov: a job page saved in your browser, for /jd
        if desk is None:
            return [Reply("A saved job page needs Notion (NOTION_TOKEN): not available here.")]
        if int(document.get("file_size") or 0) > MAX_DOWNLOAD_BYTES:
            return [Reply(f"{name} is over 20 MB (Telegram's limit for bots). Save it as "
                          "\"Webpage, Single File\" (Chrome, Edge) or \"Web Page, complete\" "
                          "(Firefox), or paste the text.")]
        return desk.saved_page_file(name, client.download(str(document.get("file_id") or "")))
    if not name.lower().endswith(EXPORT_TYPES):
        return [Reply(f"{name}: the bot reads a job page you saved (.mhtml or .html, for /jd) "
                      "and your LinkedIn export (the zip or Connections.csv). Other files are "
                      "not read.")]
    if desk is None:
        return [Reply("The LinkedIn export needs Notion (NOTION_TOKEN): not available here.")]
    if int(document.get("file_size") or 0) > MAX_DOWNLOAD_BYTES:
        return [Reply(f"{name} is over 20 MB (Telegram's limit for bots). Send only "
                      "Connections.csv from the zip.")]
    data = client.download(str(document.get("file_id") or ""))
    return desk.connections_file(name, data)


def gmail_token_message(client: TelegramClient, s: Settings, message: dict[str, Any],
                        desk: Desk | None) -> None:
    """/gmailtoken (status or a sign-in link) and the pasted sign-in address
    (gmail_renew.py). The pasted address holds a one-time code: it is deleted at once."""
    chat = str(s.telegram_chat_id)
    text = message.get("text") or ""
    now = datetime.now()
    try:
        config: Any = desk.deps.config() if desk is not None else {}
    except Exception:  # Notion down: the 7-day wording, the token is still saved
        log.warning("Config not read for /gmailtoken", exc_info=True)
        config = {}
    days = gmail_renew.token_days(config)
    if gmail_renew.looks_like_answer(text):
        try:
            client.delete_message(chat, int(message.get("message_id") or 0))
        except (TelegramError, ValueError) as exc:
            log.warning("could not delete the pasted sign-in address: %s", exc)
        with Typing(client, chat):
            reply = _guarded("Gmail token", lambda: [Reply(gmail_renew.finish(
                s, text, now, days=days))])
        send_replies(client, s, chat, reply)
        return
    args = text.split()[1:]
    if args:
        account = args[0].lower()
        notify = lambda answer: send_replies(client, s, chat, [Reply(answer)])  # noqa: E731
        listening = (s.app_env == "local" and account in gmail_renew.ACCOUNTS
                     and gmail_renew.listen(s, notify, days=days) is not None)
        reply = _guarded("Gmail token", lambda: [Reply(gmail_renew.start(
            s, account, now, listening))])
        if listening and not gmail_renew.PENDING:
            gmail_renew.stop()  # the link was refused (no OAuth client): nothing to wait for
    else:
        with Typing(client, chat):
            reply = _guarded("Gmail token", lambda: [Reply(gmail_renew.status(
                s, config, now.date()))])
    send_replies(client, s, chat, reply)


def send_replies(client: TelegramClient, s: Settings, chat_id: str, replies: list[Reply]) -> None:
    for reply in replies:
        if reply.document:
            name, data = reply.document
            client.send_document(chat_id, name, data, telegram_text(reply.text, s),
                                 reply.buttons or None)
        else:
            extra: dict[str, Any] = {}
            if reply.copy or reply.grid or reply.raw:  # APPLY-24
                extra = {"copy": reply.copy, "grid": reply.grid,
                         "code": reply.raw and not reply.copy}
            client.send_message(chat_id, reply.text if reply.raw else telegram_text(reply.text, s),
                                reply.buttons or None, column=reply.column, **extra)


def _bind_notify(client: TelegramClient, s: Settings, desk: Desk | None) -> None:
    if desk is not None:
        from jobengine.track import error_log

        chat = str(s.telegram_chat_id)
        desk.notify = lambda reply: send_replies(client, s, chat, [reply])
        error_log.set_notify(lambda text: send_replies(client, s, chat, [Reply(text)]))


def _guarded(name: str, action: Callable[[], list[Reply]]) -> list[Reply]:
    try:
        return action()
    except Exception as exc:  # report the failure instead of stopping the bot
        log.exception("%s failed", name)
        return [Reply(f"{name} failed: {exc}")]


def _reported(name: str, action: Callable[[], list[Reply]], desk: Desk) -> list[Reply]:
    """A command with a long report (/health, /today, /report, /digest, /dryrun): it gets its
    Run Log row, whose page holds the full report while Telegram gets the short one (S10,
    23 Nov). A failure is answered as by _guarded and recorded as Failed."""
    with _command_run(name, desk) as run:
        try:
            replies = action()
        except Stopped:  # /end (LOG-01: /dryrun)
            run.fail("stopped by /end")
            log.info("%s stopped by /end", name)
            return [Reply(f"{name} stopped by /end. Nothing was sent.")]
        except Exception as exc:  # report the failure instead of stopping the bot
            run.fail(exc)
            log.exception("%s failed", name)
            return [Reply(f"{name} failed: {exc}")]
        run.note([r for r in replies if not getattr(r, "document", None)])
        return replies


def _dry_run_command(desk: Desk, args: str) -> list[Reply]:
    """/dryrun by hand: /end stops it at its next step (LOG-01, 24 Nov)."""
    with CONTROL.job("/dryrun"):
        return desk.dryrun_command(args, stop=CONTROL.check)


# A short outage of Notion or the network (26 Oct: "HTTP 500 Unexpected error occurred" on
# a Bot State read) is tried again at the next tick; it is told only when it repeats.
PASSING_ERROR = re.compile(r"HTTP (?:429|5\d\d)\b|Timeout|Connection(?:Error| reset)|"
                           r"RemoteProtocolError", re.I)
PASSING_TRIES = 3
_passing: dict[str, int] = {}


def _scheduled(name: str, action: Callable[[], list[Reply]], desk: Desk) -> list[Reply]:
    """A scheduled step: a failure is told in Telegram and mailed to you (H3, 25 Oct). A step
    that did something gets its Run Log row (18 Nov, track/run_log.py)."""
    from jobengine.track import run_log

    with run_log.recorded(name, getattr(desk, "run_log_table", None),
                          desk.tracking_now, run_log.TICK) as run:
        try:
            replies = action()
        except Exception as exc:  # report the failure instead of stopping the bot
            run.fail(exc)
            if PASSING_ERROR.search(str(exc)):
                _passing[name] = _passing.get(name, 0) + 1
                if _passing[name] < PASSING_TRIES:
                    log.warning("%s failed (try %d, again at the next tick): %s", name,
                                _passing[name], exc)
                    return []
                _passing[name] = 0  # told now; the next one waits for PASSING_TRIES again
            log.exception("%s failed", name)
            desk.alert_failure(name, exc)
            return [Reply(f"{name} failed: {exc}")]
        _passing.pop(name, None)
        run.note(replies)
        return replies


def _quick_value(message: dict[str, Any]) -> bool:
    """The message is a quick answer (APPLY-24): it has a copy button or is a code block."""
    rows = (message.get("reply_markup") or {}).get("inline_keyboard") or []
    return any("copy_text" in b for row in rows for b in row) or any(
        e.get("type") == "pre" for e in message.get("entities") or [])


def desk_replies(update: dict[str, Any], s: Settings, desk: Desk | None) -> list[Reply] | None:
    """Replies for /pending, /jd, /done, /screen and pasted text, or None when the message
    is not for the desk (other commands, other chats, or plain text without a /jd paste)."""
    if desk is None:
        return None
    message = update.get("message") or {}
    chat_id = str((message.get("chat") or {}).get("id", ""))
    text = message.get("text")
    if text is None or chat_id != str(s.telegram_chat_id):
        return None
    command = parse_command(text)
    args = text.split(maxsplit=1)[1] if len(text.split(maxsplit=1)) > 1 else ""
    if command in next_steps.PERIODIC:  # /next lists them again a week or a month later
        _guarded("Used", lambda: desk.note_command(command) or [])
    replied = message.get("reply_to_message") or {}
    said = reports.words(text)
    if said is not None and _quick_value(replied):  # APPLY-24: a value never goes to a log
        replied = {"text": "(a quick answer; its text is not saved)"}
    if said is not None:  # S2: "wrong: ..." or /bug, saved in the Error Log with the message
        return _guarded("Report", lambda: [Reply(desk.report_problem(said, replied or None))])
    if command is None and replied:
        ref_text = replied.get("caption") or replied.get("text") or ""
        replies = _guarded("Correction", lambda: desk.correction(ref_text, text) or [])
        if replies:
            return replies
        replies = _guarded("Domain", lambda: desk.domain_answer(ref_text, text) or [])
        if replies:
            return replies
        replies = _guarded("Note", lambda: desk.strategy_note(ref_text, text) or [])
        if replies:
            return replies
        replies = _guarded("Spot check", lambda: desk.spot_note(ref_text, text) or [])
        if replies:
            return replies
        replies = _guarded("Dry run", lambda: desk.dryrun_note(ref_text, text) or [])
        if replies:
            return replies
    if command == "copy":
        return _guarded("/copy", desk.copy_command)
    if command == "bills":
        return _guarded("/bills", lambda: desk.bills_command(args))
    word = quick.asked(text)  # APPLY-24: "address", "salary poland", with or without a slash
    if word is not None and (command is not None or not desk.quick_waits()):
        return _guarded("The quick answer", lambda: desk.quick_answer(*word))
    if command == "next":
        return _guarded("/next", desk.next_command)
    if command == "pending":
        # Phase 23 3-01: a bare /pending shows today's jobs (/pending week or all for more).
        from jobengine.screen.desk import PENDING_DEFAULT

        return _guarded("/pending", lambda: desk.pending_command(
            args, PENDING_DEFAULT if not args.strip() else "all"))
    if command == "agencies":
        return _guarded("/agencies", lambda: desk.agencies_command(args))
    if command == "gaps":
        return _guarded("/gaps", desk.gaps_command)
    if command == "keywords":
        return _guarded("/keywords", desk.keywords_command)
    if command == "connections":
        return _guarded("/connections", desk.connections_command)
    if command == "contacts":
        return _guarded("/contacts", lambda: desk.contacts_command(args))
    if command == "credits":
        return _guarded("/credits", desk.credits)
    if command == "outreach":
        return _guarded("/outreach", desk.outreach_command)
    if command == "fetchreport":
        return _guarded("/fetchreport", lambda: desk.fetchreport_command(args))
    if command == "alertcheck":
        return _guarded("/alertcheck", desk.alertcheck_command)
    if command == "fetchcontacts":
        return _guarded("/fetchcontacts", desk.fetch_contacts_command)
    if command == "drafts":
        return _guarded("/drafts", lambda: desk.drafts_command(args))
    if command == "answer":
        return _guarded("/answer", lambda: desk.answer_command(args))
    if command == "answers":
        return _guarded("/answers", lambda: desk.answers_command(args))
    if command == "autofill":
        return _guarded("/autofill", desk.autofill_command)
    if command == "spotcheck":
        return _guarded("/spotcheck", lambda: desk.spot_check_command(args))
    if command == "applytoday":  # S4: the morning card now
        return _guarded("/applytoday", desk.apply_today)
    if command == "screencheck":  # S3: the weekly screening check now
        return _guarded("/screencheck", desk.screen_check)
    if command == "autoapply":
        return _guarded("/autoapply", lambda: desk.autoapply_command(args))
    if command == "dryrun":
        return _reported("/dryrun", lambda: _dry_run_command(desk, args), desk)
    if command == "applypack":
        return _guarded("/applypack", lambda: desk.applypack_command(args))
    if command == "prep":
        return _guarded("/prep", lambda: desk.prep_command(args))
    if command == "thanks":
        return _guarded("/thanks", lambda: desk.thanks_command(args))
    if command == "mailqueue":
        return _guarded("/mailqueue", desk.mailqueue_command)
    if command == "timetable":
        return _guarded("/timetable", desk.timetable_command)
    if command == "mailmode":
        return _guarded("/mailmode", lambda: desk.mailmode_command(args))
    if command == "status" and desk.track is not None:
        return _guarded("/status", lambda: [Reply(f"{status_text(s)}\n{desk.status_lines()}")])
    if command == "stats" and args.strip().lower() == "works":  # S6: what works
        return _guarded("/stats works", desk.what_works_command)
    tracking = {"today": desk.today_command, "followups": desk.followups_command,
                "stats": desk.stats_command, "sources": desk.sources_command,
                "health": desk.health_command, "digest": desk.digest_command}
    if command in ("today", "health", "digest"):  # S10: short here, full in the Run Log
        return _reported(f"/{command}", tracking[command], desk)
    if command in tracking:
        return _guarded(f"/{command}", tracking[command])
    if command == "update":
        return _guarded("/update", lambda: desk.update_command(args))
    if command == "rules":
        return _guarded("/rules", lambda: desk.rules_command(args))
    if command == "audit":
        return _guarded("/audit", lambda: desk.audit_command(args))
    if command == "pause":
        return _guarded("/pause", lambda: desk.pause_command(args))
    if command == "resume":
        return _guarded("/resume", desk.resume_command)
    if command == "add":
        return _guarded("/add", lambda: desk.add_command(args))
    if command == "newcompanies":
        return _guarded("/newcompanies", lambda: desk.newcompanies_command(args))
    if command == "report":
        return _reported("/report", desk.report_command, desk)
    if command == "jd":
        return _guarded("/jd", lambda: desk.jd(args))
    if command == "done":
        return _guarded("/done", desk.done)
    if command == "linkedin":
        return _guarded("/linkedin", desk.linkedin_command)
    if command == "screen":
        return _guarded("/screen", lambda: desk.screen_replies(args))
    if command is None:
        return _guarded("Saving the pasted text", lambda: desk.text(text) or []) or _guarded(
            "The quick answer", lambda: desk.quick_words(text) or []) or None
    return None


def handle_callback(
    client: TelegramClient, s: Settings, query: dict[str, Any], desk: Desk | None
) -> None:
    """A button press. Only presses from the configured chat are acted on."""
    sender = str((query.get("from") or {}).get("id", ""))
    if sender != str(s.telegram_chat_id):
        log.warning("Ignoring button press from unknown user %s", sender)
        return
    data = str(query.get("data") or "")
    WAITING_TAPS.starts(query)  # BOT-02: from now on a tap on this button is a new one
    if not query.get("_answered"):  # long polling and the webhook answered it on arrival
        try:
            # Answer at once so the button stops spinning, with a short note of what happens.
            client.answer_callback(str(query.get("id", "")),
                                   TAP_TOASTS.get(data.partition(":")[0], TAP_DEFAULT))
        except TelegramError as exc:
            log.warning("answerCallbackQuery failed: %s", exc)
    action, _, arg = data.partition(":")
    if action == "td" and arg and desk is not None:  # FEAT-05: Done under the To do now list
        from jobengine.track import todo_now

        todo_now.mark_done(desk.state, arg, desk.tracking_now().date())
        refresh_todo(client, s, desk, force=True)
        return
    count, _, scope = arg.partition(":")  # sc:<n>[:<today|week|all>], a /screen choice
    if action == "sc" and count.isdigit() and desk is not None:
        with Typing(client, sender):
            run_screen(client, s, sender, desk, limit=int(count), scope=scope or "all")
        return
    with Typing(client, sender), SlowWatch(client, sender, data, s=s):
        if desk is None:
            replies = [Reply("Buttons are not available in this bot.")]
        else:
            # P20: Approve resume keeps the id of the PDF in the tapped message.
            document = (query.get("message") or {}).get("document") or {}
            desk.tap_file = str(document.get("file_id") or "") or None
            try:
                replies = _guarded("Button", lambda: desk.tap(data))
            finally:
                desk.tap_file = None
    message_id = (query.get("message") or {}).get("message_id")
    if replies and replies[0].edit and message_id:
        # A picker button changes its own message (FR-1) instead of adding a new one.
        first, *replies = replies
        try:
            client.edit_message(sender, int(message_id), telegram_text(first.text, s),
                                first.buttons, column=first.column)
        except TelegramError as exc:
            log.warning("could not edit the message: %s", exc)
            replies.insert(0, first)
    send_replies(client, s, sender, replies)


def _is_fetch(update: dict[str, Any], s: Settings) -> bool:
    message = update.get("message") or {}
    chat_id = str((message.get("chat") or {}).get("id", ""))
    command = parse_command(message.get("text") or "")
    return chat_id == str(s.telegram_chat_id) and command == "fetch"


def run_fetch(
    client: TelegramClient,
    s: Settings,
    chat_id: str,
    fetch: Fetcher,
    clock: Callable[[], float] = time.monotonic,
    desk: Desk | None = None,
) -> None:
    """/fetch: reply at once, keep one progress message updated, then send the summary.
    P22: a /fetch already running says so; a running one is noted in Bot State, so a restart
    in the middle is told at the next start-up (desk.interrupted_fetch)."""
    busy = desk.fetch_started() if desk is not None else None
    if busy is not None:  # Bot State: a /fetch on another instance (P22)
        FETCH_GATE.release()  # this one claimed the gate when it arrived (P30)
        client.send_message(chat_id, telegram_text(busy.text, s))
        return
    try:
        _run_fetch(client, s, chat_id, fetch, clock, desk)
    finally:
        FETCH_GATE.release()  # P30: the next /fetch may come
        if desk is not None:
            desk.fetch_ended()


def _run_fetch(client: TelegramClient, s: Settings, chat_id: str, fetch: Fetcher,
               clock: Callable[[], float], desk: Desk | None) -> None:
    progress = ProgressMessage(client, chat_id, s, clock=clock)
    with _command_run("/fetch", desk) as run:
        try:
            with CONTROL.job("/fetch"):
                summary = fetch(progress.update)
        except Stopped:
            run.fail("stopped by /end")
            _stopped(client, s, chat_id, "/fetch", progress)
            return
        except Exception as exc:  # report any sweep failure instead of stopping the bot
            run.fail(exc)
            log.exception("/fetch failed")
            progress.finish(ok=False)
            client.send_message(chat_id, telegram_text(f"/fetch failed: {exc}", s))
            return
        blocked = summary.startswith(BLOCKED)
        if blocked:  # LOG-21 A: it said "done ... Summary below", and the Run Log said OK
            run.fail(summary.splitlines()[0])
        summary = with_report_line(summary, run, desk)
        run.note([summary.split(NEXT_STEP)[0]])
    if blocked:
        progress.not_started()
    else:
        progress.finish(ok=True)
    client.send_message(chat_id, telegram_text(summary, s))


def with_report_line(summary: str, run: Any, desk: Desk | None) -> str:
    """The short /fetch message names the Run Log row that holds the full report."""
    from jobengine.track import run_log

    if getattr(desk, "run_log_table", None) is None or not run.details:
        return summary
    line = run_log.report_line(run)
    head, sep, tail = summary.partition(NEXT_STEP)
    return f"{head}\n{line}{sep}{tail}"


@contextmanager
def _command_run(name: str, desk: Desk | None) -> Iterator[Any]:
    """A long command sent by hand (/fetch, /screen, /autopilot) gets its Run Log row like a
    scheduled step (20 Nov: your /fetch runs left no row, so a hung or stopped one could not
    be looked up). Step is the command, so it is told apart from the scheduled runs."""
    from jobengine.track import run_log

    def now() -> datetime:
        try:
            return desk.tracking_now() if desk is not None else datetime.now().astimezone()
        except Exception:  # a clock that needs Notion must not stop the command
            return datetime.now().astimezone()

    with run_log.recorded(name, getattr(desk, "run_log_table", None), now,
                          run_log.by_hand(name)) as run:
        yield run


def _stopped(client: TelegramClient, s: Settings, chat_id: str, name: str,
             progress: ProgressMessage) -> None:
    log.info("%s stopped by /end", name)
    # F26-13 (7 Dec, Full test 1 G-05): the line turned into "❌ ... stopped" (a failure
    # look) and said the same as the message below it.
    progress.status = "stopped by /end"
    progress.stopped()
    client.send_message(chat_id, telegram_text(
        f"{name} stopped by /end after {progress.elapsed()}. What was done before it stopped "
        "is kept.", s))


def _screen_scope(text: str) -> str | None:
    """/screen, /screen today, /screen week or /screen all: which jobs (6 Nov); None for
    any other /screen (a job link, batch, collect) or another command."""
    from jobengine.screen.desk import SCREEN_DEFAULT, SCREEN_SCOPES

    if parse_command(text) != "screen":
        return None
    words = text.split()[1:]
    if not words:
        return SCREEN_DEFAULT
    if len(words) == 1:
        return SCREEN_SCOPES.get(words[0].lower())
    return None


def run_screen(
    client: TelegramClient, s: Settings, chat_id: str, desk: Desk,
    clock: Callable[[], float] = time.monotonic, limit: int | None = None,
    scope: str = "today",
) -> None:
    """/screen without a job: it can take minutes, so show one progress message like /fetch.
    `limit`: a /screen choice button (that many now, over today's limit if needed).
    `scope`: today (the default), week or all (6 Nov)."""
    progress = ProgressMessage(client, chat_id, s, clock=clock, name="Screening",
                               first="Screening new jobs")
    with _command_run("/screen", desk) as run:
        try:
            with CONTROL.job("/screen"):
                replies = desk.screen_replies(scope, progress.update, limit)
        except Stopped:
            run.fail("stopped by /end")
            _stopped(client, s, chat_id, "/screen", progress)
            return
        except Exception as exc:  # report the failure instead of stopping the bot
            run.fail(exc)
            log.exception("/screen failed")
            progress.finish(ok=False)
            client.send_message(chat_id, telegram_text(f"/screen failed: {exc}", s))
            return
        run.note(replies)
    progress.finish(ok=not run.failure)
    send_replies(client, s, chat_id, with_next_step("/screen", replies))


def with_next_step(text: str, replies: list[Reply]) -> list[Reply]:
    """The replies with a "👉 Next:" line at the end of the last text answer (next_steps.py),
    unless that answer already shows what comes next (buttons or its own Next)."""
    command = parse_command(text)
    args = text.split(maxsplit=1)[1] if len(text.split(maxsplit=1)) > 1 else ""
    answer = "\n".join(r.text for r in replies)
    line = next_steps.hint(command, args, answer)
    if not line or not replies:
        return replies
    last = replies[-1]
    if last.document or last.buttons:
        return [*replies, Reply(f"\U0001F449 Next: {line}")]
    return [*replies[:-1], Reply(last.text + next_steps.NEXT + line)]


NEXT_STEP = "\n\n\U0001F449 Next:"  # the hint /fetch ends with


def autopilot_fetch(fetch: Fetcher | None) -> Fetcher | None:
    """The /fetch sweep without its "Next: /screen" hint: autopilot does the next step."""
    if fetch is None:
        return None

    def fetch_only(update: Progress) -> str:
        return fetch(update).split(NEXT_STEP)[0]

    return fetch_only


def run_autopilot(
    client: TelegramClient, s: Settings, chat_id: str, desk: Desk, fetch: Fetcher | None,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """/autopilot: one progress message, then the summary and the resumes."""
    progress = ProgressMessage(client, chat_id, s, clock=clock, name="Autopilot",
                               first="Autopilot started")
    with _command_run("/autopilot", desk) as run:
        try:
            with CONTROL.job("/autopilot"):
                replies = desk.autopilot(autopilot_fetch(fetch), progress.update)
        except Stopped:
            run.fail("stopped by /end")
            _stopped(client, s, chat_id, "/autopilot", progress)
            return
        except Exception as exc:  # report the failure instead of stopping the bot
            run.fail(exc)
            log.exception("/autopilot failed")
            progress.finish(ok=False)
            client.send_message(chat_id, telegram_text(f"/autopilot failed: {exc}", s))
            return
        run.note([r for r in replies if not getattr(r, "document", None)])
    progress.finish(ok=True)
    send_replies(client, s, chat_id, with_next_step("/autopilot", replies))


def run_now(
    client: TelegramClient, s: Settings, chat_id: str, desk: Desk, fetch: Fetcher | None,
    args: str, clock: Callable[[], float] = time.monotonic,
) -> None:
    """/runnow <step> (AUTO-MON-02): a scheduled step now, the way the schedule runs it, so
    the autopilot can be tested (by you or Claude Code) whenever there is time. Each run gets
    its Run Log row named /runnow <step>. AUTO-MON-05 (16 Dec, your ask): every step gets
    the progress message at once, edited with each stage, and stops with /end; a quiet step
    ends in that message; /runnow apply sends each form's result as soon as it is done."""
    from jobengine.screen import run_now as steps

    word = steps.step_of(args)
    if word is None:  # the menu
        send_replies(client, s, chat_id, _guarded("/runnow", lambda: desk.run_now_command(
            args)))
        return
    name = f"/runnow {word}"
    _bind_notify(client, s, desk)  # a form's result is sent as soon as it is done
    progress = ProgressMessage(client, chat_id, s, clock=clock, name=name,
                               first=f"{steps.STEPS[word][0]} started (run now)")
    with _command_run(name, desk) as run:
        try:
            # The afternoon check and the look-up take the job lock themselves and say when
            # another job runs (FETCH-45 A: the look-up stopped itself here). Every other step
            # holds it, so /end stops it and a command sent meanwhile is told it waits for
            # this one (BOT-01).
            lock = nullcontext() if word in ("check", "lookup") else CONTROL.job(name)
            with lock:
                replies = desk.run_now_command(word, autopilot_fetch(fetch),
                                               progress.update if progress else None)
        except Stopped:
            run.fail("stopped by /end")
            if progress is not None:
                _stopped(client, s, chat_id, name, progress)
            return
        except Exception as exc:  # report the failure instead of stopping the bot
            run.fail(exc)
            log.exception("%s failed", name)
            if progress is not None:
                progress.finish(ok=False)
            client.send_message(chat_id, telegram_text(f"{name} failed: {exc}", s))
            return
        run.note([r for r in replies if not getattr(r, "document", None)])
    quiet = steps.QUIET[word]
    if [getattr(r, "text", "") for r in replies[1:]] == [quiet]:  # nothing else to say
        progress.finish(ok=True, note=quiet)
        return
    progress.finish(ok=True)
    send_replies(client, s, chat_id, replies)


def autopilot_check(client: TelegramClient, s: Settings, desk: Desk | None,
                    fetch: Fetcher | None = None) -> None:
    """Long polling: carry on with an /autopilot whose half-price batch has answered, else
    start the morning's scheduled run when it is due (Config schedule.autopilot); run the
    afternoon check when it is due (Config schedule.check, screen/check.py); then send
    one queued mail whose recipient's morning has come (mail/timing.py), and ping new
    replies (track/ping.py, every tracking.reply_check_minutes)."""
    if desk is None:
        return
    _bind_notify(client, s, desk)
    # The morning check first: it is meant to come before the morning run (Autopilot C).
    replies = _scheduled("Morning check", desk.health_report_tick, desk)
    replies += _scheduled("AI cap", desk.ai_cap_tick, desk)
    replies += _scheduled("Bills", desk.bills_tick, desk)
    replies += _scheduled("Monthly update", desk.auto_update_tick, desk)
    replies += _scheduled("Autopilot",
                         lambda: desk.autopilot_scheduled(autopilot_fetch(fetch)) or [], desk)
    replies += _scheduled("Apply today", desk.apply_today_tick, desk)
    replies += _scheduled("Afternoon check",
                          lambda: desk.check_scheduled(autopilot_fetch(fetch)) or [], desk)
    replies += _scheduled("Mail queue", desk.mail_queue_tick, desk)
    replies += _scheduled("Reply check", desk.reply_ping_tick, desk)
    replies += _scheduled("Daily check", desk.tracking_tick, desk)
    replies += _scheduled("Old jobs", desk.jd_backlog_tick, desk)
    replies += _scheduled("Daily report", desk.daily_report_tick, desk)
    replies += _scheduled("Screening check", desk.screen_check_tick, desk)
    replies += _scheduled("Spot check", desk.spot_check_tick, desk)
    replies += _scheduled("Link check", desk.expired_check_tick, desk)
    replies += _scheduled("Board check", desk.board_check_tick, desk)
    replies += _scheduled("Sponsor companies", desk.sponsor_tick, desk)
    replies += _scheduled("Weekly audit", desk.weekly_audit_tick, desk)
    replies += _scheduled("Apply nudge", desk.nudge_tick, desk)
    replies += _scheduled("Auto-apply", desk.autoapply_tick, desk)
    replies += _guarded("Gmail token", lambda: [Reply(text) for text in gmail_renew.reminder(
        s, desk.state, desk.deps.config(), date.today())])
    replies += _guarded("LinkedIn connections", desk.connections_reminder)
    replies += _guarded("Leftover credits", desk.leftover_tick)
    if replies:
        send_replies(client, s, str(s.telegram_chat_id), replies)
    refresh_todo(client, s, desk)  # FEAT-05: at most every 10 minutes


def refresh_todo(client: TelegramClient, s: Settings, desk: Desk | None,
                 force: bool = False) -> None:
    """FEAT-05 (your choice, 8 Dec): an urgent message for each new urgent item, and the one
    pinned "To do now" list kept up to date (silent; unpinned when empty). Never raises."""
    from jobengine.track import todo_now

    if desk is None or desk.state is None:
        return
    try:
        now = desk.tracking_now()
        if not force and not todo_now.due(desk.state, now):
            return
        todo_now.check_tokens(desk.state, desk.s, now.date())
        found = todo_now.items(desk.state, desk.s, desk.deps.config(), now)
        _show_todo(client, s, desk.state, found, now)
    except Exception as exc:  # the list must never stop the bot
        log.warning("could not refresh the To do now list: %s", exc)


def _show_todo(client: TelegramClient, s: Settings, state: Any, found: list[Any],
               now: datetime) -> None:
    from jobengine.track import todo_now

    chat = str(s.telegram_chat_id)
    old = state.get(todo_now.KEY) or {}
    seen = set(old.get("keys") or [])
    for item in found:
        if item.urgent and item.key not in seen:
            client.send_message(chat, telegram_text(todo_now.URGENT.format(text=item.text), s))
    keys, body = [i.key for i in found], todo_now.body(found)
    message_id = old.get("message_id")
    stamp = now.isoformat(timespec="minutes")
    if not found:
        if message_id:
            try:
                client.unpin_message(chat, int(message_id))
                client.edit_message(chat, int(message_id), telegram_text(todo_now.EMPTY, s), [])
            except TelegramError as exc:
                log.info("To do now list not cleared: %s", exc)
        state.set(todo_now.KEY, {"at": stamp})
        return
    text = telegram_text(todo_now.text(found, now), s)
    buttons = todo_now.buttons(found)
    if message_id and old.get("body") == body:
        state.set(todo_now.KEY, {**old, "keys": keys, "at": stamp})
        return
    if message_id:
        try:
            client.edit_message(chat, int(message_id), text, buttons)
            state.set(todo_now.KEY, {"message_id": message_id, "keys": keys, "body": body,
                                     "at": stamp})
            return
        except TelegramError as exc:  # deleted by you, or too old to edit: a new one
            log.info("To do now list not edited, sending a new one: %s", exc)
    message_id = client.send_message(chat, text, buttons, silent=True)
    if message_id:
        try:
            client.pin_message(chat, int(message_id))
        except TelegramError as exc:
            log.warning("To do now list not pinned: %s", exc)
    state.set(todo_now.KEY, {"message_id": message_id, "keys": keys, "body": body,
                             "at": stamp})


SLOW_SECONDS = 90.0
SLOW_TEXT = ("Still working on it (over {seconds} seconds). Where it is now has been written "
             "to the bot window. If nothing comes in 5 more minutes, restart the bot and send "
             "Claude Code the bot window lines.")
# P15 / F25-26 (4 Dec): on Cloud Run there is no bot window to read or restart.
SLOW_TEXT_CLOUD = ("Still working on it (over {seconds} seconds). Where it is now is in the "
                   "logs and the Run Log. If nothing comes in 5 more minutes, send /bug.")


class SlowWatch:
    """A button still running after SLOW_SECONDS: tell the chat once and write every thread's
    stack to the log (stderr), so a hang shows where it is (6 Oct: Approve resume showed
    "typing" for minutes with nothing in the log)."""

    def __init__(self, client: TelegramClient, chat_id: str, what: str,
                 seconds: float = SLOW_SECONDS, s: Settings | None = None):
        self.client, self.chat_id, self.what, self.seconds = client, chat_id, what, seconds
        self.s = s
        self._timer: threading.Timer | None = None

    def _fire(self) -> None:
        log.warning("button %s still running after %.0f s; stacks follow", self.what,
                    self.seconds)
        try:
            faulthandler.dump_traceback(all_threads=True)
        except (RuntimeError, ValueError, OSError):  # stderr closed or not a real file
            log.exception("could not write the stacks")
        try:
            cloud = self.s is not None and self.s.app_env != "local"
            text = (SLOW_TEXT_CLOUD if cloud else SLOW_TEXT).format(seconds=int(self.seconds))
            # P15: through the labelled path like every reply ([DEV] on DEV)
            self.client.send_message(self.chat_id,
                                     telegram_text(text, self.s) if self.s else text)
        except TelegramError as exc:
            log.warning("could not send the slow note: %s", exc)

    def __enter__(self) -> SlowWatch:
        self._timer = threading.Timer(self.seconds, self._fire)
        self._timer.daemon = True
        self._timer.start()
        return self

    def __exit__(self, *exc: object) -> None:
        if self._timer is not None:
            self._timer.cancel()


class Typing:
    """Shows "typing..." until the reply is ready: Telegram clears it after about 5 seconds,
    so it is sent again every TYPING_EVERY seconds from a small background thread."""

    def __init__(self, client: TelegramClient, chat_id: str, every: float = 4.0):
        self.client, self.chat_id, self.every = client, chat_id, every
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _send(self) -> None:
        try:
            self.client.typing(self.chat_id)
        except TelegramError as exc:  # only a hint: never stop the reply over it
            log.warning("sendChatAction failed: %s", exc)

    def _loop(self) -> None:
        while not self._stop.wait(self.every):
            self._send()

    def __enter__(self) -> Typing:
        self._send()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)


WORKING_AFTER = 2.5  # seconds before a command still running says so (F26-03)
WORKING_TEXT = "⏳ Working on it..."
EDIT_MAX = 4000  # a longer answer is sent as new messages (Telegram's limit is 4096)


class Working:
    """F26-03 (7 Dec, Full test 1): /status, /health, /next, /pending, /prep, /stats,
    /digest and others answered after 8 to 20 s with nothing shown before ("typing" did not
    show in Telegram Web). A command still running after WORKING_AFTER seconds sends one
    "Working on it..." line; the answer is then edited into that line, so the chat keeps one
    message. A quick command never sends it."""

    def __init__(self, client: TelegramClient, s: Settings, chat_id: str,
                 after: float | None = None) -> None:
        self.client, self.s, self.chat_id = client, s, chat_id
        self.after = WORKING_AFTER if after is None else after
        self._lock = threading.Lock()
        self._done = False
        self._note: int | None = None
        self._timer: threading.Timer | None = None

    def _fire(self) -> None:
        with self._lock:
            if self._done:
                return
            try:
                self._note = self.client.send_message(self.chat_id,
                                                      telegram_text(WORKING_TEXT, self.s))
            except TelegramError as exc:
                log.warning("could not send the working line: %s", exc)

    def __enter__(self) -> Working:
        self._timer = threading.Timer(self.after, self._fire)
        self._timer.daemon = True
        self._timer.start()
        return self

    def __exit__(self, *exc: object) -> None:
        with self._lock:
            self._done = True
        if self._timer is not None:
            self._timer.cancel()

    def deliver_text(self, chat_id: str, text: str) -> None:
        """A text already labelled ([DEV]), e.g. /help: into the working line when sent."""
        with self._lock:
            self._done = True
            note = self._note
        if note is not None and chat_id == self.chat_id and len(text) <= EDIT_MAX:
            try:
                self.client.edit_message(chat_id, note, text)
                return
            except TelegramError as exc:
                log.info("working line not edited: %s", exc)
        self.client.send_message(chat_id, text)

    def deliver(self, replies: list[Reply]) -> None:
        """Send the answer: its first text replaces the working line, when one was sent."""
        with self._lock:
            self._done = True
            note = self._note
        if note is None or not replies:
            send_replies(self.client, self.s, self.chat_id, replies)
            return
        first, *rest = replies
        text = telegram_text(first.text, self.s)
        plain = not (first.raw or first.copy or first.grid)  # APPLY-24: sent as a new message
        if first.document is None and plain and len(text) <= EDIT_MAX:
            try:
                self.client.edit_message(self.chat_id, note, text, first.buttons or None,
                                         column=first.column)
                send_replies(self.client, self.s, self.chat_id, rest)
                return
            except TelegramError as exc:
                log.info("working line not edited: %s", exc)
        try:
            self.client.delete_message(self.chat_id, note)
        except TelegramError as exc:
            log.info("working line not deleted: %s", exc)
        send_replies(self.client, self.s, self.chat_id, replies)


def check_bot_settings(s: Settings, fake: bool = False) -> None:
    check_startup(s)
    if fake:
        return
    missing = [
        name
        for name, value in (
            ("TELEGRAM_BOT_TOKEN", s.telegram_bot_token),
            ("TELEGRAM_CHAT_ID", s.telegram_chat_id),
        )
        if not value
    ]
    if missing:
        raise SafetyError(f"missing {', '.join(missing)}")


def run(
    s: Settings,
    client: TelegramClient,
    max_polls: int | None = None,
    sleep: Callable[[float], None] = time.sleep,
    fetch: Fetcher | None = None,
    desk: Desk | None = None,
    clock: Callable[[], float] = time.monotonic,
    background: bool = False,
    restart: Callable[[], None] | None = None,
) -> None:
    """Register the / menu, announce startup, then poll forever (or max_polls times).
    Between polls, every few minutes: a waiting /autopilot batch is checked, and the morning's
    scheduled /autopilot starts when it is due. With `background` (the real bot) updates are
    answered on a background thread so /end can stop a long run; /restart stops the running
    job, then calls `restart`."""
    from jobengine.track import run_log

    register_menu(client, s)
    client.send_message(str(s.telegram_chat_id), telegram_text("Job Engine bot started.", s))
    for note in desk.interrupted_notes() if desk is not None else []:  # P1 dry run, P22 /fetch
        client.send_message(str(s.telegram_chat_id), telegram_text(note.text, s))
    offset: int | None = None
    started = time.time()
    next_check = clock()
    chat = str(s.telegram_chat_id)
    bg = None
    if background:
        bg = Background(lambda update: handle_one(client, s, update, fetch, desk),
                        lambda update, name: client.send_message(chat, telegram_text(
                            waiting_text(name, CONTROL.started), s)))
    next_flush = clock() + ERROR_FLUSH_SECONDS
    try:
        _poll_loop(client, s, offset, started, fetch, desk, clock, sleep, restart, bg,
                   max_polls, next_check, next_flush)
    finally:  # stopped (Ctrl+C, docker stop): what was logged still reaches the Error Log
        run_log.flush_errors()


def _poll_loop(client: TelegramClient, s: Settings, offset: int | None, started: float,
               fetch: Fetcher | None, desk: Desk | None, clock: Callable[[], float],
               sleep: Callable[[float], None], restart: Callable[[], None] | None,
               bg: Background | None, max_polls: int | None, next_check: float,
               next_flush: float) -> None:
    from jobengine.track import run_log

    polls = 0
    lost = 0
    while max_polls is None or polls < max_polls:
        polls += 1
        if clock() >= next_flush:  # a long command (a /fetch) writes its problems on the way
            next_flush = clock() + ERROR_FLUSH_SECONDS
            run_log.flush_errors()
        try:
            offset = poll_once(client, s, offset, fetch, desk, started=started,
                               dispatch=bg.submit if bg else None,
                               timeout=WAITING_POLL if bg and bg.waiting else POLL_TIMEOUT)
            lost = 0
            if bg is not None:
                bg.pump()
            if desk is not None and clock() >= next_check and (bg is None or bg.idle()):
                next_check = clock() + autopilot.check_seconds(desk)
                autopilot_check(client, s, desk, fetch)
        except Restart as request:
            offset = request.offset
            if _restart(client, s, bg, request.offset, restart):
                return
        except TelegramNetworkError as exc:
            # 18 Nov: one lost connection was an Error row; the next poll usually works.
            lost += 1
            if lost == POLL_LOST_WARN:
                log.warning("Telegram not reached %d times in a row: %s", lost, exc)
            else:
                log.info("%s, retrying in 5s", exc)
            sleep(5)
        except TelegramError as exc:
            log.error("%s, retrying in 5s", exc)
            sleep(5)
    while bg is not None and not bg.idle():  # max_polls reached (tests): finish the queue
        bg.join()
        bg.pump()


ERROR_FLUSH_SECONDS = 300.0  # the Error Log is written at least this often while a command runs
POLL_LOST_WARN = 12  # lost polls in a row (5 s apart at least) before it is a problem
RESTART_WAIT = 60.0  # seconds a running job gets to reach its next step before the restart
WAITING_POLL = 2  # a short poll while updates wait for the background thread


def _restart(client: TelegramClient, s: Settings, bg: Background | None, offset: int,
             restart: Callable[[], None] | None) -> bool:
    """Stop the running job, confirm /restart, then restart. False (and the bot keeps
    running) when a job is still stuck."""
    chat = str(s.telegram_chat_id)
    name = CONTROL.request_stop()
    if bg is not None:
        if name:
            client.send_message(chat, telegram_text(f"Stopping {name} first...", s))
        bg.join(RESTART_WAIT)
        if bg.busy():
            log.warning("restart: the running job did not stop in %.0fs", RESTART_WAIT)
    try:
        client.get_updates(offset, 0)  # confirm /restart so it is not delivered again
    except TelegramError as exc:
        log.warning("could not confirm /restart: %s", exc)
    stuck = (bg is not None and bg.busy()) or bool(resume_builder.STUCK_SAVES)
    if stuck:
        # A thread waiting on a file in the shared out folder cannot be stopped, and a
        # restart in this process would wait for it for ever (7 Oct).
        log.warning("restart refused: a job is still stuck (%s)",
                    ", ".join(resume_builder.STUCK_SAVES) or "a button")
        client.send_message(chat, telegram_text(STUCK_RESTART, s))
        return False
    client.send_message(chat, telegram_text("Restarting the bot...", s))
    if restart is not None:
        restart()
    return True


STUCK_RESTART = ("Cannot restart from Telegram: a job is still stuck (it waits on a file in "
                 "the out folder or on the network). In the bot window press Ctrl+C, or run "
                 "docker ps and docker stop <id>, then start the bot again. Close any PDF "
                 "from the out folder that is open in a viewer first.")


def restart_process(argv: list[str]) -> None:
    """Start the bot again in this process: fresh code, Notion settings and state. Values
    from --env-file are read when the container starts, so a changed .env needs a new
    docker run instead."""
    logging.shutdown()
    os.execv(sys.executable, [sys.executable, "-m", "jobengine.telegram_bot", *argv])


def make_fetcher(s: Settings, fake: bool, desk: Desk | None = None) -> Fetcher:
    """/fetch runs the sweep (fixtures and an in-memory Notion with --fake, real otherwise).
    It never screens by itself: the summary ends with the next step, /screen."""

    def fetch(progress: Progress) -> str:
        if fake:
            repo = desk.repo if desk is not None else None
            state = desk.state if desk is not None else None
            summary = run_sweep(s, fake_deps(s, repo=repo), fakes.FAKE_TODAY, progress=progress,
                                state=state)
        else:
            state = desk.state if desk is not None else None
            summary = run_sweep(s, real_deps(s), date.today(), progress=progress, state=state)
        from jobengine.track import run_log

        # 23 Nov, your ask: Telegram gets the short summary; the full report goes to the
        # page of this /fetch's Run Log row (and /fetchreport still lists the dropped jobs).
        run_log.details([summary.friendly_text()])
        text = summary.short_text()
        if summary.blocked or not summary.new:
            return text
        from jobengine.screen import daily

        return (f"{text}\n\n\U0001F449 Next: /screen checks the new jobs against your profile "
                f"(uses the AI, at most {daily.daily_limit(s)} jobs a day).")

    return fetch


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m jobengine.telegram_bot")
    parser.add_argument(
        "--fake", action="store_true", help="use a dummy Telegram in this terminal (no network)"
    )
    args = parser.parse_args(argv)

    from jobengine import logsetup

    logsetup.setup(logging.INFO)  # P17: JSON with a severity on Cloud Run, plain on the PC
    try:
        s = get_settings()
        if s.bot_mode == "webhook" and not args.fake:
            raise SafetyError("BOT_MODE=webhook: the bot runs inside python -m jobengine.web "
                              "(Telegram calls it); long polling is for local runs only")
        check_bot_settings(s, fake=args.fake)
        if not args.fake:  # dates by your clock, not the container's UTC (Phase 23 2-05)
            use_local_time(s)
    except (SafetyError, ValueError) as exc:
        print(f"Job Engine bot startup failed: {exc}", file=sys.stderr)
        return 1
    print(banner(s))

    if args.fake:
        s = s.model_copy(update={"telegram_chat_id": s.telegram_chat_id or FAKE_CHAT_ID})
        print("Fake Telegram: type a message and press Enter. Ctrl+D or Ctrl+C to stop.")
        client = TelegramClient(console_transport(str(s.telegram_chat_id), sys.stdin, sys.stdout))
    else:
        client = TelegramClient(http_transport(s.telegram_bot_token))

    desk = fake_desk(s, fakes.FAKE_TODAY) if args.fake else real_desk(s)
    try:
        run(s, client, fetch=make_fetcher(s, args.fake, desk), desk=desk, background=not args.fake,
            restart=lambda: restart_process(sys.argv[1:] if argv is None else argv))
    except TelegramError as exc:
        print(f"Job Engine bot stopped: {exc}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("Job Engine bot stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
