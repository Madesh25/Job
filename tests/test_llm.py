import inspect
import logging
from types import SimpleNamespace

import pytest
from anthropic.resources.messages import Messages

from jobengine.config_store import ConfigStore
from jobengine.llm import (
    AnthropicLLM,
    FakeLLM,
    LLMError,
    model_for,
    parse_json_object,
    supports_temperature,
)
from jobengine.safety import llm_allowed
from jobengine.settings import load_settings

CONFIG = ConfigStore.from_values(
    {"model.score": "claude-sonnet-5", "model.strategy": "claude-sonnet-5 + web search"}
)


def reply(text, stop="end_turn"):
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)], stop_reason=stop,
        usage=SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=0),
    )


class FakeSDK:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []
        self.messages = self

    def create(self, **kwargs):
        # Fail like the real SDK on a keyword it does not accept.
        inspect.signature(Messages.create).bind(None, **kwargs)
        self.calls.append(kwargs)
        return self.replies.pop(0)


def settings(env="dev", **environ):
    s = load_settings(env, {"ANTHROPIC_API_KEY": "test-key", **environ})
    if env == "dev":  # AI-MIX-01: DEV runs the mix now; these tests keep a forced Haiku
        s = s.model_copy(update={"stage_models": {}, "force_model": "claude-haiku-4-5"})
    return s


def test_a_forced_haiku_wins_even_when_config_says_sonnet():
    sdk = FakeSDK([reply('{"ok": true}')])
    llm = AnthropicLLM(settings("dev"), CONFIG, client=sdk)
    assert llm.complete_json("score", "rules", "job text") == {"ok": True}
    call = sdk.calls[0]
    assert call["model"] == "claude-haiku-4-5"
    assert call["extra_body"] == {"temperature": 0}
    assert call["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert call["messages"] == [{"role": "user", "content": "job text"}]


def test_prod_uses_config_model_without_temperature_for_new_models():
    sdk = FakeSDK([reply('{"ok": 1}')])
    AnthropicLLM(settings("prod"), CONFIG, client=sdk).complete_json("strategy", "s", "u")
    assert sdk.calls[0]["model"] == "claude-sonnet-5"
    assert "extra_body" not in sdk.calls[0]
    assert model_for("score", ConfigStore.from_values({}), settings("prod")) == "claude-haiku-4-5"
    assert supports_temperature("claude-haiku-4-5")
    assert not supports_temperature("claude-opus-5")


def test_code_fences_are_stripped():
    assert parse_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_object('Here it is: {"a": [1, 2]} done') == {"a": [1, 2]}
    with pytest.raises(ValueError):
        parse_json_object("[1, 2]")


def test_invalid_json_is_retried_once_then_fails():
    sdk = FakeSDK([reply("not json"), reply('{"fixed": true}')])
    llm = AnthropicLLM(settings(), CONFIG, client=sdk)
    assert llm.complete_json("score", "s", "u") == {"fixed": True}
    retry_messages = sdk.calls[1]["messages"]
    assert retry_messages[-1]["role"] == "user"
    assert "Return only valid JSON" in retry_messages[-1]["content"]

    sdk = FakeSDK([reply("nope"), reply("still nope")])
    with pytest.raises(LLMError, match="not valid JSON twice"):
        AnthropicLLM(settings(), CONFIG, client=sdk).complete_json("score", "s", "u")


def test_refusal_and_unknown_stage():
    sdk = FakeSDK([reply("", stop="refusal")])
    with pytest.raises(LLMError, match="declined"):
        AnthropicLLM(settings(), CONFIG, client=sdk).complete_json("score", "s", "u")
    with pytest.raises(LLMError, match="unknown LLM stage"):
        AnthropicLLM(settings(), CONFIG, client=FakeSDK([])).complete_json("chat", "s", "u")


def test_missing_key_is_a_clear_error_and_dry_run_does_not_block():
    no_key = load_settings("dev", {})
    assert not llm_allowed(no_key)
    with pytest.raises(LLMError, match="ANTHROPIC_API_KEY is not set"):
        AnthropicLLM(no_key, CONFIG, client=FakeSDK([]))
    dry = settings("dev", DRY_RUN="true")
    assert dry.dry_run and llm_allowed(dry)


def test_prompts_are_never_logged(caplog):
    sdk = FakeSDK([reply('{"ok": true}')])
    with caplog.at_level(logging.DEBUG):
        AnthropicLLM(settings(), CONFIG, client=sdk).complete_json(
            "score", "SECRET RULES", "SECRET JOB TEXT"
        )
    assert "SECRET" not in caplog.text
    assert "stage=score model=claude-haiku-4-5" in caplog.text


def test_fake_llm_reads_fixtures_and_records_calls(tmp_path):
    (tmp_path / "score").mkdir()
    (tmp_path / "score" / "job1.json").write_text('{"x": 1}', encoding="utf-8")
    fake = FakeLLM(base=tmp_path)
    assert fake.complete_json("score", "s", "u", key="job1") == {"x": 1}
    assert fake.calls[0]["key"] == "job1"
    with pytest.raises(LLMError, match="no fixture"):
        fake.complete_json("score", "s", "u", key="missing")


# ---------------------------------------------------------------- web search (Module 08)


def search_reply(text, stop="end_turn"):
    blocks = [
        {"type": "server_tool_use", "id": "srv1", "name": "web_search",
         "input": {"query": "devops ats"}},
        {"type": "web_search_tool_result", "tool_use_id": "srv1", "content": [
            {"type": "web_search_result", "url": "https://a.example.com/x", "title": "A"},
            {"type": "web_search_result", "url": "https://b.example.org/y", "title": "B"}]},
        {"type": "text", "text": text, "citations": [
            {"type": "web_search_result_location", "url": "https://c.example.com/z"}]},
    ]
    return SimpleNamespace(content=blocks, stop_reason=stop, usage=SimpleNamespace(
        input_tokens=10, output_tokens=5, server_tool_use=SimpleNamespace(
            web_search_requests=1)))


def test_search_call_enables_the_tool_and_returns_the_urls():
    sdk = FakeSDK([search_reply('{"tips": []}')])
    llm = AnthropicLLM(settings("prod"), CONFIG, client=sdk)
    data, urls = llm.complete_json_with_search("strategy", "rules", "go", max_uses=3)
    assert data == {"tips": []}
    assert urls == ["https://a.example.com/x", "https://b.example.org/y",
                    "https://c.example.com/z"]
    call = sdk.calls[0]
    assert call["tools"] == [{"type": "web_search_20250305", "name": "web_search",
                              "max_uses": 3}]
    assert call["model"] == "claude-sonnet-5"


def test_search_continues_after_pause_turn():
    paused = search_reply("", stop="pause_turn")
    sdk = FakeSDK([paused, reply('{"tips": [1]}')])
    llm = AnthropicLLM(settings("dev"), CONFIG, client=sdk)
    data, urls = llm.complete_json_with_search("strategy", "rules", "go")
    assert data == {"tips": [1]} and "https://a.example.com/x" in urls
    assert sdk.calls[1]["messages"][-1]["role"] == "assistant"


def test_search_is_only_for_the_strategy_stage():
    llm = AnthropicLLM(settings("dev"), CONFIG, client=FakeSDK([]))
    with pytest.raises(LLMError, match="not allowed"):
        llm.complete_json_with_search("score", "rules", "go")
    with pytest.raises(LLMError, match="not allowed"):
        FakeLLM().complete_json_with_search("tailor", "rules", "go", key="x")


def test_complete_json_never_sends_tools():
    sdk = FakeSDK([reply('{"ok": true}')])
    AnthropicLLM(settings("dev"), CONFIG, client=sdk).complete_json("score", "r", "u")
    assert "tools" not in sdk.calls[0]


def test_refused_key_is_an_auth_error():
    import anthropic
    import httpx

    from jobengine.llm import LLMAuthError

    class Refusing(FakeSDK):
        def create(self, **kwargs):
            request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
            raise anthropic.AuthenticationError(
                "invalid x-api-key", response=httpx.Response(401, request=request), body=None)

    llm = AnthropicLLM(settings(), CONFIG, client=Refusing([]))
    with pytest.raises(LLMAuthError, match="refused ANTHROPIC_API_KEY \\(HTTP 401\\)"):
        llm.complete_json("score", "system", "job text", key="k")


def test_a_refused_call_shows_anthropics_reason_not_only_the_code(caplog):
    # 5 Oct Phase 3 P8 and D5: "LLM call failed: HTTP 400" gave no cause.
    import anthropic
    import httpx

    from jobengine.llm import LLMError

    class BadRequest(FakeSDK):
        def create(self, **kwargs):
            request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
            raise anthropic.BadRequestError(
                "bad", response=httpx.Response(400, request=request),
                body={"type": "error", "error": {"type": "invalid_request_error",
                                                 "message": "prompt is too long"}})

    llm = AnthropicLLM(settings(), CONFIG, client=BadRequest([]))
    with pytest.raises(LLMError) as raised:
        llm.complete_json("tailor", "system", "job text", key="k")
    assert str(raised.value) == ("LLM call failed: HTTP 400 (invalid_request_error: prompt is "
                                 "too long)")
    assert "prompt is too long" in caplog.text and "job text" not in caplog.text


def test_health_checks_the_anthropic_key_for_real():
    # Phase 13 B-03 (26 Oct): /health said "set" while Anthropic answered 401.
    from jobengine.llm import anthropic_key_problem
    from jobengine.settings import load_settings

    class AuthenticationError(Exception):
        pass

    class Models:
        def __init__(self, error=None):
            self.error = error

        def list(self, limit):
            if self.error:
                raise self.error

    class Client:
        def __init__(self, error=None):
            self.models = Models(error)

    s = load_settings("local", {"ANTHROPIC_API_KEY": "sk-test"})
    assert anthropic_key_problem(s, Client()) is None
    assert anthropic_key_problem(s, Client(AuthenticationError("401"))).startswith(
        "refused by Anthropic (401)")
    assert anthropic_key_problem(s, Client(TimeoutError())) == "not checked (TimeoutError)"
    assert anthropic_key_problem(load_settings("local", {})) == "missing"
