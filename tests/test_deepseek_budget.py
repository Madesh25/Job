"""AI-MIX-03 (8 Dec): on DEV, /prep and the mail detail pick failed on deepseek-v4-flash with
"not valid JSON twice", and Haiku answered. A cut answer (finish_reason "length") is now asked
again with more room, and DeepSeek always gets at least DEEPSEEK_MIN_TOKENS."""

import json

import httpx
import pytest

from jobengine import http
from jobengine.llm import (
    DEEPSEEK_MAX_TOKENS,
    DEEPSEEK_MIN_TOKENS,
    DEEPSEEK_ROOM_FACTOR,
    DeepSeekLLM,
    LLMError,
    Usage,
)
from jobengine.mail.fill import pick_detail
from jobengine.settings import load_settings

MODEL = "deepseek-v4-flash"


def settings():
    return load_settings("prod", {"ANTHROPIC_API_KEY": "a", "DEEPSEEK_API_KEY": "d-key"})


@pytest.fixture
def web(monkeypatch):
    seen, queue = [], []

    def handler(request):
        seen.append(json.loads(request.content))
        return queue.pop(0)

    http.set_transport(httpx.MockTransport(handler))
    monkeypatch.setattr(http, "_sleep", lambda _s: None)
    yield seen, queue
    http.set_transport(None)


def answer(text, finish="stop", out=20, reasoning=None):
    usage = {"prompt_tokens": 100, "completion_tokens": out}
    if reasoning is not None:
        usage["completion_tokens_details"] = {"reasoning_tokens": reasoning}
    return httpx.Response(200, json={
        "choices": [{"message": {"content": text}, "finish_reason": finish}], "usage": usage})


def client():
    return DeepSeekLLM(settings(), Usage())


def test_a_small_budget_is_raised_to_the_minimum(web):
    seen, queue = web
    queue.append(answer('{"index": 2}'))
    assert client().complete_json("email", "pick", "phrases", model=MODEL,
                                  max_tokens=50) == {"index": 2}
    assert seen[0]["max_tokens"] == DEEPSEEK_MIN_TOKENS


def test_mail_detail_pick_cut_answer_is_asked_again_with_more_room(web):
    seen, queue = web
    queue.append(answer("", finish="length", out=1024, reasoning=1024))
    queue.append(answer('{"index": 2}'))
    llm = client()

    class Router:  # pick_detail calls complete_json(stage, system, user, max_tokens=, key=)
        def complete_json(self, stage, system, user, **kw):
            return llm.complete_json(stage, system, user, model=MODEL,
                                     max_tokens=kw["max_tokens"])

    job = type("Job", (), {"role": "DevOps Engineer", "company": "Acme"})()
    got = pick_detail(["Kubernetes platform work", "on-call for payments"], job, Router())
    assert got == "on-call for payments"
    assert [s["max_tokens"] for s in seen] == [DEEPSEEK_MIN_TOKENS, DEEPSEEK_MAX_TOKENS]
    assert seen[1]["messages"] == seen[0]["messages"]  # the same question, no cut text


def test_prep_starts_with_all_the_room_and_no_retry_instruction(web):
    """Part 2 (8 Dec retest): /prep was cut at 1,500 and again at 3,000 on DEV; AI-MIX-07
    (retest 2): the first try at 3,000 was cut every time."""
    seen, queue = web
    queue.append(answer('{"questions": [{"q": "Tell me about', finish="length", out=1500))
    queue.append(answer('{"questions": []}'))
    got = client().complete_json("prep", "rules", "job", model=MODEL, max_tokens=1500)
    assert got == {"questions": []}
    # AI-MIX-07: a long answer (1,500 or more) starts with all the room
    assert [s["max_tokens"] for s in seen] == [DEEPSEEK_MAX_TOKENS, DEEPSEEK_MAX_TOKENS]
    assert len(seen[1]["messages"]) == 2


def test_the_room_never_goes_past_the_maximum(web):
    seen, queue = web
    queue.append(answer("{", finish="length"))
    queue.append(answer('{"ok": 1}'))
    client().complete_json("resume", "r", "u", model=MODEL, max_tokens=6000)
    assert [s["max_tokens"] for s in seen] == [DEEPSEEK_MAX_TOKENS, DEEPSEEK_MAX_TOKENS]


def test_cut_twice_says_so(web):
    _seen, queue = web
    queue.append(answer("{", finish="length"))
    queue.append(answer("{", finish="length"))
    with pytest.raises(LLMError, match=r"not valid JSON twice \(cut at 8000 output tokens\)"):
        client().complete_json("prep", "r", "u", model=MODEL, max_tokens=2000)


def test_prose_still_gets_the_retry_instruction(web):
    seen, queue = web
    queue.append(answer("Sure! Here is the answer."))
    queue.append(answer('{"ok": true}'))
    assert client().complete_json("prep", "r", "u", model=MODEL) == {"ok": True}
    assert seen[1]["messages"][-1]["content"].startswith("Return only valid JSON")
    assert seen[1]["max_tokens"] == seen[0]["max_tokens"]


def test_a_short_answer_gets_twice_its_room(web):
    seen, queue = web
    queue.append(answer('{"kind": "reply"}'))
    client().complete_json("reply", "r", "u", model=MODEL, max_tokens=700)
    assert seen[0]["max_tokens"] == 700 * DEEPSEEK_ROOM_FACTOR


def test_the_log_line_shows_finish_and_reasoning(web, caplog):
    _seen, queue = web
    queue.append(answer('{"ok": true}', reasoning=12))
    with caplog.at_level("INFO"):
        client().complete_json("email", "r", "u", model=MODEL, max_tokens=50)
    assert "finish=stop reasoning_tokens=12 max_tokens=1024" in caplog.text
