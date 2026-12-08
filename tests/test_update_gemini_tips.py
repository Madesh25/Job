"""AI-MIX-04 (8 Dec): /update new on gemini-3.5-flash-lite said "Research done: 0 tips to
review", nothing dropped and no error; Haiku found 8 tips on 7 Dec for the same prompt. An
answer without tips now goes to Haiku, and the tips are read under other names too."""

from datetime import date

from jobengine.config_store import ConfigStore
from jobengine.llm import DEFAULT_MODEL, ModelRouter, Usage, answer_items
from jobengine.settings import load_settings
from jobengine.strategy import runner
from jobengine.strategy.validate import parse_tips

GEMINI = "gemini-3.5-flash-lite"
TIP = {"tip": "Name the cloud you used in each bullet.", "category": "Resume",
       "countries": ["All"], "why": "Recruiters search for it.",
       "sources": ["https://example.com/a"]}


class Searcher:
    def __init__(self, raw, urls=("https://example.com/a",)):
        self.raw, self.urls, self.calls, self.usage = raw, list(urls), [], Usage()

    def complete_json_with_search(self, stage, system, user, **kw):
        self.calls.append((stage, kw.get("model")))
        return self.raw, self.urls


def router(gemini_raw):
    s = load_settings("prod", {"ANTHROPIC_API_KEY": "a", "GEMINI_API_KEY": "g"})
    claude, gemini = Searcher({"tips": [TIP]}), Searcher(gemini_raw)
    config = ConfigStore.from_values({"model.strategy": GEMINI, "model.people": GEMINI})
    llm = ModelRouter(s, config, claude=claude, gemini=gemini)
    return llm, claude, gemini


def test_an_empty_gemini_answer_goes_to_haiku():
    llm, claude, gemini = router({"tips": []})
    raw, _urls = llm.complete_json_with_search("strategy", "s", "u", required="tips")
    assert raw == {"tips": [TIP]}
    assert gemini.calls == [("strategy", GEMINI)]
    assert claude.calls == [("strategy", DEFAULT_MODEL)]
    assert llm.usage.fallbacks == 1


def test_an_answer_without_the_list_goes_to_haiku():
    llm, claude, _gemini = router({"summary": "I found nothing new."})
    llm.complete_json_with_search("strategy", "s", "u", required="tips")
    assert claude.calls == [("strategy", DEFAULT_MODEL)]


def test_tips_under_another_name_are_kept_on_gemini():
    llm, claude, _gemini = router({"recommendations": [TIP]})
    raw, _urls = llm.complete_json_with_search("strategy", "s", "u", required="tips")
    assert raw == {"recommendations": [TIP]} and claude.calls == []
    assert [t.tip for t in parse_tips(raw, 8)] == [TIP["tip"]]


def test_without_required_an_empty_answer_is_returned_as_before():
    llm, claude, _gemini = router({"people": []})
    assert llm.complete_json_with_search("people", "s", "u")[0] == {"people": []}
    assert claude.calls == []


def test_answer_items_reads_only_one_clear_list():
    assert answer_items({"tips": [1]}, "tips") == [1]
    assert answer_items({"tips": []}, "tips") == []
    assert answer_items({"tips": None, "other": [{"a": 1}]}, "tips") == []
    assert answer_items({"a": [{"x": 1}], "b": [{"y": 2}]}, "tips") == []
    assert answer_items({"a": [{"x": 1}], "b": ["text"]}, "tips") == [{"x": 1}]
    assert answer_items(None, "tips") == []


def test_a_tip_under_text_or_advice_is_read():
    raw = {"tips": [{"text": "Write the visa status in the summary.", "sources": ["u"]},
                    {"advice": "Apply within a week of posting."},
                    {"why": "no tip text at all"}]}
    assert [t.tip for t in parse_tips(raw, 8)] == ["Write the visa status in the summary.",
                                                   "Apply within a week of posting."]


def test_update_asks_for_tips():
    d = runner.fake_deps(load_settings("local", {}))
    d.today = lambda: date(2026, 12, 8)
    seen = {}
    real = d.llm

    def llm(config):
        inner = real(config)

        class Wrap:
            def complete_json_with_search(self, *a, **kw):
                seen.update(kw)
                kw.pop("required", None)
                return inner.complete_json_with_search(*a, **kw)

        return Wrap()

    d.llm = llm
    runner.run_update(d)
    assert seen["required"] == "tips"
