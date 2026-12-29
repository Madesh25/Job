"""AI-MIX-01 (8 Dec): DEV runs the AI mix from config/dev.yaml llm.stage_models, so the
Notion Config model rows, which prod shares, stay as they are."""

from dataclasses import replace

import httpx
import pytest

from jobengine import http
from jobengine.config_store import ConfigStore
from jobengine.llm import (
    DEEPSEEK_BALANCE_URL,
    DEFAULT_MODEL,
    LLMError,
    ModelRouter,
    Usage,
    deepseek_key_problem,
    model_for,
)
from jobengine.safety import SafetyError, check_startup
from jobengine.settings import load_settings
from jobengine.telegram_bot import status_text
from jobengine.track import runner
from jobengine.track.commands import health_checks

DEEPSEEK = "deepseek-v4-flash"
GEMINI = "gemini-3.5-flash-lite"


def dev(**environ):
    return load_settings("dev", {"ANTHROPIC_API_KEY": "a-key", "DEEPSEEK_API_KEY": "d-key",
                                 "VERTEX_API_KEY": "v-key", **environ})


class Recorder:
    def __init__(self, fail=False):
        self.calls, self.fail, self.usage = [], fail, Usage()

    def complete_json(self, stage, system, user, **kwargs):
        self.calls.append((stage, kwargs.get("model")))
        if self.fail:
            raise LLMError("DeepSeek call failed: HTTP 503")
        return {"from": kwargs.get("model")}

    def complete_json_with_search(self, stage, system, user, **kwargs):
        self.calls.append((stage, kwargs.get("model"), "search"))
        if self.fail:
            raise LLMError("call failed: HTTP 503")
        return {"from": kwargs.get("model")}, []


def test_dev_yaml_has_the_mix_and_no_forced_model():
    s = dev()
    assert s.force_model is None
    for stage in ("score", "email", "reply", "tailor", "resume", "cover", "prep", "apply"):
        assert s.stage_models[stage] == DEEPSEEK
    for stage in ("strategy", "people", "fetch"):
        assert s.stage_models[stage] == GEMINI
    assert "check" not in s.stage_models


def test_the_mix_wins_over_config_and_unmapped_stages_use_config():
    s = dev().model_copy(update={"stage_models": {"score": DEEPSEEK, "people": GEMINI}})
    config = ConfigStore.from_values({"model.score": "claude-sonnet-5",
                                      "model.people": "claude-sonnet-5",
                                      "model.reply": "claude-sonnet-5"})
    assert model_for("score", config, s) == DEEPSEEK
    assert model_for("people", config, s) == GEMINI
    assert model_for("reply", config, s) == "claude-sonnet-5"  # not in the map: Config
    assert model_for("email", ConfigStore.from_values({}), s) == DEFAULT_MODEL


def test_a_child_stage_follows_its_parent_in_the_map():
    s = dev().model_copy(update={"stage_models": {"tailor": DEEPSEEK}})
    assert model_for("cover", ConfigStore.from_values({}), s) == DEEPSEEK


def test_router_on_dev_sends_each_stage_to_its_provider():
    deepseek, gemini, claude = Recorder(), Recorder(), Recorder()
    llm = ModelRouter(dev(), ConfigStore.from_values({"model.check": "claude-haiku-4-5"}),
                      claude=claude, deepseek=deepseek, gemini=gemini)
    for stage in ("score", "cover", "apply"):
        assert llm.complete_json(stage, "s", "u") == {"from": DEEPSEEK}
    assert llm.complete_json_with_search("strategy", "s", "u")[0] == {"from": GEMINI}
    assert llm.complete_json_with_search("people", "s", "u")[0] == {"from": GEMINI}
    assert llm.model("check").startswith("claude-")  # the quick check stays on Claude
    assert deepseek.calls == [("score", DEEPSEEK), ("cover", DEEPSEEK), ("apply", DEEPSEEK)]
    assert [c[0] for c in gemini.calls] == ["strategy", "people"]
    assert claude.calls == []


def test_a_failed_deepseek_call_on_dev_falls_back_to_haiku_and_says_so():
    claude = Recorder()
    llm = ModelRouter(dev(), ConfigStore.from_values({}), claude=claude,
                      deepseek=Recorder(fail=True))
    llm.usage.calls = 1  # Recorder does not count; the line needs a call
    assert llm.complete_json("score", "s", "u") == {"from": DEFAULT_MODEL}
    assert claude.calls == [("score", DEFAULT_MODEL)]
    assert f"1 call failed, {DEFAULT_MODEL} answered" in llm.usage.line()


def test_prod_refuses_stage_models():
    check_startup(load_settings("prod", {}))
    bad = load_settings("prod", {}).model_copy(update={"stage_models": {"score": DEEPSEEK}})
    with pytest.raises(SafetyError, match="stage_models must be empty"):
        check_startup(bad)


def test_prod_never_reads_stage_models_from_yaml():
    assert load_settings("prod", {}).stage_models == {}


def test_status_says_dev_mix():
    assert status_text(dev()).endswith("model=DEV mix (config/dev.yaml)")
    assert status_text(load_settings("prod", {})).endswith("model=from Notion Config")


@pytest.fixture
def web(monkeypatch):
    seen, queue = [], []

    def handler(request):
        seen.append(request)
        return queue.pop(0)

    http.set_transport(httpx.MockTransport(handler))
    monkeypatch.setattr(http, "_sleep", lambda _s: None)
    yield seen, queue
    http.set_transport(None)


def test_deepseek_check_reads_the_free_balance(web):
    seen, queue = web
    queue.append(httpx.Response(200, json={"is_available": True, "balance_infos": []}))
    assert deepseek_key_problem(dev()) is None
    assert str(seen[0].url) == DEEPSEEK_BALANCE_URL
    assert seen[0].method == "GET"
    assert seen[0].headers["authorization"] == "Bearer d-key"


def test_deepseek_check_names_the_problem(web):
    _seen, queue = web
    queue.append(httpx.Response(200, json={"is_available": False}))
    assert "no balance" in deepseek_key_problem(dev())
    queue.append(httpx.Response(401, json={"error": {"message": "bad key"}}))
    assert "refused by DeepSeek (401)" in deepseek_key_problem(dev())
    no_key = dev().model_copy(update={"deepseek_api_key": None})
    assert deepseek_key_problem(no_key).startswith("no key")


def test_health_has_a_deepseek_line_on_dev():
    s = dev()
    d = replace(runner.fake_deps(s), deepseek_check=lambda: None,
                gemini_check=lambda: None, key_check=lambda: None)
    lines = dict(health_checks(d))
    assert lines["DeepSeek: OK"] is True
    assert any(line.startswith(f"Google AI: {GEMINI}") for line in lines)
    broke = replace(d, deepseek_check=lambda: "no balance: top up")
    assert dict(health_checks(broke))["DeepSeek: no balance: top up"] is False


def test_health_has_no_deepseek_line_without_key_or_mix():
    s = load_settings("local", {})
    d = replace(runner.fake_deps(s), deepseek_check=lambda: "should not run")
    assert not any(line.startswith("DeepSeek") for line, _ok in health_checks(d))
