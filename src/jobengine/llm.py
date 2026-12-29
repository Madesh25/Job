"""The only way to call an LLM. This is the only file under src/ that imports `anthropic`.

The model for a stage comes from Config `model.<stage>` and goes through
safety.resolve_model, so local and dev use llm.force_model (Gemini on the PC since 28 Oct).
Prompts are never logged (they hold the job description and profile data); only stage, model
and token counts are.

make_llm gives the bot its client: a `claude-...` model goes to Anthropic, a `gemini-...`
model to Google (Vertex AI with VERTEX_API_KEY, paid by the Google Cloud credit; else the
Gemini API with GEMINI_API_KEY), a `deepseek-...` model to DeepSeek (DEEPSEEK_API_KEY). A
call that fails there is answered by Haiku, so an outage or a wrong key never stops the bot.
DeepSeek may run every stage except the web searches (your plan C of 25 Oct: you accepted
that your resume, your name and your contacts' names then go to DeepSeek); a DeepSeek model
in a search stage is replaced by Haiku. The half-price batch exists only on Claude. No AI
gets access to Gmail, Drive or Notion: the bot's own code does that and sends the AI text
only.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from jobengine.config_store import ConfigStore
from jobengine.safety import llm_allowed, resolve_model
from jobengine.settings import ROOT_DIR, Settings

log = logging.getLogger("jobengine.llm")

STAGES = ("fetch", "score", "tailor", "email", "strategy", "resume", "cover", "prep", "reply",
          "people", "apply", "check", "look")
# A stage without its own Config row uses its parent's model: before 20 Oct resumes, cover
# letters and interview prep all used model.tailor.
STAGE_PARENT = {"resume": "tailor", "cover": "tailor", "prep": "tailor",
                # The direct job link search (sweep/job_links.py, 28 Oct) is a web search like
                # the contact search: model.fetch, else model.people.
                "fetch": "people"}
# FakeLLM fixtures of the newer stages stay in the folder they had before (reply sorting
# used the "score" stage).
FIXTURE_DIR = {**STAGE_PARENT, "reply": "score"}
DEFAULT_MODEL = "claude-haiku-4-5"
GEMINI_PREFIX = "gemini-"
DEEPSEEK_PREFIX = "deepseek-"
# The stages that may search the web (Claude's web search or Gemini with Google Search).
SEARCH_STAGES = ("strategy", "people", "fetch")
# DeepSeek has no web search: it may run every other stage (plan C, 25 Oct; before that
# only screening, 20 Oct).
# Claude only (3 Nov): the check of a filled form before Submit (apply/form_check.py) is
# never done by the model that filled it.
# APPLY-26 (29 Dec): and the look at a form's picture (apply/form_look.py).
CLAUDE_ONLY_STAGES = ("check", "look")
DEEPSEEK_STAGES = tuple(stage for stage in STAGES
                        if stage not in SEARCH_STAGES and stage not in CLAUDE_ONLY_STAGES)
# Who answers Gemini's non-search work once Config ai.gemini_cap is reached (3 Nov).
GEMINI_PAUSED_MODEL = "deepseek-v4-flash"
# Config row naming the model of the "Rebuild with Claude" button under a resume preview.
REBUILD_MODEL_KEY = "model.resume_rebuild"
FIXTURES = ROOT_DIR / "fixtures" / "llm"
RETRY_INSTRUCTION = "Return only valid JSON: a single JSON object, no prose, no code fences."
# Newer models reject sampling parameters (temperature, top_p) with a 400.
NO_SAMPLING_PREFIXES = (
    "claude-opus-4-7", "claude-opus-4-8", "claude-opus-5", "claude-sonnet-5",
    "claude-fable", "claude-mythos",
)


# US dollars per million tokens (input, output), from Anthropic's price list. Cache reads cost
# a tenth of the input price, cache writes (5 minutes) a quarter more.
PRICES_PER_MTOK = {
    "claude-haiku-4-5": (1.0, 5.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-opus-5-5": (4.0, 20.0),
    # Google's paid tier (20 Oct 2026). Thinking tokens are billed as output. 3.8 Flash costs
    # 0.75 / 3.75 until 31 Dec 2026; the price from 1 Jan 2027 is used so the total is
    # never too low.
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-3.8-flash": (1.50, 7.50),
    # DeepSeek (20 Oct 2026, cache misses; a cache hit is far cheaper, a tenth is assumed).
    "deepseek-v4-flash": (0.14, 0.28),
    "deepseek-v4.1-flash": (0.30, 1.20),
    "deepseek-v4-pro": (1.74, 3.48),
}
CACHE_READ_FACTOR = 0.1
CACHE_WRITE_FACTOR = 1.25
BATCH_FACTOR = 0.5  # the Message Batches API bills every token at half price


@dataclass
class Usage:
    """Tokens and estimated cost of the LLM calls of one run (one /screen, one resume)."""

    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cost: float = 0.0
    unpriced: set[str] = field(default_factory=set)  # models missing from PRICES_PER_MTOK
    fallbacks: int = 0  # Gemini or DeepSeek calls that failed and were answered by Haiku
    others: set[str] = field(default_factory=set)  # non-Claude models used, for the line

    def add(self, model: str, usage: Any, factor: float = 1.0) -> float:
        """Count one call; returns its estimated cost in dollars (0 when unpriced)."""
        def count(name: str) -> int:
            value = getattr(usage, name, None)
            return value if isinstance(value, int) else 0

        fresh, out = count("input_tokens"), count("output_tokens")
        read, write = count("cache_read_input_tokens"), count("cache_creation_input_tokens")
        self.calls += 1
        self.input_tokens += fresh + read + write
        self.output_tokens += out
        self.cache_read += read
        price = PRICES_PER_MTOK.get(model)
        if price is None:
            self.unpriced.add(model)
            return 0.0
        per_in, per_out = price[0] / 1e6, price[1] / 1e6
        cost = factor * (fresh * per_in + read * per_in * CACHE_READ_FACTOR
                         + write * per_in * CACHE_WRITE_FACTOR + out * per_out)
        self.cost += cost
        return cost

    def line(self) -> str | None:
        """"AI used: 3 calls, 5,210 tokens in, 1,340 out, about $0.0120", or None when no
        call was made."""
        if not self.calls:
            return None
        text = (f"AI used: {self.calls} call{'s' if self.calls != 1 else ''}, "
                f"{self.input_tokens:,} tokens in, {self.output_tokens:,} out, "
                f"about ${self.cost:.4f}")
        if self.others:
            text += f" with {', '.join(sorted(self.others))}"
        if self.unpriced:
            text += f" (no price for {', '.join(sorted(self.unpriced))})"
        if self.fallbacks:
            text += (f"; {self.fallbacks} call{'s' if self.fallbacks != 1 else ''} failed, "
                     f"{DEFAULT_MODEL} answered")
        return text


WEB_SEARCH_DOLLARS = 0.01  # $10 per 1,000 web searches, billed on top of the tokens

# Where every call's estimated cost goes (the month's running total in Bot State, see
# track/costs.py): (stage, dollars, provider). Set once by the bot; None in tests and scripts.
CLAUDE, GEMINI, DEEPSEEK = "claude", "gemini", "deepseek"
CostSink = Callable[..., None]  # (stage, dollars, provider[, searches])
_cost_sink: CostSink | None = None


def set_cost_sink(sink: CostSink | None) -> None:
    global _cost_sink
    _cost_sink = sink


def record_cost(stage: str, dollars: float, provider: str = CLAUDE, searches: int = 0) -> None:
    """`searches`: Google searches of a Gemini call. The month's total adds their price only
    past the free ones (track/costs.py), so the call's own dollars leave them out."""
    if _cost_sink is None or (dollars <= 0 and searches <= 0):
        return
    try:
        if searches > 0:
            _cost_sink(stage, dollars, provider, searches)
        else:
            _cost_sink(stage, dollars, provider)
    except Exception:  # the cost total is a report: never fail a call over it
        log.exception("could not record the LLM cost")


# Gemini or DeepSeek calls that failed and went to Claude (27 Oct): kept in memory until the
# bot's AI watch takes them (Desk.ai_cap_tick), which tells you when they pile up.
_fallback_lock = threading.Lock()
_fallbacks: list[tuple[datetime, str, str, str]] = []  # (when, stage, model, error)
MAX_FALLBACKS = 200


def note_fallback(stage: str, model: str, error: str) -> None:
    with _fallback_lock:
        _fallbacks.append((datetime.now(), stage, model, " ".join(str(error).split())[:200]))
        del _fallbacks[:-MAX_FALLBACKS]


def take_fallbacks() -> list[tuple[datetime, str, str, str]]:
    with _fallback_lock:
        out = list(_fallbacks)
        _fallbacks.clear()
        return out


# The monthly caps (track/cost_guard.py): (stage, config, provider) -> why the call may not
# run, or None. provider is "claude" just before a Claude call, "gemini" before a Gemini call
# (Config ai.gemini_cap, 3 Nov), "any" before any call. Set
# once by the bot; None in tests and scripts.
CostGuard = Callable[[str, Any, str], "str | None"]
_cost_guard: CostGuard | None = None


def set_cost_guard(guard: CostGuard | None) -> None:
    global _cost_guard
    _cost_guard = guard


# The credit balancer (track/balancer.py, 3 Nov): (stage, config) -> the Gemini model a
# DeepSeek job runs on while the Google credit has room, else None. Set once by the bot.
Balancer = Callable[[str, Any], "str | None"]
_balancer: Balancer | None = None


def set_balancer(balancer: Balancer | None) -> None:
    global _balancer
    _balancer = balancer


def balanced_model(stage: str, config: Any) -> str | None:
    if _balancer is None:
        return None
    try:
        model = _balancer(stage, config)
    except Exception:  # the balancer saves money: never fail a call because it broke
        log.exception("could not ask the credit balancer")
        return None
    return model if model and is_gemini(model) else None


class LLMError(Exception):
    """An LLM call could not produce a usable JSON object."""


class LLMPausedError(LLMError):
    """The month's AI cap is reached (Config ai.monthly_cap): the call did not run."""


class LLMCreditError(LLMError):
    """P21 (5 Dec): Anthropic refused the call for "credit balance is too low"; every further
    call fails the same way until credit is added (Plans and Billing)."""


# P21 (F25-32 B, 5 Dec): /health said "Anthropic key: OK" while every call failed for lack of
# credit, because its check is the free model list. A refused call for credit is noted in Bot
# State (it survives a Cloud Run restart); the next call that works clears it.
CREDIT_KEY = "anthropic.billing"  # bot_state: {"at": iso time, "reason": Anthropic's words}
CREDIT_WORDS = "credit balance"
_credit_state: Any = None  # the bot's BotState, from set_credit_state
_credit_noted: bool | None = None  # what this process last wrote or read (None: not known)


def set_credit_state(state: Any) -> None:
    global _credit_state, _credit_noted
    _credit_state, _credit_noted = state, None


def is_credit_problem(reason: str) -> bool:
    return CREDIT_WORDS in (reason or "").lower()


def note_credit(reason: str | None, now: Callable[[], datetime] = datetime.now,
                kind: str = "credit") -> None:
    """A credit refusal (reason) or a call that worked (None). Never raises. `kind` "key":
    the key itself was refused (FEAT-05: an urgent message either way)."""
    global _credit_noted
    state = _credit_state
    if state is None:
        return
    try:
        if reason:
            state.set(CREDIT_KEY, {"at": now().isoformat(timespec="minutes"),
                                   "reason": reason.strip(" ()")[:200], "kind": kind})
            _credit_noted = True
        elif _credit_noted is not False:  # read Bot State once, not on every call
            if (state.get(CREDIT_KEY) or {}).get("at"):
                state.set(CREDIT_KEY, {})
            _credit_noted = False
    except Exception as exc:  # the note must never stop an AI call
        log.warning("could not note the Anthropic credit state: %s", exc)


def credit_problem(state: Any) -> str | None:
    """For /health: "no credit since <time>" while the last Anthropic call was refused for
    credit, else None."""
    stamp = (state.get(CREDIT_KEY) if state is not None else None) or {}
    at = str(stamp.get("at") or "")
    if not at:
        return None
    if stamp.get("kind") == "key":
        return (f"the Anthropic key was refused since {at.replace('T', ' ')}: add a new "
                "version of the Anthropic secret and redeploy; AI screening, resumes and "
                "/update wait until then")
    return (f"no credit since {at.replace('T', ' ')}: add credit in Plans and Billing "
            "(console.anthropic.com); AI screening, resumes and /update wait until then")


def check_cost(stage: str, config: Any, provider: str = "any") -> None:
    """Raise LLMPausedError when a monthly cap pauses this stage (or Claude)."""
    if _cost_guard is None:
        return
    try:
        why = _cost_guard(stage, config, provider)
    except Exception:  # the cap is a safety net: never fail a call because it broke
        log.exception("could not check the AI cap")
        return
    if why:
        raise LLMPausedError(why)


class LLMAuthError(LLMError):
    """The API key was refused (HTTP 401 or 403): every further call would fail too."""


@dataclass
class BatchStatus:
    """Where a submitted batch is: `ended` once every request has an answer."""

    ended: bool
    done: int
    total: int


class LLMClient(Protocol):
    def complete_json(
        self, stage: str, system: str, user: str, *, max_tokens: int = 2000,
        key: str | None = None,
    ) -> dict[str, Any]: ...


class SearchLLM(LLMClient, Protocol):
    def complete_json_with_search(
        self, stage: str, system: str, user: str, *, max_tokens: int = 4000,
        max_uses: int = 8, key: str | None = None, titles: dict[str, str] | None = None,
    ) -> tuple[dict[str, Any], list[str]]: ...


class BatchLLM(LLMClient, Protocol):
    """Half-price, asynchronous calls (Message Batches API): submit now, collect later."""

    def submit_batch(
        self, stage: str, system: str, items: list[tuple[str, str]], *, max_tokens: int = 2000,
    ) -> str: ...

    def batch_status(self, batch_id: str) -> BatchStatus: ...

    def batch_results(self, batch_id: str, stage: str) -> dict[str, dict[str, Any] | str]: ...


# Anthropic's server-side web search tool (basic version: works on every current model,
# including the haiku that local and dev are forced to use).
WEB_SEARCH_TOOL = "web_search_20250305"
MAX_CONTINUATIONS = 4


def _field(obj: Any, name: str) -> Any:
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


def search_urls(content: list[Any]) -> list[str]:
    """Every URL in the web search results and citations of a response, in order."""
    urls: list[str] = []
    for block in content:
        kind = _field(block, "type")
        if kind == "web_search_tool_result":
            results = _field(block, "content")
            for item in results if isinstance(results, list) else []:
                if _field(item, "url"):
                    urls.append(_field(item, "url"))
        elif kind == "text":
            for citation in _field(block, "citations") or []:
                if _field(citation, "url"):
                    urls.append(_field(citation, "url"))
    return list(dict.fromkeys(urls))


def search_titles(content: list[Any]) -> dict[str, str]:
    """URL -> title of every web search result in a response (22 Oct: the contact search
    checks a LinkedIn result by its title only, never opening LinkedIn)."""
    titles: dict[str, str] = {}
    for block in content:
        if _field(block, "type") != "web_search_tool_result":
            continue
        results = _field(block, "content")
        for item in results if isinstance(results, list) else []:
            if _field(item, "url") and _field(item, "title"):
                titles[_field(item, "url")] = str(_field(item, "title"))
    return titles


def search_queries(content: list[Any]) -> list[str]:
    """The searches the model ran (logged, so a search that found nobody can be explained)."""
    out = []
    for block in content:
        if _field(block, "type") == "server_tool_use":
            query = (_field(block, "input") or {}).get("query") if isinstance(
                _field(block, "input"), dict) else None
            if query:
                out.append(str(query))
    return out


def _check_stage(stage: str) -> None:
    if stage not in STAGES:
        raise LLMError(f"unknown LLM stage {stage!r}; allowed: {', '.join(STAGES)}")


def model_setting(stage: str, config: ConfigStore, s: Settings | None = None) -> str:
    """The value for a stage: DEV's llm.stage_models (AI-MIX-01) when it names the stage or
    its parent, else the Config model.<stage>, else its parent's, else haiku."""
    parent = STAGE_PARENT.get(stage)
    mix = (s.stage_models if s is not None else None) or {}
    raw = mix.get(stage) or (mix.get(parent) if parent else None)
    if not raw:
        raw = config.get(f"model.{stage}") or (config.get(f"model.{parent}") if parent
                                                else None)
    return str(raw or DEFAULT_MODEL).strip() or DEFAULT_MODEL


def model_for(stage: str, config: ConfigStore, s: Settings) -> str:
    """The stage's model (first word only, e.g. "claude-sonnet-5 + web search"), then
    safety.resolve_model, which applies llm.force_model outside prod."""
    return resolve_model(model_setting(stage, config, s).split()[0], s)


def thinking_for(stage: str, config: ConfigStore, s: Settings | None = None) -> str | None:
    """Gemini's thinking level from the value, e.g. "gemini-3.8-flash thinking:low"; None
    keeps the model's own default."""
    for word in model_setting(stage, config, s).split()[1:]:
        name, _, value = word.partition(":")
        if name.lower() == "thinking" and value:
            return value.lower()
    return None


def is_gemini(model: str) -> bool:
    return model.startswith(GEMINI_PREFIX)


def is_deepseek(model: str) -> bool:
    return model.startswith(DEEPSEEK_PREFIX)


def supports_temperature(model: str) -> bool:
    return not model.startswith(NO_SAMPLING_PREFIXES)


def parse_json_object(text: str) -> dict[str, Any]:
    """The single JSON object in a reply, tolerating code fences. Raises ValueError."""
    cleaned = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip())
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in reply")
    value = json.loads(cleaned[start:end + 1])
    if not isinstance(value, dict):
        raise ValueError("reply is not a JSON object")
    return value


def error_reason(exc: Any) -> str:
    """Anthropic's own short reason for a refused call ("prompt is too long", "credit balance
    is too low"...), never the prompt. Before 5 Oct only "HTTP 400" was shown, so the cause of
    the resume and /update failures was unknown."""
    body = getattr(exc, "body", None)
    error = body.get("error") if isinstance(body, dict) else None
    message = error.get("message") if isinstance(error, dict) else None
    kind = error.get("type") if isinstance(error, dict) else None
    text = " ".join(str(message or "").split())[:300]
    if not text:
        return ""
    return f" ({kind}: {text})" if kind else f" ({text})"


class AnthropicLLM:
    """Real client over the official anthropic SDK."""

    def __init__(self, s: Settings, config: ConfigStore, client: Any = None):
        if not llm_allowed(s):
            raise LLMError("ANTHROPIC_API_KEY is not set, so LLM screening cannot run")
        self.s = s
        self.config = config
        if client is None:
            import anthropic

            client = anthropic.Anthropic(api_key=s.anthropic_api_key, max_retries=2, timeout=120)
        self._client = client
        self.usage = Usage()

    def _create(self, **kwargs: Any) -> Any:
        import anthropic

        try:
            response = self._client.messages.create(**kwargs)
            note_credit(None)  # a call that works ends a "no credit" note (P21)
            return response
        except anthropic.APIStatusError as exc:
            reason = error_reason(exc)
            if is_credit_problem(reason):
                note_credit(reason)
                log.warning("llm call refused for credit: HTTP %s%s", exc.status_code, reason)
                raise LLMCreditError(f"no Anthropic credit (HTTP {exc.status_code}{reason})"
                                     ) from None
            if exc.status_code in (401, 403):
                note_credit(f"HTTP {exc.status_code}", kind="key")  # FEAT-05
                raise LLMAuthError(
                    f"Anthropic refused ANTHROPIC_API_KEY (HTTP {exc.status_code}): the key "
                    "may be wrong or revoked, or the account may have no credit. The key is "
                    "read only when the bot starts: put the new key in .env, then stop the bot "
                    "(Ctrl+C) and start it again. On Cloud Run: add a new version of the "
                    "Anthropic secret and redeploy."
                ) from None
            log.warning("llm call refused: HTTP %s%s", exc.status_code, reason)
            raise LLMError(f"LLM call failed: HTTP {exc.status_code}{reason}") from None
        except anthropic.APIConnectionError:
            raise LLMError("LLM call failed: connection error") from None

    def complete_json(
        self, stage: str, system: str, user: str, *, max_tokens: int = 2000,
        key: str | None = None, model: str | None = None, image: bytes | None = None,
    ) -> dict[str, Any]:
        """`model` overrides Config (the Haiku fallback and the comparison use it). `image`: a
        JPEG shown before the user text (APPLY-26)."""
        _check_stage(stage)
        model = model or model_for(stage, self.config, self.s)
        content: Any = user
        if image is not None:
            content = [{"type": "image", "source": {
                "type": "base64", "media_type": "image/jpeg",
                "data": base64.standard_b64encode(image).decode("ascii")}},
                {"type": "text", "text": user}]
        messages: list[dict[str, Any]] = [{"role": "user", "content": content}]
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            # The system prompt holds the static rules and reference text: cache it.
            # The job text goes in the user message, after the cached prefix.
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        }
        if supports_temperature(model):
            # SDK 1.x removed the temperature keyword; the API still takes it for these models.
            kwargs["extra_body"] = {"temperature": 0}
        for attempt in (1, 2):
            response = self._create(messages=messages, **kwargs)
            usage = getattr(response, "usage", None)
            record_cost(stage, self.usage.add(model, usage))
            log.info(
                "llm stage=%s model=%s input_tokens=%s output_tokens=%s cache_read=%s",
                stage, model, getattr(usage, "input_tokens", None),
                getattr(usage, "output_tokens", None),
                getattr(usage, "cache_read_input_tokens", None),
            )
            if getattr(response, "stop_reason", None) == "refusal":
                raise LLMError(f"LLM declined the {stage} request")
            text = "".join(
                block.text for block in response.content if getattr(block, "type", "") == "text"
            )
            try:
                return parse_json_object(text)
            except ValueError:
                if attempt == 2:
                    raise LLMError(f"LLM reply for {stage} was not valid JSON twice") from None
                messages = [
                    *messages,
                    {"role": "assistant", "content": text or "(empty)"},
                    {"role": "user", "content": RETRY_INSTRUCTION},
                ]
        raise LLMError("unreachable")  # pragma: no cover

    def _batch_call(self, call: Any) -> Any:
        import anthropic

        try:
            return call()
        except anthropic.APIStatusError as exc:
            reason = error_reason(exc)
            if is_credit_problem(reason):
                note_credit(reason)
                raise LLMCreditError(f"no Anthropic credit (HTTP {exc.status_code}{reason})"
                                     ) from None
            if exc.status_code in (401, 403):
                note_credit(f"HTTP {exc.status_code}", kind="key")  # FEAT-05
                raise LLMAuthError(f"Anthropic refused ANTHROPIC_API_KEY (HTTP {exc.status_code})"
                                   ) from None
            log.warning("llm batch call refused: HTTP %s%s", exc.status_code, reason)
            raise LLMError(f"LLM batch call failed: HTTP {exc.status_code}{reason}") from None
        except anthropic.APIConnectionError:
            raise LLMError("LLM batch call failed: connection error") from None

    def submit_batch(
        self, stage: str, system: str, items: list[tuple[str, str]], *, max_tokens: int = 2000,
        model: str | None = None,
    ) -> str:
        """Send (key, user prompt) pairs as one batch; the key comes back with each answer.
        Returns the batch ID. Keys: letters, digits, - and _, at most 64 characters."""
        _check_stage(stage)
        model = model or model_for(stage, self.config, self.s)
        requests = []
        for key, user in items:
            params: dict[str, Any] = {
                "model": model,
                "max_tokens": max_tokens,
                "system": [{"type": "text", "text": system,
                            "cache_control": {"type": "ephemeral"}}],
                "messages": [{"role": "user", "content": user}],
            }
            if supports_temperature(model):
                params["temperature"] = 0
            requests.append({"custom_id": key, "params": params})
        batch = self._batch_call(lambda: self._client.messages.batches.create(requests=requests))
        log.info("llm batch stage=%s model=%s requests=%d id=%s", stage, model, len(items),
                 batch.id)
        return batch.id

    def batch_status(self, batch_id: str) -> BatchStatus:
        batch = self._batch_call(lambda: self._client.messages.batches.retrieve(batch_id))
        counts = batch.request_counts
        done = counts.succeeded + counts.errored + counts.canceled + counts.expired
        return BatchStatus(ended=batch.processing_status == "ended", done=done,
                           total=done + counts.processing)

    def batch_results(self, batch_id: str, stage: str) -> dict[str, dict[str, Any] | str]:
        """key -> the parsed JSON object, or an error message for that request."""
        _check_stage(stage)
        out: dict[str, dict[str, Any] | str] = {}
        items = self._batch_call(lambda: list(self._client.messages.batches.results(batch_id)))
        for item in items:
            result = item.result
            if result.type != "succeeded":
                out[item.custom_id] = f"batch request {result.type}"
                continue
            message = result.message
            record_cost(stage, self.usage.add(message.model, message.usage, BATCH_FACTOR))
            if getattr(message, "stop_reason", None) == "refusal":
                out[item.custom_id] = f"LLM declined the {stage} request"
                continue
            text = "".join(b.text for b in message.content if getattr(b, "type", "") == "text")
            try:
                out[item.custom_id] = parse_json_object(text)
            except ValueError:
                out[item.custom_id] = f"LLM reply for {stage} was not valid JSON"
        return out

    def complete_json_with_search(
        self, stage: str, system: str, user: str, *, max_tokens: int = 4000,
        max_uses: int = 8, key: str | None = None, model: str | None = None,
        titles: dict[str, str] | None = None,
    ) -> tuple[dict[str, Any], list[str]]:
        """complete_json with the web search tool enabled (at most `max_uses` searches).
        Returns the JSON object and the URLs the searches returned; `titles` (when given)
        gets each result's title."""
        _check_stage(stage)
        if stage not in SEARCH_STAGES:
            raise LLMError(f"web search is not allowed for stage {stage}")
        model = model or model_for(stage, self.config, self.s)
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": [{"type": "text", "text": system}],
            "tools": [{"type": WEB_SEARCH_TOOL, "name": "web_search", "max_uses": max_uses}],
        }
        messages: list[dict[str, Any]] = [{"role": "user", "content": user}]
        urls: list[str] = []
        retried = False
        for _ in range(MAX_CONTINUATIONS + 2):
            response = self._create(messages=messages, **kwargs)
            usage = getattr(response, "usage", None)
            searches = getattr(getattr(usage, "server_tool_use", None), "web_search_requests",
                               0)
            record_cost(stage, self.usage.add(model, usage) + WEB_SEARCH_DOLLARS * (
                searches if isinstance(searches, int) else 0))
            log.info("llm stage=%s model=%s input_tokens=%s output_tokens=%s searches=%s",
                     stage, model, getattr(usage, "input_tokens", None),
                     getattr(usage, "output_tokens", None),
                     getattr(getattr(usage, "server_tool_use", None), "web_search_requests",
                             None))
            content = list(response.content)
            urls.extend(search_urls(content))
            if titles is not None:
                titles.update(search_titles(content))
            queries = search_queries(content)
            if queries:
                log.info("llm stage=%s searched: %s", stage, " | ".join(queries))
            stop = getattr(response, "stop_reason", None)
            if stop == "refusal":
                raise LLMError(f"LLM declined the {stage} request")
            if stop == "pause_turn":  # a long search turn: send it back to continue
                messages = [*messages, {"role": "assistant", "content": content}]
                continue
            text = "".join(_field(b, "text") or "" for b in content
                           if _field(b, "type") == "text")
            try:
                return parse_json_object(text), list(dict.fromkeys(urls))
            except ValueError:
                if retried:
                    raise LLMError(f"LLM reply for {stage} was not valid JSON twice") from None
                retried = True
                messages = [*messages, {"role": "assistant", "content": content},
                            {"role": "user", "content": RETRY_INSTRUCTION}]
        raise LLMError(f"LLM {stage} research did not finish")


GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
# Gemini on Google Cloud Vertex AI (28 Oct): the Google Cloud credit pays for these calls, not
# for the Gemini API. The key is an API key bound to a service account with the Vertex AI
# User role, restricted to the Agent Platform (Vertex AI) API.
VERTEX_URL = ("https://{host}/v1/projects/{project}/locations/{location}/publishers/google/"
              "models/{model}:generateContent")
# Gemini counts its thinking inside maxOutputTokens: without room a short answer (the mail
# detail pick allows 50 tokens) would be cut off. Only the tokens used are billed.
THINKING_ROOM = 2000
GEMINI_TIMEOUT = 120.0  # seconds: a resume plan takes longer than an API lookup
# Gemini 3 search grounding: 5,000 free a month, then $14 per 1,000 searches. Until 3 Nov
# every search was counted at the paid price; now the month's total (track/costs.py) adds the
# price only past the free ones. Each search query counts as one, so the free ones are never
# overcounted even where Google counts a prompt with several queries as one.
GEMINI_SEARCH_DOLLARS = 0.014
FREE_SEARCHES = 5000
GROUNDING_REDIRECT = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/"
GEMINI_DECLINED = ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION")


@dataclass
class GeminiUsage:
    """Gemini's usageMetadata in the field names Usage.add reads."""

    input_tokens: int
    output_tokens: int
    cache_read_input_tokens: int


def gemini_usage(meta: Any) -> GeminiUsage:
    def count(name: str) -> int:
        value = meta.get(name) if isinstance(meta, dict) else None
        return value if isinstance(value, int) else 0

    cached = count("cachedContentTokenCount")  # part of promptTokenCount, billed at a tenth
    return GeminiUsage(input_tokens=max(0, count("promptTokenCount") - cached),
                       output_tokens=count("candidatesTokenCount") + count("thoughtsTokenCount"),
                       cache_read_input_tokens=cached)


def vertex_host(location: str) -> str:
    return ("aiplatform.googleapis.com" if location in ("", "global")
            else f"{location}-aiplatform.googleapis.com")


def gemini_route(s: Settings) -> str | None:
    """Where gemini-... calls go: "vertex" (VERTEX_API_KEY, the Google Cloud credit),
    "gemini api" (GEMINI_API_KEY), or None without a key."""
    if s.vertex_api_key and s.vertex_project:
        return "vertex"
    return "gemini api" if s.gemini_api_key else None


class GeminiLLM:
    """Gemini (generateContent, JSON mode) on Vertex AI or the Gemini API, through
    jobengine.http, so the host must be on safety.allowed_hosts and a 429 waits and tries
    again. Both answer in the same format."""

    def __init__(self, s: Settings, usage: Usage | None = None):
        self.route = gemini_route(s)
        if self.route is None:
            raise LLMError("VERTEX_API_KEY and GEMINI_API_KEY are not set")
        self.s = s
        self.usage = usage if usage is not None else Usage()

    def _url(self, model: str) -> str:
        if self.route == "vertex":
            location = self.s.vertex_location or "global"
            return VERTEX_URL.format(host=vertex_host(location), project=self.s.vertex_project,
                                     location=location, model=model)
        return GEMINI_URL.format(model=model)

    def _post(self, model: str, body: dict[str, Any]) -> dict[str, Any]:
        from jobengine import http

        key = self.s.vertex_api_key if self.route == "vertex" else self.s.gemini_api_key
        try:
            data = http.post_json(self._url(model), json=body, s=self.s,
                                  headers={"x-goog-api-key": key or ""},
                                  timeout=GEMINI_TIMEOUT)
        except http.HttpError as exc:
            log.warning("gemini call refused (%s): %s", self.route, exc)
            raise LLMError(f"Gemini call failed ({self.route}): {exc}") from None
        return data if isinstance(data, dict) else {}

    def complete_json(
        self, stage: str, system: str, user: str, *, model: str, max_tokens: int = 2000,
        thinking: str | None = None,
    ) -> dict[str, Any]:
        _check_stage(stage)
        contents: list[dict[str, Any]] = [{"role": "user", "parts": [{"text": user}]}]
        config: dict[str, Any] = {"maxOutputTokens": max_tokens + THINKING_ROOM,
                                  "responseMimeType": "application/json"}
        if thinking:
            config["thinkingConfig"] = {"thinkingLevel": thinking}
        for attempt in (1, 2):
            data = self._post(model, {"systemInstruction": {"parts": [{"text": system}]},
                                      "contents": contents, "generationConfig": config})
            meta = data.get("usageMetadata") or {}
            self.usage.others.add(model)
            record_cost(stage, self.usage.add(model, gemini_usage(meta)), GEMINI)
            log.info("llm stage=%s model=%s input_tokens=%s output_tokens=%s thinking=%s",
                     stage, model, meta.get("promptTokenCount"),
                     meta.get("candidatesTokenCount"), meta.get("thoughtsTokenCount"))
            blocked = (data.get("promptFeedback") or {}).get("blockReason")
            candidates = data.get("candidates") or [{}]
            first = candidates[0] if isinstance(candidates[0], dict) else {}
            if blocked or first.get("finishReason") in GEMINI_DECLINED:
                raise LLMError(f"Gemini declined the {stage} request")
            parts = (first.get("content") or {}).get("parts") or []
            text = "".join(str(part.get("text") or "") for part in parts
                           if isinstance(part, dict) and not part.get("thought"))
            try:
                return parse_json_object(text)
            except ValueError:
                if attempt == 2:
                    raise LLMError(f"Gemini reply for {stage} was not valid JSON twice") from None
                contents = [*contents, {"role": "model", "parts": [{"text": text or "(empty)"}]},
                            {"role": "user", "parts": [{"text": RETRY_INSTRUCTION}]}]
        raise LLMError("unreachable")  # pragma: no cover

    def complete_json_with_search(
        self, stage: str, system: str, user: str, *, model: str, max_tokens: int = 4000,
        thinking: str | None = None, titles: dict[str, str] | None = None,
    ) -> tuple[dict[str, Any], list[str]]:
        """Grounding with Google Search. Google gives each result as a redirect link, so
        every link is opened once (redirect only, the page itself is never read) to get the
        real address the /update source check needs. A tip without its own source gets the
        results Google says support its text."""
        _check_stage(stage)
        if stage not in SEARCH_STAGES:
            raise LLMError(f"web search is not allowed for stage {stage}")
        config: dict[str, Any] = {"maxOutputTokens": max_tokens + THINKING_ROOM}
        if thinking:
            config["thinkingConfig"] = {"thinkingLevel": thinking}
        data = self._post(model, {"systemInstruction": {"parts": [{"text": system}]},
                                  "contents": [{"role": "user", "parts": [{"text": user}]}],
                                  "tools": [{"googleSearch" if self.route == "vertex"
                                             else "google_search": {}}],
                                  "generationConfig": config})
        meta = data.get("usageMetadata") or {}
        candidates = data.get("candidates") or [{}]
        first = candidates[0] if isinstance(candidates[0], dict) else {}
        grounding = first.get("groundingMetadata") or {}
        queries = grounding.get("webSearchQueries") or []
        self.usage.others.add(model)
        record_cost(stage, self.usage.add(model, gemini_usage(meta)), GEMINI,
                    searches=len(queries))
        log.info("llm stage=%s model=%s input_tokens=%s output_tokens=%s searches=%s", stage,
                 model, meta.get("promptTokenCount"), meta.get("candidatesTokenCount"),
                 len(queries))
        if queries:
            log.info("llm stage=%s searched: %s (%d result links)", stage,
                     " | ".join(map(str, queries)), len(grounding.get("groundingChunks") or []))
        if first.get("finishReason") in GEMINI_DECLINED:
            raise LLMError(f"Gemini declined the {stage} request")
        parts = (first.get("content") or {}).get("parts") or []
        text = "".join(str(part.get("text") or "") for part in parts
                       if isinstance(part, dict) and not part.get("thought"))
        try:
            raw = parse_json_object(text)
        except ValueError:
            raise LLMError(f"Gemini reply for {stage} was not valid JSON") from None
        webs = [c.get("web") or {} for c in grounding.get("groundingChunks") or []
                if isinstance(c, dict)]
        chunks = [self._real_url(str(w.get("uri") or "")) for w in webs]
        real = {str(w.get("uri") or ""): u for w, u in zip(webs, chunks, strict=True) if u}
        self._own_sources(raw, real)
        if titles is not None:  # Google gives the site name here, not the page title
            titles.update({u: str(w.get("title") or "") for u, w in zip(chunks, webs,
                                                                         strict=True) if u})
        attach_sources(raw, grounding.get("groundingSupports") or [], chunks)
        return raw, list(dict.fromkeys(u for u in chunks if u))

    def _own_sources(self, raw: dict[str, Any], real: dict[str, str]) -> None:
        """AI-MIX-04 (8 Dec): a source the model wrote itself as a Google grounding redirect
        link becomes the address behind it, so the /update source check can match it with
        the search results (before, such a tip was dropped as "without a search source")."""
        for items in raw.values():
            for item in items if isinstance(items, list) else []:
                if not isinstance(item, dict) or not item.get("sources"):
                    continue
                own = item["sources"]
                own = [own] if isinstance(own, str) else list(own)
                item["sources"] = [real.get(str(u)) or self._real_url(str(u))
                                   if str(u).startswith(GROUNDING_REDIRECT) else u
                                   for u in own]
                item["sources"] = [u for u in item["sources"] if u]

    def _real_url(self, url: str) -> str:
        """The address behind a Google grounding redirect link ("" when it cannot be read)."""
        from jobengine import http

        if not url:
            return ""
        if not url.startswith(GROUNDING_REDIRECT):
            return url
        try:
            return http.redirect_location(url, self.s) or ""
        except http.HttpError as exc:
            log.info("grounding link not resolved: %s", exc)
            return ""


def use_claude_once(llm: Any, stage: str) -> Callable[[], None] | None:
    """Send `stage` to Haiku for the next call (the router's override, like "Rebuild with
    Claude"); returns how to undo it, or None when the stage is on Claude already or the
    client cannot be switched (AI-MIX-05 screening, AI-MIX-04 /update)."""
    overrides = getattr(llm, "overrides", None)
    model = getattr(llm, "model", None)
    if not isinstance(overrides, dict) or not callable(model):
        return None
    if str(model(stage)).startswith("claude-"):
        return None
    before = overrides.get(stage)
    overrides[stage] = DEFAULT_MODEL

    def undo() -> None:
        if before is None:
            overrides.pop(stage, None)
        else:
            overrides[stage] = before

    return undo


def answer_items(raw: Any, key: str) -> list[Any]:
    """AI-MIX-04 (8 Dec): the items of an answer's list `key` ("tips"). Gemini with Google
    Search cannot use JSON mode, so the list may come under another name: when `key` is
    missing, the only list of objects in the answer counts."""
    if not isinstance(raw, dict):
        return []
    value = raw.get(key)
    if isinstance(value, list):
        return value
    if key in raw:
        return []
    lists = [v for v in raw.values()
             if isinstance(v, list) and v and all(isinstance(i, dict) for i in v)]
    return lists[0] if len(lists) == 1 else []


def _norm_text(text: str) -> str:
    """Words only, lower case: JSON quotes and commas around a value do not count."""
    return " ".join(re.sub(r"[^\w]+", " ", str(text).casefold()).split())


def attach_sources(raw: dict[str, Any], supports: list[Any], urls: list[str]) -> None:
    """Add to each item (a /update tip, a person of the contact search) the search results
    Google says support it: the supported text lies within the item, or one of the item's
    values (a name, a tip) lies within the supported text."""
    for items in (raw.values() if isinstance(raw, dict) else []):
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            values = [_norm_text(v) for k, v in item.items()
                      if k not in ("sources", "quote") and isinstance(v, str)]
            text = " ".join(values)
            found: list[str] = []
            for support in supports:
                if not isinstance(support, dict):
                    continue
                segment = _norm_text((support.get("segment") or {}).get("text") or "")
                if len(segment) < 8:
                    continue
                if segment not in text and not any(len(v) >= 8 and v in segment
                                                   for v in values[:1]):
                    continue
                for index in support.get("groundingChunkIndices") or []:
                    if isinstance(index, int) and 0 <= index < len(urls) and urls[index]:
                        found.append(urls[index])
            if found:
                own = item.get("sources") or []
                own = [own] if isinstance(own, str) else list(own)
                item["sources"] = list(dict.fromkeys([*own, *found]))


DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"


@dataclass
class DeepSeekUsage:
    """DeepSeek's usage block in the field names Usage.add reads."""

    input_tokens: int
    output_tokens: int
    cache_read_input_tokens: int


def deepseek_usage(usage: Any) -> DeepSeekUsage:
    def count(name: str) -> int:
        value = usage.get(name) if isinstance(usage, dict) else None
        return value if isinstance(value, int) else 0

    hit = count("prompt_cache_hit_tokens")
    return DeepSeekUsage(input_tokens=max(0, count("prompt_tokens") - hit),
                         output_tokens=count("completion_tokens"), cache_read_input_tokens=hit)


def anthropic_key_problem(s: Settings, client: Any = None) -> str | None:
    """/health (26 Oct, Phase 13 B-03): None when Anthropic accepts the key, else why not.
    One free call (the model list); "set" alone did not show a key Anthropic refuses."""
    if not s.anthropic_api_key:
        return "missing"
    try:
        import anthropic

        client = client or anthropic.Anthropic(api_key=s.anthropic_api_key, max_retries=0,
                                               timeout=15)
        client.models.list(limit=1)
    except Exception as exc:
        if type(exc).__name__ == "AuthenticationError":
            return ("refused by Anthropic (401): make a new key at console.anthropic.com and "
                    "put it in .env as ANTHROPIC_API_KEY")
        return f"not checked ({type(exc).__name__})"
    return None


GEMINI_CHECK_MODEL = "gemini-3.5-flash-lite"


def gemini_key_problem(s: Settings, post: Callable[..., Any] | None = None) -> str | None:
    """/health (28 Oct): None when Google answers a tiny Gemini call (a few tokens, paid by
    the Google Cloud credit on Vertex AI), else why not."""
    from jobengine import http

    route = gemini_route(s)
    if route is None:
        return "no key (VERTEX_API_KEY or GEMINI_API_KEY): Haiku answers instead"
    model = s.force_model if s.force_model and is_gemini(s.force_model) else GEMINI_CHECK_MODEL
    client = GeminiLLM(s)
    try:
        (post or http.post_json)(
            client._url(model), json={"contents": [{"role": "user", "parts": [{"text": "OK"}]}],
                                      "generationConfig": {"maxOutputTokens": 50}},
            s=s, headers={"x-goog-api-key": (s.vertex_api_key if route == "vertex"
                                             else s.gemini_api_key) or ""}, timeout=30)
    except http.HttpError as exc:
        if exc.status in (401, 403):
            return (f"refused by Google ({exc.status}): the key must be bound to the "
                    "job-engine-ai service account with the Vertex AI User role and allow the "
                    "Agent Platform API (a new role can take 10 minutes)" if route == "vertex"
                    else f"refused by Google ({exc.status}): check GEMINI_API_KEY")
        if exc.status == 404:
            return f"{model} not found ({route}): check llm.force_model or the Config model"
        return f"not checked ({exc.status or type(exc).__name__})"
    except Exception as exc:  # /health never fails over this check
        return f"not checked ({type(exc).__name__})"
    return None


DEEPSEEK_BALANCE_URL = "https://api.deepseek.com/user/balance"
# AI-MIX-03 (8 Dec): DeepSeek's output room. It is paid per token written, so a larger
# limit costs nothing unless used; a small one (the mail detail pick asks for 50) cut the
# answer and made "not valid JSON twice" on DEV.
DEEPSEEK_MIN_TOKENS = 1024
DEEPSEEK_MAX_TOKENS = 8000
# AI-MIX-03 part 2 (8 Dec): DeepSeek writes more than Claude for the same answer (its
# reasoning counts as output), so it gets this many times the stage's room.
DEEPSEEK_ROOM_FACTOR = 2
# AI-MIX-07 (8 Dec, retest 2): /prep's first try was cut at 3,000 every time (reasoning
# 3,000), so each /prep made 2 calls and took about 75 s. A long answer (the stage asks for
# this much or more: /prep, screening, form answers, resumes) starts with all the room.
DEEPSEEK_LONG_ANSWER = 1500


def deepseek_key_problem(s: Settings, get: Callable[..., Any] | None = None) -> str | None:
    """/health (AI-MIX-01): None when DeepSeek accepts the key and the account has a balance,
    else why not. The balance call is free (no tokens)."""
    from jobengine import http

    if not s.deepseek_api_key:
        return "no key (DEEPSEEK_API_KEY): Haiku answers instead"
    try:
        data = (get or http.get_json)(
            DEEPSEEK_BALANCE_URL, s=s,
            headers={"Authorization": f"Bearer {s.deepseek_api_key}"})
    except http.HttpError as exc:
        if exc.status in (401, 403):
            return f"refused by DeepSeek ({exc.status}): check the deepseek-api-key secret"
        return f"not checked ({exc.status or type(exc).__name__})"
    except Exception as exc:  # /health never fails over this check
        return f"not checked ({type(exc).__name__})"
    if isinstance(data, dict) and data.get("is_available") is False:
        return "no balance: every DeepSeek call falls back to Haiku (top up at DeepSeek)"
    return None


class DeepSeekLLM:
    """DeepSeek's chat API (OpenAI style, JSON mode) through jobengine.http. Only the stages
    in DEEPSEEK_STAGES (all but the web searches) may call it."""

    def __init__(self, s: Settings, usage: Usage | None = None):
        if not s.deepseek_api_key:
            raise LLMError("DEEPSEEK_API_KEY is not set")
        self.s = s
        self.usage = usage if usage is not None else Usage()

    def complete_json(
        self, stage: str, system: str, user: str, *, model: str, max_tokens: int = 2000,
        thinking: str | None = None,
    ) -> dict[str, Any]:
        """AI-MIX-03 (8 Dec): DeepSeek gets twice the stage's room, at least
        DEEPSEEK_MIN_TOKENS (the mail detail pick asks for 50 and its answer came back cut).
        An answer cut at the limit (finish_reason "length") is asked again once with
        DEEPSEEK_MAX_TOKENS: /prep was cut at 1,500 and again at 3,000 on DEV, where Haiku
        needs less than 1,500. Any other reply that is not JSON is asked again with
        RETRY_INSTRUCTION."""
        from jobengine import http

        _check_stage(stage)
        if stage not in DEEPSEEK_STAGES:
            raise LLMError(f"DeepSeek is only used for {', '.join(DEEPSEEK_STAGES)}, "
                           f"not {stage}")
        base: list[dict[str, Any]] = [{"role": "system", "content": system},
                                      {"role": "user", "content": user}]
        messages = base
        budget = (DEEPSEEK_MAX_TOKENS if max_tokens >= DEEPSEEK_LONG_ANSWER else
                  min(max(max_tokens * DEEPSEEK_ROOM_FACTOR, DEEPSEEK_MIN_TOKENS),
                      DEEPSEEK_MAX_TOKENS))
        for attempt in (1, 2):
            try:
                data = http.post_json(
                    DEEPSEEK_URL, s=self.s, timeout=GEMINI_TIMEOUT,
                    headers={"Authorization": f"Bearer {self.s.deepseek_api_key or ''}"},
                    json={"model": model, "messages": messages, "max_tokens": budget,
                          "temperature": 0, "response_format": {"type": "json_object"}})
            except http.HttpError as exc:
                log.warning("deepseek call refused: %s", exc)
                raise LLMError(f"DeepSeek call failed: {exc}") from None
            data = data if isinstance(data, dict) else {}
            usage = data.get("usage") or {}
            self.usage.others.add(model)
            record_cost(stage, self.usage.add(model, deepseek_usage(usage)), DEEPSEEK)
            choices = data.get("choices") or [{}]
            first = choices[0] if isinstance(choices[0], dict) else {}
            finish = first.get("finish_reason")
            details = usage.get("completion_tokens_details") if isinstance(usage, dict) else None
            reasoning = details.get("reasoning_tokens") if isinstance(details, dict) else None
            log.info("llm stage=%s model=%s input_tokens=%s output_tokens=%s finish=%s "
                     "reasoning_tokens=%s max_tokens=%s", stage, model,
                     usage.get("prompt_tokens"), usage.get("completion_tokens"), finish,
                     reasoning, budget)
            if finish == "content_filter":
                raise LLMError(f"DeepSeek declined the {stage} request")
            text = str((first.get("message") or {}).get("content") or "")
            try:
                return parse_json_object(text)
            except ValueError:
                cut = finish == "length"
                if attempt == 2:
                    why = (f" (cut at {budget} output tokens)" if cut
                           else f" (finish_reason {finish})" if finish else "")
                    raise LLMError(f"DeepSeek reply for {stage} was not valid JSON twice"
                                   f"{why}") from None
                if cut:  # the answer did not fit: the same question with all the room
                    log.warning("deepseek %s reply cut at %s output tokens (reasoning %s), "
                                "asking again with %s", stage, budget, reasoning,
                                DEEPSEEK_MAX_TOKENS)
                    budget = DEEPSEEK_MAX_TOKENS
                    messages = base
                else:
                    messages = [*base, {"role": "assistant", "content": text or "(empty)"},
                                {"role": "user", "content": RETRY_INSTRUCTION}]
        raise LLMError("unreachable")  # pragma: no cover


class ModelRouter:
    """The bot's LLM client: each stage goes to the provider of its Config model.

    claude-... -> Anthropic; gemini-... -> Google; deepseek-... -> DeepSeek (no web search).
    A Gemini or DeepSeek call that fails (an error, a wrong or missing key, broken JSON
    twice) is sent again to Haiku. The half-price batch exists only on Claude."""

    def __init__(self, s: Settings, config: ConfigStore, claude: Any = None,
                 gemini: Any = None, deepseek: Any = None):
        self.s = s
        self.config = config
        self.claude = claude if claude is not None else AnthropicLLM(s, config)
        self.usage: Usage = self.claude.usage
        self._gemini = gemini
        self._deepseek = deepseek
        self.overrides: dict[str, str] = {}  # stage -> model, e.g. "Rebuild with Claude"

    def _fallback(self) -> str:
        return self._claude(DEFAULT_MODEL)

    def _claude(self, model: str) -> str:
        """A Claude model stays Claude: llm.force_model may name Gemini (the PC since 28
        Oct), and then the safety net and "Rebuild with Claude" use Haiku."""
        forced = resolve_model(model, self.s)
        return forced if forced.startswith("claude-") else DEFAULT_MODEL

    def gemini(self) -> GeminiLLM:
        if self._gemini is None:
            self._gemini = GeminiLLM(self.s, self.usage)
        return self._gemini

    def deepseek(self) -> DeepSeekLLM:
        if self._deepseek is None:
            self._deepseek = DeepSeekLLM(self.s, self.usage)
        return self._deepseek

    def model(self, stage: str) -> str:
        """The model this stage uses now: an override, else Config (llm.force_model outside prod).
        DeepSeek outside its stages becomes haiku."""
        if stage in CLAUDE_ONLY_STAGES:
            return self._claude(model_setting(stage, self.config).split()[0])
        override = self.overrides.get(stage)
        if override:
            model = (self._claude(override) if override.startswith("claude-")
                     else resolve_model(override, self.s))
        else:
            model = model_for(stage, self.config, self.s)
        if is_deepseek(model) and stage not in DEEPSEEK_STAGES:
            log.warning("model.%s is %s, but DeepSeek has no web search: %s answers",
                        stage, model, self._fallback())
            return self._fallback()
        return model

    def _gemini_paused(self, stage: str) -> str | None:
        """Why Gemini may not run now (Config ai.gemini_cap reached), else None."""
        try:
            check_cost(stage, self.config, GEMINI)
        except LLMPausedError as exc:
            return str(exc)
        return None

    def _failed(self, stage: str, model: str, exc: Exception) -> str:
        self.usage.fallbacks += 1
        log.warning("%s %s failed, %s answers instead: %s", model, stage, self._fallback(), exc)
        note_fallback(stage, model, str(exc))
        return self._fallback()

    def complete_json(
        self, stage: str, system: str, user: str, *, max_tokens: int = 2000,
        key: str | None = None,
    ) -> dict[str, Any]:
        check_cost(stage, self.config)
        model = self.model(stage)
        deepseek: str | None = None  # the DeepSeek model a balanced job falls back to
        if is_deepseek(model) and stage not in self.overrides:
            moved = balanced_model(stage, self.config)
            if moved:
                deepseek, model = model, moved
        if is_gemini(model):
            why = self._gemini_paused(stage)
            if why:
                # Config ai.gemini_cap (3 Nov): DeepSeek takes Gemini's work; a stage it
                # cannot run waits for the 1st.
                if stage not in DEEPSEEK_STAGES:
                    raise LLMPausedError(why)
                model = deepseek or GEMINI_PAUSED_MODEL
                log.info("%s: %s answers %s", why, model, stage)
                deepseek = None
        tries = [model, deepseek] if deepseek else [model]
        if is_gemini(model) or is_deepseek(model):
            for i, current in enumerate(tries):
                try:
                    client: Any = self.gemini() if is_gemini(current) else self.deepseek()
                    return client.complete_json(stage, system, user, model=current,
                                                max_tokens=max_tokens,
                                                thinking=thinking_for(stage, self.config, self.s))
                except LLMError as exc:
                    if i + 1 < len(tries):  # the balancer's Gemini failed: DeepSeek again
                        log.warning("%s %s failed, %s answers instead: %s", current, stage,
                                    tries[i + 1], exc)
                        continue
                    model = self._failed(stage, current, exc)
        check_cost(stage, self.config, CLAUDE)  # Config ai.claude_cap: the safety net's limit
        return self.claude.complete_json(stage, system, user, max_tokens=max_tokens,
                                         key=key, model=model)

    def complete_json_with_image(self, stage: str, system: str, user: str, image: bytes, *,
                                 max_tokens: int = 1000) -> dict[str, Any]:
        """One question about a JPEG picture (APPLY-26). Claude only, no fallback."""
        check_cost(stage, self.config)
        check_cost(stage, self.config, CLAUDE)
        return self.claude.complete_json(stage, system, user, max_tokens=max_tokens,
                                         model=self.model(stage), image=image)

    def complete_json_with_search(
        self, stage: str, system: str, user: str, *, max_tokens: int = 4000,
        max_uses: int = 8, key: str | None = None, titles: dict[str, str] | None = None,
        gemini_model: str | None = None, fallback: bool = True, required: str | None = None,
    ) -> tuple[dict[str, Any], list[str]]:
        """Gemini searches with Google (it cannot be told a maximum number of searches);
        DeepSeek has no web search, so a DeepSeek model here becomes haiku. `gemini_model`:
        a stronger Gemini for this one call, when the stage runs on Gemini (Google's copy of
        a job advert, 4 Nov). `fallback` False: a failed Gemini call fails, Claude does not
        search instead (Google's copy is worth a few cents only from Google). `required`
        (AI-MIX-04): the list the answer must hold at least one item in (/update's "tips");
        a Gemini answer without one counts as a failed call."""
        check_cost(stage, self.config)
        model = self.model(stage)
        if gemini_model and is_gemini(model) and is_gemini(gemini_model):
            model = gemini_model
        if is_gemini(model):
            why = self._gemini_paused(stage)
            if why:  # DeepSeek cannot search and Claude would spend its own cap: it waits
                raise LLMPausedError(why)
            try:
                raw, urls = self.gemini().complete_json_with_search(
                    stage, system, user, model=model, max_tokens=max_tokens,
                    thinking=thinking_for(stage, self.config, self.s), titles=titles)
                if required and not answer_items(raw, required):
                    keys = ", ".join(sorted(map(str, raw))) or "none"
                    raise LLMError(f"Gemini answer for {stage} had no {required} "
                                   f"(keys: {keys}; {len(urls)} search results)")
                if required and not urls:  # AI-MIX-04: no source can pass the check
                    raise LLMError(f"Gemini answer for {stage} had no search results "
                                   "(it did not search, or no result link was resolved)")
                return raw, urls
            except LLMError as exc:
                if not fallback:
                    raise
                model = self._failed(stage, model, exc)
        elif is_deepseek(model):
            model = self._fallback()
        check_cost(stage, self.config, CLAUDE)
        return self.claude.complete_json_with_search(stage, system, user,
                                                     max_tokens=max_tokens, max_uses=max_uses,
                                                     key=key, model=model, titles=titles)

    def batch_ok(self, stage: str) -> bool:
        """False when the stage runs on Gemini or DeepSeek: screen/batch.py then screens at
        once (both are cheaper at full price than the Claude batch)."""
        model = self.model(stage)
        return not (is_gemini(model) or is_deepseek(model))

    def submit_batch(
        self, stage: str, system: str, items: list[tuple[str, str]], *, max_tokens: int = 2000,
    ) -> str:
        check_cost(stage, self.config)
        if not self.batch_ok(stage):
            raise LLMError("the half-price batch needs a Claude model")
        check_cost(stage, self.config, CLAUDE)
        return self.claude.submit_batch(stage, system, items, max_tokens=max_tokens)

    def batch_status(self, batch_id: str) -> BatchStatus:
        return self.claude.batch_status(batch_id)

    def batch_results(self, batch_id: str, stage: str) -> dict[str, dict[str, Any] | str]:
        return self.claude.batch_results(batch_id, stage)


def rebuild_model(config: ConfigStore) -> str:
    """The Claude model of the "Rebuild with Claude" button (Config model.resume_rebuild)."""
    raw = str(config.get(REBUILD_MODEL_KEY) or DEFAULT_MODEL).split()
    model = raw[0] if raw else DEFAULT_MODEL
    return model if model.startswith("claude-") else DEFAULT_MODEL


def make_llm(s: Settings, config: ConfigStore) -> ModelRouter:
    """The client every part of the bot uses (needs ANTHROPIC_API_KEY, as before)."""
    return ModelRouter(s, config)


class FakeLLM:
    """Returns fixtures/llm/<stage>/<key>.json and records every call."""

    def __init__(self, base: Path = FIXTURES, default: dict[str, Any] | None = None):
        """`default` answers keys without a fixture (the fake bot uses {}: nothing stated)."""
        self.base = base
        self.default = default
        self.calls: list[dict[str, Any]] = []
        self.usage = Usage()  # stays empty: fixtures cost nothing
        self.batches: dict[str, tuple[str, str, list[tuple[str, str]]]] = {}
        self.batch_ended = True  # tests set False to see a batch still processing

    def complete_json(
        self, stage: str, system: str, user: str, *, max_tokens: int = 2000,
        key: str | None = None,
    ) -> dict[str, Any]:
        _check_stage(stage)
        self.calls.append({"stage": stage, "key": key, "system": system, "user": user})
        if not key:
            raise LLMError(f"FakeLLM needs a fixture key for stage {stage}")
        path = self.base / FIXTURE_DIR.get(stage, stage) / f"{key}.json"
        if not path.exists() and self.default is not None:
            return json.loads(json.dumps(self.default))
        if not path.exists():
            raise LLMError(f"FakeLLM has no fixture {stage}/{key}.json")
        return json.loads(path.read_text(encoding="utf-8"))

    def complete_json_with_search(
        self, stage: str, system: str, user: str, *, max_tokens: int = 4000,
        max_uses: int = 8, key: str | None = None, titles: dict[str, str] | None = None,
        **_router_only: Any,
    ) -> tuple[dict[str, Any], list[str]]:
        """fixtures/llm/<stage>/<key>.json holds {"reply": {...}, "search_urls": [...]},
        optionally "search_titles": {url: title}."""
        _check_stage(stage)
        if stage not in SEARCH_STAGES:
            raise LLMError(f"web search is not allowed for stage {stage}")
        self.calls.append({"stage": stage, "key": key, "system": system, "user": user,
                           "max_uses": max_uses, "search": True})
        path = self.base / stage / f"{key}.json"
        if not key or not path.exists():
            raise LLMError(f"FakeLLM has no fixture {stage}/{key}.json")
        data = json.loads(path.read_text(encoding="utf-8"))
        if titles is not None:
            titles.update(data.get("search_titles") or {})
        return data.get("reply") or {}, list(data.get("search_urls") or [])

    def submit_batch(
        self, stage: str, system: str, items: list[tuple[str, str]], *, max_tokens: int = 2000,
    ) -> str:
        _check_stage(stage)
        batch_id = f"fakebatch_{len(self.batches) + 1}"
        self.batches[batch_id] = (stage, system, list(items))
        return batch_id

    def batch_status(self, batch_id: str) -> BatchStatus:
        total = len(self.batches[batch_id][2])
        return BatchStatus(ended=self.batch_ended, done=total if self.batch_ended else 0,
                           total=total)

    def batch_results(self, batch_id: str, stage: str) -> dict[str, dict[str, Any] | str]:
        """Each key answers like complete_json would (fixture, default, or an error)."""
        _, system, items = self.batches[batch_id]
        out: dict[str, dict[str, Any] | str] = {}
        for key, user in items:
            try:
                out[key] = self.complete_json(stage, system, user, key=key)
            except LLMError as exc:
                out[key] = str(exc)
        return out
