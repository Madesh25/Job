"""P1 / F25-10 (4 Dec, DEV on Cloud Run): a dry run of ABN AMRO's careers page went over the
instance's 2 GiB and it restarted with no reply. Chromium starts lean, images, media and
fonts are not loaded in a dry run, Cloud Run takes the visible part only and fills one form at
a time, and a dry run the instance died in is told at the next start-up."""

from types import SimpleNamespace

from test_telegram_bot import Clock, settings

from jobengine.apply import form_bot, queue
from jobengine.apply.form_bot import Result
from jobengine.screen.desk import DRYRUN_RUNNING_KEY, fake_desk
from jobengine.sweep.fakes import FAKE_TODAY


def test_chromium_starts_lean():
    got = {}

    class Chromium:
        def launch(self, **kw):
            got.update(kw)

    form_bot._launch(SimpleNamespace(chromium=Chromium()))
    assert "--disable-dev-shm-usage" in got["args"]
    assert "--renderer-process-limit=1" in got["args"]


def test_dry_run_does_not_load_images_media_or_fonts():
    blocked, aborted, passed = [], [], []
    guard = form_bot._guard(settings(), blocked)

    def route(kind, method="GET", url="https://jobs.example.com/x"):
        return SimpleNamespace(
            request=SimpleNamespace(method=method, url=url, resource_type=kind),
            continue_=lambda: passed.append(kind), abort=lambda: aborted.append(kind))

    for kind in ("image", "media", "font", "document", "script", "stylesheet"):
        guard(route(kind))
    assert aborted == ["image", "media", "font"]
    assert passed == ["document", "script", "stylesheet"]
    assert blocked == []  # not counted as "requests the page tried to send"


def test_one_browser_on_cloud_run():
    assert queue.parallel_for(SimpleNamespace(app_env="local")) == queue.PARALLEL
    assert queue.parallel_for(SimpleNamespace(app_env="dev")) == 1
    assert queue.parallel_for(SimpleNamespace(app_env="prod")) == 1


def test_a_dry_run_the_bot_died_in_is_told_once(monkeypatch):
    d = fake_desk(settings(), FAKE_TODAY, now=Clock())
    seen = {}

    def run(s, url, values, saved, **kw):
        seen["mark"] = d.state.get(DRYRUN_RUNNING_KEY)
        return Result(url=url, stopped="captcha")

    monkeypatch.setattr(form_bot, "dry_run", run)
    d.dry_run_job("pl-clean")
    assert seen["mark"]["job"] == "Vistula Cloud, DevOps Engineer"
    assert d.interrupted_dry_run() is None  # it finished: nothing to say

    d.state.set(DRYRUN_RUNNING_KEY, {"job": "ABN AMRO, Azure DevOps Engineer",
                                     "started": "2026-12-04T10:14"})
    note = d.interrupted_dry_run()
    assert note.text.startswith("⚠️ The dry run of ABN AMRO, Azure DevOps Engineer (started "
                                "2026-12-04T10:14) stopped without a result")
    assert d.interrupted_dry_run() is None  # told once


def test_cloud_run_sends_the_screenshot_then_deletes_it(monkeypatch, tmp_path):
    s = settings().model_copy(update={"app_env": "dev"})
    d = fake_desk(settings(), FAKE_TODAY, now=Clock())
    d.s = s
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"png")

    def run(s, url, values, saved, **kw):
        return Result(url=url, screenshot=shot)

    monkeypatch.setattr(form_bot, "dry_run", run)
    replies = d.dry_run_job("pl-clean")
    assert any(r.document and r.document[1] == b"png" for r in replies)
    assert not shot.exists()
