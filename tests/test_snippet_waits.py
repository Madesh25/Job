"""P6 / F25-29 and F25-30 (4 Dec, DEV): /fetch said "9 new job(s) wait for /jd" while /jd
said none did: those Adzuna jobs had a 300-character snippet, were screened on it and mostly
landed in Needs review. Your choice (Y-4 a): a snippet-only job waits for /jd. /jd also asks
once before saving a paste that looks like a snippet."""

from dataclasses import replace
from datetime import date

from jobengine.config_store import ConfigStore
from jobengine.notion_repo import FakeJobsRepo
from jobengine.screen import runner
from jobengine.screen.runner import fake_deps, screen_pending, snippet_waits, waiting_for_jd
from jobengine.settings import load_settings

TODAY = date(2026, 10, 1)
S = load_settings("local", environ={})


def config_with(**values):
    base = ConfigStore.fake()

    class Config:
        def get(self, key, default=None):
            return values.get(key, base.get(key, default))

        def __getattr__(self, name):
            return getattr(base, name)

    return Config()


def test_the_switch_defaults_to_waiting():
    assert snippet_waits(ConfigStore.from_values({})) is True
    assert snippet_waits(ConfigStore.from_values({"screening.snippet_waits": "false"})) is False
    assert snippet_waits(None) is True


def test_a_snippet_only_job_is_not_screened_and_waits():
    deps = fake_deps(S)
    deps = replace(deps, config=lambda: config_with(**{"screening.snippet_waits": "true"}))
    summary = screen_pending(S, deps, TODAY)
    got = {r.page_id: (r.verdict, r.description_kind) for r in summary.results}
    assert got["pl-snippet"] == ("Unscreened", "snippet")
    assert deps.repo.rows["pl-snippet"]["Screen verdict"] == "Unscreened"


def test_jd_lists_jobs_that_still_have_only_adzunas_link():
    repo = FakeJobsRepo([
        {"page_id": "adz", "Company": "Lufthansa Systems", "Role": "Engineer", "Board": "Adzuna",
         "Status": "New", "Screen verdict": "Unscreened",
         "URL": "https://www.adzuna.pl/details/5985679318?utm_medium=api"},
        {"page_id": "own", "Company": "Acme", "Role": "SRE", "Board": "Adzuna", "Status": "New",
         "Screen verdict": "Unscreened", "URL": "https://careers.acme.example/jobs/1"},
    ])
    from jobengine.bot_state import FakeBotState

    assert [r.page_id for r in waiting_for_jd(repo, FakeBotState())] == ["adz"]
    assert runner.snippet_only_url("https://www.adzuna.nl/details/1")
