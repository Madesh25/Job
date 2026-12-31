"""The Cloud Run app (spec section 2): Telegram webhook, scheduled tasks, health check.

Every path is protected in code (the service allows unauthenticated calls so Telegram can
reach it): the webhook by the secret token header and the chat ID lock, the task endpoints
by a Cloud Scheduler OIDC token. Updates go through the same handler as long polling.
"""

from __future__ import annotations

import logging
import sys
import threading
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse

from jobengine import telegram_bot as tb
from jobengine.bot_state import BotState, FakeBotState
from jobengine.safety import SafetyError, check_startup, telegram_text
from jobengine.screen.desk import Desk, Reply
from jobengine.settings import Settings
from jobengine.web.auth import (
    SECRET_HEADER,
    AuthError,
    Verifier,
    check_scheduler_token,
    check_telegram_secret,
    google_verifier,
)
from jobengine.web.worker import Worker

log = logging.getLogger("jobengine.web")

RECENT_KEY = "telegram.recent_updates"
RECENT_SIZE = 200
TASK_TIMEOUT = 870  # under the 900 s Cloud Run request timeout


class RecentUpdates:
    """The last 200 update_ids, in memory and in bot_state, so Telegram retries are dropped
    even after a restart."""

    def __init__(self, state: BotState, size: int = RECENT_SIZE):
        self.state = state
        self.size = size
        try:
            saved = (state.get(RECENT_KEY) or {}).get("ids") or []
        except Exception:  # a broken bot_state must not stop the webhook
            log.exception("could not read %s", RECENT_KEY)
            saved = []
        self.ids: deque[int] = deque((int(i) for i in saved), maxlen=size)

    def seen(self, update_id: int) -> bool:
        """True for a repeat; otherwise remembers the ID and returns False."""
        if update_id in self.ids:
            return True
        self.ids.append(update_id)
        try:
            self.state.set(RECENT_KEY, {"ids": list(self.ids)})
        except Exception:
            log.exception("could not store %s", RECENT_KEY)
        return False


@dataclass
class Tasks:
    """What the scheduled endpoints run. Each returns a short summary for the JSON reply."""

    daily: Callable[[], dict[str, Any]]
    digest: Callable[[], dict[str, Any]]
    sweep: Callable[[], dict[str, Any]]
    # Queued, not awaited: a run with 10 resumes can take longer than the request timeout.
    autopilot: Callable[[], dict[str, Any]] = field(default=lambda: {"ok": True})
    mail: Callable[[], dict[str, Any]] = field(default=lambda: {"ok": True})
    replies: Callable[[], dict[str, Any]] = field(default=lambda: {"ok": True})
    check: Callable[[], dict[str, Any]] = field(default=lambda: {"ok": True})
    report: Callable[[], dict[str, Any]] = field(default=lambda: {"ok": True})
    nudge: Callable[[], dict[str, Any]] = field(default=lambda: {"ok": True})
    apply: Callable[[], dict[str, Any]] = field(default=lambda: {"ok": True})
    health: Callable[[], dict[str, Any]] = field(default=lambda: {"ok": True})


def desk_tasks(s: Settings, desk: Desk, client: tb.TelegramClient,
               fetch: tb.Fetcher | None) -> Tasks:
    """The real task bodies: they run the same desk code as the Telegram commands and send
    their reports to the chat."""
    from jobengine.strategy.runner import run_strategy_reminder
    from jobengine.track.runner import run_daily

    chat = str(s.telegram_chat_id)
    from jobengine.track import error_log

    # A new kind of error found at the end of a task comes to Telegram (18 Nov).
    error_log.set_notify(lambda text: tb.send_replies(client, s, chat, [Reply(text)]))

    def send(replies: list[Reply]) -> None:
        from jobengine.track import run_log

        run_log.note(replies)  # the Run Log's summary of this task (18 Nov)
        tb.send_replies(client, s, chat, replies)

    def daily() -> dict[str, Any]:
        if desk.track is None:
            raise RuntimeError("tracking is not available (see the startup log)")
        report = run_daily(desk.track, desk.tracking_now())
        from jobengine.track import daily_report

        here = daily_report.local(desk.tracking_now(), desk.deps.config())
        send(desk.daily_check_replies(report, here.time()))  # S12: a quiet 07:30 says nothing
        send(desk.jd_backlog_tick())  # never screened jobs over 7 days old: Expired (S5)
        # The monthly /update by itself (I5): on the Friday evening before /fetch closes, so
        # the 21:30 call counts too (5 Nov); it runs once per gate period whatever calls it.
        auto = desk.auto_update_tick()
        send(auto)
        from jobengine.track import daily_report, timed

        day = daily_report.local(desk.tracking_now(), desk.deps.config()).date()
        if not timed.extras_due(desk.state, day):  # 21:30: the check only (5 Nov)
            return {"ok": report.ok, "sent": len(report.sent),
                    "replies": len(report.replies), "followups": len(report.followups),
                    "reminder": False}
        reminder = (run_strategy_reminder(desk.strategy)
                    if desk.strategy and not auto else None)
        if reminder:
            send([Reply(reminder)])
        send(desk.connections_reminder())  # the monthly LinkedIn export, when it is due
        send(desk.leftover_tick())  # credits left on the day before a provider renews
        send(desk.ai_cap_tick())  # the month's AI cap at 80% and 100% (I6)
        send(desk.sponsor_tick())  # companies from the visa sponsor lists (Saturdays)
        send(desk.weekly_audit_tick())  # a weekly audit missed on Sunday comes the next day
        return {"ok": report.ok, "sent": len(report.sent), "replies": len(report.replies),
                "followups": len(report.followups), "reminder": bool(reminder)}

    def digest() -> dict[str, Any]:
        if desk.track is None:
            raise RuntimeError("tracking is not available (see the startup log)")
        send(desk.digest_command())  # short; the full digest in its Run Log page (S10)
        send(desk.screen_check_tick())  # Sunday 19:30 India time: 10 verdicts to tick (S3)
        send(desk.spot_check_tick())  # Sunday 20:00 India time: 2 resumes to look at (H5)
        send(desk.expired_check_tick())  # the weekly link check: closed jobs Expired (I1)
        send(desk.board_check_tick())  # the weekly job board check, before the audit
        send(desk.weekly_audit_tick())  # the weekly self-audit (Sunday from 20:00)
        return {"ok": True}

    def sweep() -> dict[str, Any]:
        config = desk.deps.config()
        if (config.get("schedule.auto_fetch") or "false").strip().lower() != "true":
            return {"ok": True, "skipped": "Config schedule.auto_fetch is not true"}
        if fetch is None:
            raise RuntimeError("the sweep is not available")
        summary = fetch(lambda line: None)  # the strategy gate is checked inside the sweep
        send([Reply(summary)])
        return {"ok": True}

    def autopilot() -> dict[str, Any]:
        """The morning schedule (screen/schedule.py): start today's run when it is due, or
        carry on with a run whose half-price batch has answered."""
        try:
            replies = desk.autopilot_scheduled(tb.autopilot_fetch(fetch))
        except Exception as exc:  # queued: nobody waits for the result, so report it here
            log.exception("scheduled autopilot failed")
            send([Reply(f"Scheduled autopilot failed: {exc}")])
            desk.alert_failure("Scheduled autopilot", exc)
            return {"ok": False, "error": str(exc)}
        if replies:
            send(replies)
        return {"ok": True, "ran": bool(replies)}

    def check() -> dict[str, Any]:
        """The afternoon check (screen/check.py): /fetch and /screen when it is due."""
        try:
            replies = desk.check_scheduled(tb.autopilot_fetch(fetch))
        except Exception as exc:  # queued: nobody waits for the result, so report it here
            log.exception("afternoon check failed")
            send([Reply(f"Afternoon check failed: {exc}")])
            desk.alert_failure("Afternoon check", exc)
            return {"ok": False, "error": str(exc)}
        if replies:
            send(replies)
        return {"ok": True, "ran": bool(replies)}

    def mail() -> dict[str, Any]:
        """Send one queued mail whose recipient's morning has come (mail/timing.py)."""
        replies = desk.mail_queue_tick()
        if replies:
            send(replies)
        return {"ok": True, "sent": len(replies)}

    def replies() -> dict[str, Any]:
        """Ping new replies from contacts and employers (track/ping.py)."""
        send(desk.bills_tick())  # REMIND-01: at once when Anthropic refuses for credit
        pings = desk.reply_ping_tick()
        if pings:
            send(pings)
        return {"ok": True, "pinged": len(pings)}

    def report() -> dict[str, Any]:
        """The evening report (track/daily_report.py): Telegram and email, once a day."""
        sent = desk.daily_report_tick()
        if sent:
            send(sent)
        return {"ok": True, "sent": bool(sent)}

    def health() -> dict[str, Any]:
        """The morning check (track/health_report.py): once a day before the morning run.
        FEAT-05: the pinned To do now list is refreshed with it."""
        sent = desk.health_report_tick()
        if sent:
            send(sent)
        send(desk.bills_tick())  # REMIND-01: once a day
        tb.refresh_todo(client, s, desk, force=True)
        return {"ok": True, "sent": bool(sent)}

    def nudge() -> dict[str, Any]:
        """The apply nudge from 22:00 India time (track/nudge.py): at most 5 an evening."""
        sent = desk.nudge_tick()
        if sent:
            send(sent)
        return {"ok": True, "sent": bool(sent)}

    def apply() -> dict[str, Any]:
        """The auto-apply queue (apply/queue.py): ask about the laptop, or fill 3 forms. The
        morning Apply today card (S4, 08:30 India time) rides on these 15-minute calls."""
        send(desk.apply_today_tick())
        sent = desk.autoapply_tick()
        if sent:
            send(sent)
        tb.refresh_todo(client, s, desk, force=True)  # FEAT-05: every 15 minutes
        return {"ok": True, "sent": len(sent)}

    from jobengine.track import run_log

    def logged(name: str, body: Callable[[], dict[str, Any]]) -> Callable[[], dict[str, Any]]:
        """Each task run gets its Run Log row (18 Nov, track/run_log.py)."""
        return run_log.wrap(run_log.TASK_STEPS.get(name, name), body,
                            getattr(desk, "run_log_table", None), desk.tracking_now)

    return Tasks(daily=logged("daily", daily), digest=logged("digest", digest),
                 sweep=logged("sweep", sweep), autopilot=logged("autopilot", autopilot),
                 mail=logged("mail", mail), replies=logged("replies", replies),
                 check=logged("check", check), report=logged("report", report),
                 nudge=logged("nudge", nudge), apply=logged("apply", apply),
                 health=logged("health", health))


# FETCH-05 (11 Dec): a /fetch stopped at "Tidying old descriptions: 61 of 74" and the chat
# heard nothing until /status 10 minutes later. A /fetch runs on the worker thread after
# Telegram has its answer, so Cloud Run saw no request at all and could stop the instance as
# idle (min instances 0); the note about the lost /fetch (P22) waited for the next instance,
# which only the next message started. Now, while the worker has a job, the service asks its
# own /health once a minute, so Cloud Run sees it busy; and when Cloud Run stops the instance
# anyway (it sends SIGTERM first), the lost /fetch is told at once.
KEEP_AWAKE_SECONDS = 60


def keep_awake(worker: Worker, ping: Callable[[], Any], stop: threading.Event,
               every: float = KEEP_AWAKE_SECONDS) -> None:
    """Until `stop`: every `every` seconds, `ping` while the worker has a job."""
    while not stop.wait(every):
        if worker.busy():
            try:
                ping()
            except Exception as exc:  # the next minute tries again
                log.info("keep-awake request failed: %s", exc)


AWAKE_PATH = "/awake"  # a small web page: http.get_page reads web pages only


def self_ping(s: Settings) -> Callable[[], Any] | None:
    """A GET of the service's own /awake page (SERVICE_URL), or None without one. It goes
    through http.get_page like every request of the bot (its safety checks)."""
    if not s.service_url:
        return None
    url = s.service_url.rstrip("/") + AWAKE_PATH

    def ping() -> None:
        from jobengine import http

        http.get_page(url, s, timeout=10)

    return ping


def tell_stopping(s: Settings, client: tb.TelegramClient, desk: Desk | None,
                  worker: Worker) -> None:
    """At shutdown: a /fetch still running is told now, not at the next start-up."""
    if desk is None or not worker.busy():
        return
    try:
        note = desk.interrupted_fetch()  # clears the note: the next start-up says nothing
        if note is not None:
            client.send_message(str(s.telegram_chat_id), telegram_text(note.text, s))
    except Exception:  # never stops the shutdown
        log.warning("lost /fetch note not sent at shutdown", exc_info=True)


def create_app(
    s: Settings,
    client: tb.TelegramClient,
    desk: Desk | None,
    tasks: Tasks,
    *,
    fetch: tb.Fetcher | None = None,
    state: BotState | None = None,
    worker: Worker | None = None,
    verify: Verifier = google_verifier,
    ping: Callable[[], Any] | None = None,
) -> FastAPI:
    worker = worker or Worker()
    quick = Worker()  # APPLY-27 A: quick answers while the worker has a job; they only read
    stop = threading.Event()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if ping is not None:  # FETCH-05
            threading.Thread(target=keep_awake, args=(worker, ping, stop),
                             name="jobengine-keep-awake", daemon=True).start()
        yield
        stop.set()
        tell_stopping(s, client, desk, worker)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    recent = RecentUpdates(state or (desk.state if desk is not None else FakeBotState()))
    app.state.worker = worker
    app.state.quick = quick

    def denied(exc: AuthError) -> JSONResponse:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=exc.status)

    # Cloud Run's front end answers /healthz itself (a Google 404 page: paths ending in z
    # are reserved), so the deploy check uses /health; /healthz stays for local runs.
    @app.get("/health")
    @app.get("/healthz")
    def healthz() -> PlainTextResponse:
        return PlainTextResponse("ok")

    @app.get(AWAKE_PATH)
    def awake() -> HTMLResponse:  # FETCH-05: the keep-awake request while a job runs
        return HTMLResponse("<!doctype html><title>ok</title><p>ok</p>")

    @app.post("/telegram/webhook")
    async def webhook(request: Request) -> JSONResponse:
        try:
            check_telegram_secret(request.headers.get(SECRET_HEADER), s)
        except AuthError as exc:
            return denied(exc)
        try:
            update = await request.json()
            update_id = int(update["update_id"])
        except (ValueError, KeyError, TypeError):
            return JSONResponse({"ok": True, "ignored": "not an update"})
        if recent.seen(update_id):
            return JSONResponse({"ok": True, "duplicate": True})
        if tb.end_now(client, s, update, desk):  # /end must not wait behind what it stops
            return JSONResponse({"ok": True})
        if tb.fetch_busy_now(client, s, update, fetch):  # P30: a second /fetch, at once
            return JSONResponse({"ok": True})
        beside = tb.quick_job(client, s, update, desk) if worker.busy() else None
        if beside is not None:  # APPLY-27 A: a quick answer never waits behind a job
            quick.submit(beside)
            return JSONResponse({"ok": True})
        # LOG-05: a button before it waits its turn. BOT-02: one that waits already runs once
        if tb.answer_tap_now(client, s, update, busy=worker.busy()):
            return JSONResponse({"ok": True})
        tb.waiting_now(client, s, update)  # BOT-01: a command behind a running /fetch
        # Answer Telegram at once; the worker runs the (possibly long) handler.
        worker.submit(lambda: tb.handle_one(client, s, update, fetch, desk))
        return JSONResponse({"ok": True})

    def run_task(name: str, body: Callable[[], dict[str, Any]],
                 authorization: str | None) -> JSONResponse:
        try:
            check_scheduler_token(authorization, s, verify)
        except AuthError as exc:
            return denied(exc)
        started = datetime.now().astimezone().isoformat(timespec="seconds")
        try:
            summary = worker.call(body, timeout=TASK_TIMEOUT)
        except Exception as exc:  # Scheduler records the 500; you get a Telegram message
            log.exception("scheduled task %s failed", name)
            try:
                client.send_message(str(s.telegram_chat_id), telegram_text(
                    f"Scheduled task {name} failed: {exc}", s))
            except Exception:
                log.exception("could not report the failed task %s", name)
            if desk is not None:
                desk.alert_failure(f"Scheduled task {name}", exc)  # by email too (H3)
            return JSONResponse({"ok": False, "task": name, "error": str(exc)},
                                status_code=500)
        return JSONResponse({"task": name, "started": started, **summary})

    @app.post("/tasks/daily")
    def task_daily(request: Request) -> JSONResponse:
        return run_task("daily", tasks.daily, request.headers.get("Authorization"))

    @app.post("/tasks/digest")
    def task_digest(request: Request) -> JSONResponse:
        return run_task("digest", tasks.digest, request.headers.get("Authorization"))

    @app.post("/tasks/autopilot")
    def task_autopilot(request: Request) -> JSONResponse:
        try:
            check_scheduler_token(request.headers.get("Authorization"), s, verify)
        except AuthError as exc:
            return denied(exc)
        worker.submit(tasks.autopilot)  # answers at once; the run reports in Telegram
        return JSONResponse({"task": "autopilot", "queued": True}, status_code=202)

    @app.post("/tasks/check")
    def task_check(request: Request) -> JSONResponse:
        try:
            check_scheduler_token(request.headers.get("Authorization"), s, verify)
        except AuthError as exc:
            return denied(exc)
        worker.submit(tasks.check)  # answers at once; the run reports in Telegram
        return JSONResponse({"task": "check", "queued": True}, status_code=202)

    @app.post("/tasks/mail")
    def task_mail(request: Request) -> JSONResponse:
        return run_task("mail", tasks.mail, request.headers.get("Authorization"))

    @app.post("/tasks/replies")
    def task_replies(request: Request) -> JSONResponse:
        return run_task("replies", tasks.replies, request.headers.get("Authorization"))

    @app.post("/tasks/report")
    def task_report(request: Request) -> JSONResponse:
        return run_task("report", tasks.report, request.headers.get("Authorization"))

    @app.post("/tasks/apply")
    def task_apply(request: Request) -> JSONResponse:
        return run_task("apply", tasks.apply, request.headers.get("Authorization"))

    @app.post("/tasks/health")
    def task_health(request: Request) -> JSONResponse:
        return run_task("health", tasks.health, request.headers.get("Authorization"))

    @app.post("/tasks/nudge")
    def task_nudge(request: Request) -> JSONResponse:
        return run_task("nudge", tasks.nudge, request.headers.get("Authorization"))

    @app.post("/tasks/sweep")
    def task_sweep(request: Request) -> JSONResponse:
        return run_task("sweep", tasks.sweep, request.headers.get("Authorization"))

    return app


def check_web_settings(s: Settings) -> None:
    """Startup refuses a half-configured service (Cloud Run marks the revision failed)."""
    check_startup(s)
    missing = [name for name, value in (
        ("TELEGRAM_BOT_TOKEN", s.telegram_bot_token),
        ("TELEGRAM_CHAT_ID", s.telegram_chat_id),
        ("TELEGRAM_WEBHOOK_SECRET", s.telegram_webhook_secret),
        ("SERVICE_URL", s.service_url),
        ("SCHEDULER_SA_EMAIL", s.scheduler_sa_email),
    ) if not value]
    if missing:
        raise SafetyError(f"missing {', '.join(missing)}")


def build_app(s: Settings) -> FastAPI:
    """The real app. Exits the process on an unsafe or incomplete configuration."""
    from jobengine.screen.desk import real_desk

    try:
        check_web_settings(s)
    except (SafetyError, ValueError) as exc:
        log.error("Job Engine web startup failed: %s", exc)
        sys.exit(1)
    client = tb.TelegramClient(tb.http_transport(s.telegram_bot_token or ""))
    desk = real_desk(s)
    fetch = tb.make_fetcher(s, False, desk)
    if desk is None:
        log.error("Job Engine web startup failed: NOTION_TOKEN missing")
        sys.exit(1)
    try:  # P1 a dry run, P22 a /fetch the last instance died in is told once
        for note in desk.interrupted_notes():
            client.send_message(str(s.telegram_chat_id), telegram_text(note.text, s))
    except Exception:  # never stops the start-up
        log.warning("interrupted run note not sent", exc_info=True)
    return create_app(s, client, desk, desk_tasks(s, desk, client, fetch), fetch=fetch,
                      ping=self_ping(s))
