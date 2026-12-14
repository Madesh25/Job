"""RESUME-02 (10 Dec, a resume per country; 14 Dec, Aptiv): the experience bullets were word
for word the same in every resume ("Experience: no words added"). The plans had "bullet_edits":
[] with no gate error: the AI was allowed to add the job's words to a bullet but never asked to,
nor told which of the job's words you have."""

import json

from resume_helpers import master
from test_resume_builder import JOB, make

from jobengine.reference import Reference
from jobengine.resume.builder import build_resume, bullet_terms
from jobengine.resume.plan import SYSTEM_PROMPT, JobContext, user_prompt

M = master()
REF = Reference.fake()
CTX = JobContext(page_id="p1", company="Vistula Cloud", role="DevOps Engineer",
                 country="Poland", jd="We use Terraform and Prometheus.")


def test_the_prompt_asks_for_the_jobs_words_in_the_bullets():
    assert "job_terms_for_bullets" in SYSTEM_PROMPT
    assert "Use 2 to 4 of them" in SYSTEM_PROMPT
    data = json.loads(user_prompt(M, CTX, REF, job_terms=["Terraform"]).split("\n\n")[0])
    assert data["job_terms_for_bullets"] == ["Terraform"]
    plain = json.loads(user_prompt(M, CTX, REF).split("\n\n")[0])
    assert "job_terms_for_bullets" not in plain  # no keywords: the prompt is as before


def test_only_words_no_bullet_names_yet():
    bullets = " ".join(b.text for b in M.bullets).casefold()
    named = next(w for w in ("kubernetes", "terraform", "helm", "linux") if w in bullets)
    terms = bullet_terms(M, [named.title(), "Grafana", "Grafana", "OpenTelemetry"])
    assert named.title() not in terms  # already in a bullet
    assert terms.count("Grafana") <= 1
    assert bullet_terms(M, None) == [] and bullet_terms(M, []) == []


def test_the_build_sends_them_to_the_ai(tmp_path):
    deps, _ = make(tmp_path)
    llm = deps.llm(None)
    deps.llm = lambda config: llm  # keep the one client, to read what it was sent
    build_resume(deps, JOB, keywords=["Grafana", "OpenTelemetry"])
    sent = [c for c in llm.calls if c["stage"] == "resume"]
    assert sent, "the build asked the AI for no plan"
    data = json.loads(sent[0]["user"].split("\n\nJob description:")[0])
    assert data["job_terms_for_bullets"] == bullet_terms(master(), ["Grafana", "OpenTelemetry"])
