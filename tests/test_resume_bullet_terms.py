"""Which of the job's words go into the experience bullets.

RESUME-02 (10 and 14 Dec): the bullets were the same in every resume, because the AI was never
asked to use the job's words there. RESUME-11 (15 Dec, Aptiv version 2): asked to, it hung
tools on bullets that do not say you used them ("... Prometheus, Grafana ..., with Python")."""

import json

import pytest
from resume_helpers import master, plan
from test_resume_builder import JOB, make

from jobengine.reference import Reference
from jobengine.resume import bullet_words as words
from jobengine.resume.builder import build_resume
from jobengine.resume.gate import check
from jobengine.resume.plan import SYSTEM_PROMPT, JobContext, parse_plan, user_prompt

M = master()
REF = Reference.fake()
CTX = JobContext(page_id="p1", company="Vistula Cloud", role="DevOps Engineer",
                 country="Poland", jd="We use Terraform and Prometheus.")
MONITORING, PROVISIONING, MIGRATION = "j1b4", "j1b1", "j0b0"


def tail(bullet_id, text):
    return {"id": bullet_id, "text": M.bullet(bullet_id).text.rstrip(".") + f" {text}."}


def errors(edit, allowed):
    return check(M, plan(M, bullet_edits=[edit]), REF, allowed=allowed)


@pytest.mark.parametrize("bullet_id, text", [
    (MONITORING, "with Python"), (MIGRATION, "using Docker"), ("j0b3", "using Bash"),
    (PROVISIONING, "using Docker")])
def test_a_skill_the_bullet_does_not_name_stays_out(bullet_id, text):
    tool = text.split()[-1]
    assert REF.lookup(tool), "the case needs a skill you have"
    assert any(f"does not say you used {tool!r}" in e for e in errors(tail(bullet_id, text), {}))
    assert errors(tail(bullet_id, text), {bullet_id: [tool]}) == []  # you said it is true
    assert errors(tail(bullet_id, text), {"j2b0": [tool]})  # another bullet's word


def test_a_kind_of_what_the_bullet_names_may_go_in():
    assert errors(tail(PROVISIONING, "with infrastructure as code"), {}) == []
    assert errors(tail(PROVISIONING, "with configuration management"), {}) == []  # Ansible
    assert errors(tail(MONITORING, "for observability"), {}) == []
    assert errors(tail(MONITORING, "with infrastructure as code"), {})
    assert errors(tail(MIGRATION, "with container orchestration"), {})


def test_an_approved_resume_keeps_the_words_you_saw():
    assert errors(tail(MONITORING, "with Python"), None) == []


def test_the_prompt_gives_the_words_per_bullet():
    assert "job_terms_for_bullets" in SYSTEM_PROMPT
    data = json.loads(user_prompt(M, CTX, REF, job_terms={MONITORING: ["Observability"]})
                      .split("\n\n")[0])
    assert data["job_terms_for_bullets"] == {MONITORING: ["Observability"]}
    plain = json.loads(user_prompt(M, CTX, REF).split("\n\n")[0])
    assert "job_terms_for_bullets" not in plain


def test_only_words_a_bullet_backs_and_none_names_yet():
    terms = words.for_the_job(M, ["Observability", "Python", "Terraform"], REF, {})
    assert terms == {MONITORING: ["Observability"]}  # Terraform is in a bullet already
    assert words.for_the_job(M, ["Python"], REF, {MONITORING: ["Python"]}) == {
        MONITORING: ["Python"]}
    assert words.for_the_job(M, None, REF, {}) == {}


def test_your_list_in_config():
    raw = "EXAMPLE CORP 1: Docker, Helm; sample systems bullet 5: Python\nNobody 3: Go; oops"
    assert words.from_config(raw, M) == {MIGRATION: ["Docker", "Helm"], MONITORING: ["Python"]}
    assert words.from_config(None, M) == {}


@pytest.mark.parametrize("text, expected", [
    ("add Python to SAMPLE SYSTEMS bullet 5", {MONITORING: ["Python"]}),
    ("use Docker in the migration bullet", {words.ANY: ["Docker"]}),
    ("remove using Bash from EXAMPLE CORP bullet 4 and add Python to SAMPLE SYSTEMS bullet 5",
     {MONITORING: ["Python"]}),
    ("put Terraform first in the skills", {}),
    ("don't say Python in the monitoring bullet", {}),
    (None, {})])
def test_your_correction_allows_a_word(text, expected):
    assert words.from_correction(text, M, REF) == expected


def build(deps, answer, **kwargs):
    """A build whose AI always answers with these bullet edits. Returns it and the calls."""
    from jobengine.llm import FakeLLM

    class Fixed(FakeLLM):
        def complete_json(self, stage, system, user, **kw):
            sent.append(json.loads(user.split("\n\nJob description:")[0]))
            return {"bullet_edits": answer}

    sent = []
    llm = Fixed()
    deps.llm = lambda config: llm
    return build_resume(deps, JOB, force=True, **kwargs), sent


def test_the_build_leaves_out_what_the_bullet_does_not_back(tmp_path):
    deps, _ = make(tmp_path)
    python, observability = tail(MONITORING, "with Python"), tail(MONITORING, "for observability")
    out, sent = build(deps, [python], keywords=["Python", "Observability"])
    assert out.status == "built" and out.plan.bullet_edits == []
    assert sent[0]["job_terms_for_bullets"] == {MONITORING: ["Observability"]}
    out, _ = build(deps, [observability], keywords=["Observability"])
    assert [e.text for e in out.plan.bullet_edits] == [observability["text"]]


def test_a_word_you_asked_for_stays_in_later_versions(tmp_path):
    deps, _ = make(tmp_path)
    python = tail(MONITORING, "with Python")
    out, _ = build(deps, [python], correction="use Python in the monitoring bullet")
    assert out.plan.bullet_words == {MONITORING: ["Python"]}
    out, sent = build(deps, [python], correction="put Terraform first in the skills")
    assert [e.id for e in out.plan.bullet_edits] == [MONITORING]
    assert sent[0]["previous_plan"]["bullet_edits"] == [python]


def test_an_old_versions_words_are_not_shown_to_the_ai_again(tmp_path):
    deps, _ = make(tmp_path)
    python = tail(MONITORING, "with Python")
    build(deps, [python], correction="use Python in the monitoring bullet")
    body = next(iter(deps.resume_log.rows.values()))["body"]
    old = parse_plan(json.loads(body[1]), M)
    old.bullet_words = {}  # as every version before RESUME-11
    body[1] = json.dumps(old.to_json())
    out, sent = build(deps, [python])
    assert sent[0]["previous_plan"]["bullet_edits"] == [] and out.plan.bullet_edits == []
