"""FETCH-40 part A (28 Dec, /fetch 14:47 on DEV): MORO and Qualco, known Workable boards, were
refused with HTTP 429 after the bot had tried guessed names there for 39 companies. Known
boards are read first; Workable is asked slowly, waits as long as it asks, and one 429 ends the
guessing there for the /fetch."""

from datetime import date, timedelta

import httpx
import pytest

from jobengine import http
from jobengine.bot_state import FakeBotState
from jobengine.settings import load_settings
from jobengine.sweep.models import TargetCompany
from jobengine.sweep.sources import ats

S = load_settings("dev")
TODAY = date(2026, 12, 28)
HOST = "apply.workable.com"


def company(name, url="", region=None):
    return TargetCompany(name, url, "Unknown", True, region)


KNOWN = [company("MORO", f"https://{HOST}/morotech/"), company("Qualco", f"https://{HOST}/qualco/")]
UNKNOWN = [company(f"Dune {n}") for n in ("Alpha", "Beta", "Gamma")]


def board(title="DevOps Engineer"):
    return {"name": "x", "jobs": [{"shortcode": "AB12", "title": title, "city": "Warsaw",
                                   "country": "Poland", "description": "x"}]}


class Web:
    """The job systems, with a clock that only sleeping moves."""

    def __init__(self, monkeypatch, refuse=lambda n, url: False, retry_after="20"):
        self.now, self.slept, self.asked, self.at = 1000.0, [], [], []
        self.refuse, self.retry_after = refuse, retry_after
        monkeypatch.setattr(http, "_clock", lambda: self.now)
        monkeypatch.setattr(http, "_sleep", self.sleep)
        monkeypatch.setattr(http, "POLITE_HOSTS", {HOST: 1.2})
        http.set_transport(httpx.MockTransport(self.answer))

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds

    def workable(self):
        return [u for u in self.asked if HOST in u]

    def answer(self, request):
        url = str(request.url)
        self.asked.append(url)
        if HOST in url:
            self.at.append(self.now)
            if self.refuse(len(self.workable()), url):
                headers = {"Retry-After": self.retry_after} if self.retry_after else {}
                return httpx.Response(429, headers=headers)
            if "/morotech" in url or "/qualco" in url:
                return httpx.Response(200, json=board())
        return httpx.Response(404)


@pytest.fixture(autouse=True)
def transport():
    yield
    http.set_transport(None)


def fetch(companies, state=None, today=TODAY):
    http.new_run()
    return ats.fetch(S, companies, lambda t, p: True, state=state, today=today)


def test_the_known_boards_are_read_before_any_name_is_guessed(monkeypatch):
    web = Web(monkeypatch)
    result = fetch([*UNKNOWN, *KNOWN])  # in the table the known ones come last
    assert result.read == ["MORO", "Qualco"] and not result.blocked and not result.busy
    assert all("morotech" in u or "qualco" in u for u in web.asked[:2])
    assert all(b - a >= 1.2 - 1e-9 for a, b in zip(web.at, web.at[1:], strict=False))


def test_one_refusal_ends_the_guessing_on_workable(monkeypatch):
    web = Web(monkeypatch, refuse=lambda n, url: n >= 3)
    state = FakeBotState()
    result = fetch([*UNKNOWN, *KNOWN], state)
    assert result.read == ["MORO", "Qualco"]
    assert len(web.workable()) == 3  # two boards, one guess that was refused, no more
    assert any("api.lever.co" in u and "gamma" in u for u in web.asked)  # others go on
    # "no board" is not sure without Workable's answer: checked again tomorrow, not in a week
    web.refuse = lambda n, url: False
    web.now += 100
    before = len(web.asked)
    fetch(UNKNOWN, state)
    assert len(web.asked) == before
    fetch(UNKNOWN, state, TODAY + timedelta(days=1))
    assert len(web.asked) > before


def test_a_refused_known_board_is_asked_once_more_after_the_wait(monkeypatch):
    web = Web(monkeypatch, refuse=lambda n, url: n == 1)
    result = fetch([*KNOWN])
    assert sorted(result.read) == ["MORO", "Qualco"] and not result.busy
    assert web.at[1] - web.at[0] >= 20  # Retry-After: 20, nothing was sent in between


@pytest.mark.parametrize("retry_after", ["0", "5", "-3", "", "Mon, 28 Dec 2020 10:00:00 GMT"])
def test_the_wait_is_never_shorter_than_30_seconds(monkeypatch, retry_after):
    """28 Dec: Workable refused with Retry-After 0, so the one retry came without a pause."""
    web = Web(monkeypatch, refuse=lambda n, url: n == 1, retry_after=retry_after)
    result = fetch([*KNOWN])
    assert sorted(result.read) == ["MORO", "Qualco"] and not result.busy
    assert web.at[1] - web.at[0] >= 30


def test_a_longer_wait_is_kept(monkeypatch):
    web = Web(monkeypatch, refuse=lambda n, url: n == 1, retry_after="45")
    fetch([*KNOWN])
    assert web.at[1] - web.at[0] >= 45


def test_still_refused_it_waits_for_the_next_fetch_and_is_not_called_blocked(monkeypatch):
    web = Web(monkeypatch, refuse=lambda n, url: True)
    result = fetch([*KNOWN])
    assert sorted(result.busy) == ["MORO", "Qualco"]
    assert not result.blocked and not result.read
    assert len(web.workable()) == 2  # the first, and one more try after the wait


@pytest.mark.parametrize("retry_after, requests", [("3600", 1), ("", 2), ("soon", 2)])
def test_a_long_wait_is_respected(monkeypatch, retry_after, requests):
    web = Web(monkeypatch, refuse=lambda n, url: True, retry_after=retry_after)
    result = fetch([KNOWN[0]])
    assert len(web.workable()) == requests and result.busy == ["MORO"]
    assert all(s <= http.MAX_RETRY_AFTER for s in web.slept)


def test_a_board_found_before_is_not_forgotten_on_a_refusal(monkeypatch):
    """The weekly check of a found board met a refusal: the board stays known."""
    moro = company("Morotech", "https://moro.example/careers")
    web = Web(monkeypatch)
    state = FakeBotState()
    assert fetch([moro], state).read == ["Morotech"]  # found by its name
    web.refuse = lambda n, url: True
    web.now += 1000
    week = TODAY + timedelta(days=8)
    result = fetch([*UNKNOWN, moro], state, week)
    assert result.busy == ["Morotech"] and "Morotech" not in result.not_supported
    web.refuse = lambda n, url: False
    web.now += 1000
    assert fetch([moro], state, week + timedelta(days=1)).read == ["Morotech"]


def test_other_hosts_and_the_next_fetch(monkeypatch):
    web = Web(monkeypatch, refuse=lambda n, url: n == 1, retry_after="3600")
    fetch([KNOWN[0]])
    assert http.refused_since_run(HOST) and http.polite_pause_left(HOST) > 3000
    http.new_run()
    assert not http.refused_since_run(HOST)
    with pytest.raises(http.HttpError) as refused:  # the hour Workable asked for still counts
        http.get_page(f"https://{HOST}/morotech/j/AB12/", s=S)
    assert refused.value.status == 429 and len(web.workable()) == 1
    assert http.polite_pause_left("api.lever.co") == 0


def test_the_summary_names_a_busy_board_as_not_checked():
    from test_runner import TODAY as DAY
    from test_runner import S as SWEEP

    from jobengine.sweep.models import SourceResult
    from jobengine.sweep.runner import fake_deps, run_sweep

    deps = fake_deps(SWEEP)
    deps.ats = lambda companies, keep, state=None: SourceResult(name="ats", busy=["MORO"])
    summary = run_sweep(SWEEP, deps, DAY, sources=("ats",), state=FakeBotState())
    assert "busy (HTTP 429), read at the next /fetch: MORO" in summary.friendly_text()
    assert "Blocked us" not in summary.friendly_text()
