"""AI-MIX-05 (8 Dec, MongoDB on deepseek-v4-flash): run 1 kept no requirement ("no
requirements found in the description"), run 2 wrote "major public cloud providers" as one
term, a gap although AWS is yours."""

from jobengine.llm import DEFAULT_MODEL, LLMError
from jobengine.reference import Reference
from jobengine.screen.extract import REQUIREMENTS_AGAIN, extract
from jobengine.screen.models import Extraction, Requirement
from jobengine.screen.tiering import build_matrix, gap_count

JD = ("About the role. You will run our platform. Requirements: 3+ years with Kubernetes. "
      "Experience with Terraform. Experience with one of the major public cloud providers "
      "(AWS, Google Cloud, Azure).")
EMPTY = {"mandatory_requirements": []}
TWO = {"mandatory_requirements": [
    {"text": "Kubernetes", "terms": ["Kubernetes"], "kind": "tool",
     "quote": "3+ years with Kubernetes"},
    {"text": "Terraform", "terms": ["Terraform"], "kind": "tool",
     "quote": "Experience with Terraform"}]}


class Llm:
    """Answers in turn; records each call's prompt and the model the router would use."""

    def __init__(self, *answers, model="deepseek-v4-flash", router=True):
        self.answers, self.calls, self._model = list(answers), [], model
        if router:
            self.overrides = {}

    def model(self, stage):
        return self.overrides.get(stage) or self._model

    def complete_json(self, stage, system, user, **kw):
        used = self.model(stage) if hasattr(self, "overrides") else self._model
        self.calls.append((used, user.endswith(REQUIREMENTS_AGAIN)))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def run(llm, full=True):
    ext, _dropped = extract(llm, title="DevOps Engineer", company="MongoDB", country="IE",
                            jd=JD, key="p1", full=full)
    return ext


def test_an_empty_table_is_asked_again_with_the_note():
    llm = Llm(EMPTY, TWO)
    assert len(run(llm).mandatory_requirements) == 2
    assert llm.calls == [("deepseek-v4-flash", False), ("deepseek-v4-flash", True)]


def test_still_empty_goes_to_haiku_once_and_the_override_is_undone():
    llm = Llm(EMPTY, EMPTY, TWO)
    assert len(run(llm).mandatory_requirements) == 2
    assert llm.calls == [("deepseek-v4-flash", False), ("deepseek-v4-flash", True),
                         (DEFAULT_MODEL, True)]
    assert llm.overrides == {}


def test_a_stage_on_claude_is_not_asked_on_haiku_again():
    llm = Llm(EMPTY, EMPTY, model="claude-haiku-4-5")
    assert run(llm).mandatory_requirements == []
    assert len(llm.calls) == 2


def test_a_snippet_is_asked_once():
    llm = Llm(EMPTY)
    run(llm, full=False)
    assert len(llm.calls) == 1


def test_enough_requirements_is_asked_once():
    llm = Llm(TWO)
    run(llm)
    assert len(llm.calls) == 1


def test_a_failed_second_ask_keeps_the_first_answer():
    llm = Llm(EMPTY, LLMError("DeepSeek call failed"), router=False)
    assert run(llm).mandatory_requirements == []
    assert len(llm.calls) == 2


def test_a_client_without_overrides_is_asked_twice_at_most():
    llm = Llm(EMPTY, EMPTY, router=False)
    run(llm)
    assert len(llm.calls) == 2


def test_public_cloud_providers_is_backed_by_your_best_cloud():
    ref = Reference.fake()
    for term in ("major public cloud providers", "Public cloud providers", "cloud platforms"):
        backing = ref.category_backing(term)
        assert backing is not None and backing.name == "AWS", term  # AWS Production
    e = Extraction(mandatory_requirements=[Requirement(
        text="major public cloud providers", terms=["major public cloud providers"],
        kind="practice", quote="major public cloud providers")])
    matrix = build_matrix(e, ref)
    assert [(m.strength, m.backing) for m in matrix] == [("Strong", "AWS")]
    assert gap_count(matrix) == 0
