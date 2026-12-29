"""P21 (F25-32 B, 5 Dec): the DEV Anthropic account ran out of credit. /health still said
"Anthropic key: OK" (its check is the free model list) and /screen failed job by job.
A "credit balance is too low" refusal is now noted in Bot State, /health names it, and
screening stops at the first one with one line."""

from datetime import date, datetime

import anthropic
import httpx
import pytest
from test_llm import CONFIG, FakeSDK, reply, settings

from jobengine import llm
from jobengine.bot_state import FakeBotState
from jobengine.llm import AnthropicLLM, LLMCreditError
from jobengine.screen.runner import fake_deps, screen_pending
from jobengine.settings import load_settings
from jobengine.track.commands import health_checks
from jobengine.track.runner import fake_deps as track_deps

CREDIT = "Your credit balance is too low to access the Anthropic API."


class NoCredit(FakeSDK):
    def create(self, **kwargs):
        request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
        raise anthropic.BadRequestError(
            "bad", response=httpx.Response(400, request=request),
            body={"type": "error", "error": {"type": "invalid_request_error",
                                             "message": CREDIT}})


@pytest.fixture
def state():
    state = FakeBotState()
    llm.set_credit_state(state)
    yield state
    llm.set_credit_state(None)


def test_a_credit_refusal_is_noted_and_the_next_good_call_clears_it(state):
    with pytest.raises(LLMCreditError, match="no Anthropic credit .HTTP 400"):
        AnthropicLLM(settings(), CONFIG, client=NoCredit([])).complete_json(
            "score", "system", "job text", key="k")
    stamp = state.get(llm.CREDIT_KEY)
    assert stamp["at"] and stamp["reason"] == f"invalid_request_error: {CREDIT}"
    assert llm.credit_problem(state).startswith("no credit since ")
    AnthropicLLM(settings(), CONFIG, client=FakeSDK([reply('{"ok": true}')])).complete_json(
        "score", "system", "job text", key="k2")
    assert llm.credit_problem(state) is None


def test_health_names_the_missing_credit():
    s = load_settings("local", {"ANTHROPIC_API_KEY": "sk-test"})
    state = FakeBotState()
    state.set(llm.CREDIT_KEY, {"at": "2026-12-04T15:20", "reason": CREDIT})
    lines = dict(health_checks(track_deps(s, state=state)))
    assert lines["Anthropic key: OK"] is True
    assert lines["Anthropic credit: no credit since 2026-12-04 15:20: add credit in Plans and "
                 "Billing (console.anthropic.com); AI screening, resumes and /update wait "
                 "until then"] is False
    assert not any(t.startswith("Anthropic credit") for t, _ in health_checks(track_deps(s)))


def test_screening_stops_at_the_first_credit_refusal_with_one_line():
    s = load_settings("local", environ={})
    deps = fake_deps(s)

    class Refused:
        calls = 0

        def complete_json(self, *args, **kwargs):
            Refused.calls += 1
            raise LLMCreditError(f"no Anthropic credit (HTTP 400 ({CREDIT}))")

    deps.llm = lambda config: Refused()
    summary = screen_pending(s, deps, date(2026, 10, 1))
    text = summary.text()
    assert Refused.calls == 1
    assert text.count("no Anthropic credit") == 1
    assert "AI screening stopped: no Anthropic credit, " in text
    assert "jobs left Unscreened. Add credit in Plans and Billing" in text
    assert "Could not screen" not in text


def test_the_note_never_stops_a_call():
    class Broken:
        def get(self, key):
            raise OSError("Notion down")

        def set(self, key, value):
            raise OSError("Notion down")

    llm.set_credit_state(Broken())
    try:
        llm.note_credit("credit balance is too low", now=lambda: datetime(2026, 12, 5))
        llm.note_credit(None)
    finally:
        llm.set_credit_state(None)
