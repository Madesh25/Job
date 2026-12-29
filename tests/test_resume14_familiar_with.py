"""RESUME-14 (29 Dec, your rule): "If I know Kubernetes I know OpenShift ... Similar things like
this need no approval." The job's similar tools stand in one row, "Familiar with", and nowhere
else in the resume."""

from dataclasses import replace

import pytest
from test_resume_builder import JOB, make

from jobengine.apply import form_ai
from jobengine.apply.form_bot import Answer, Field
from jobengine.reference import Reference, Skill, TermRow, similar_groups
from jobengine.resume import builder, gate
from jobengine.resume.builder import build_resume
from jobengine.resume.models import Bullet, MasterResume, Plan, PlanRow, SkillRow
from jobengine.resume.plan import JobContext, owned_terms
from jobengine.screen.models import Extraction, Requirement
from jobengine.screen.tiering import build_matrix
from jobengine.settings import load_settings
from jobengine.sweep.rank import Ranker

GROUPS = similar_groups(load_settings("local", {}))
NAMES = [("Kubernetes", "Containers"), ("Linux", "OS/Virtualisation"), ("Terraform", "IaC"),
         ("Prometheus", "Monitoring"), ("Jenkins", "CI/CD"), ("Ansible", "IaC")]
ROWS = [TermRow("t1", ("OpenShift", "Rancher"), "Kubernetes", "Active",
                notes="Never claim OpenShift or Rancher by name"),
        TermRow("t2", ("PowerShell",), "(none)", "Needs review"),
        TermRow("t3", ("Service mesh", "Istio"), "(none)", "Active", notes="NO honest adjacency")]


def ref(*more, skills=NAMES, rows=ROWS, groups=GROUPS):
    return Reference(skills=[Skill(str(n), a, "Production", category=c)
                             for n, (a, c) in enumerate([*skills, *more])],
                     term_map=list(rows), similar=list(groups))


MAIN = [("Kubernetes", ("Kubernetes", "Helm")), ("Infrastructure as Code", ("Terraform",)),
        ("Systems & Scripting", ("Linux", "Bash")), ("Observability", ("Prometheus",)),
        ("CI/CD", ("Jenkins",))]
MASTER = MasterResume(html="", frozen_html="", skills_main=[SkillRow(a, b) for a, b in MAIN],
                      skills_also=[SkillRow("Databases", ("Oracle",))], subhead_html="",
                      bullets=[Bullet("j0b0", 0, "x", "Ran Kubernetes clusters.")],
                      companies=["x"], version="t")


def plan():
    return Plan(skills_main=[PlanRow(label=a, items=list(b)) for a, b in MAIN],
                skills_also=[PlanRow(label="Databases", items=["Oracle"])])


def job(jd, role="Cloud Engineer"):
    return JobContext(page_id="p", company="Dune", role=role, country="Poland", jd=jd)


def familiar(jd, p=None, reference=None, **kw):
    p = p or plan()
    builder.set_familiar(p, MASTER, reference or ref(), job(jd, **kw))
    row = gate.familiar_row(p)
    return row.items if row else []


# ----------------------------------------------------------------------- the row

def test_the_jobs_similar_tools_are_one_row():
    assert familiar("Kubernetes, OpenShift, PowerShell and ServiceNow.") == [
        "OpenShift", "PowerShell"]
    assert familiar("Kubernetes and Terraform on AWS.") == []  # names none of them


def test_four_at_most_the_most_important_first():
    jd = "Datadog, Splunk, Kibana, Chef. Pulumi. We love Pulumi."
    assert familiar(jd, role="OpenShift Engineer") == ["OpenShift", "Pulumi", "Datadog",
                                                       "Splunk"]


def test_only_beside_a_skill_the_resume_shows():
    assert familiar("Chef and Puppet") == []  # Ansible is yours, but not in this resume
    assert familiar("DB2 and OpenShift") == ["OpenShift"]  # no MySQL among the skills


def test_a_tool_you_have_is_a_skill_not_a_similar_one():
    mine = ref(("Datadog", "Monitoring"))
    assert familiar("Datadog and Splunk", reference=mine) == ["Splunk"]
    assert mine.lookup("Datadog").kind == "skill"


def test_never_in_a_main_row_or_a_bullet():
    p = plan()
    p.skills_main[0].items.append("OpenShift")  # the AI put it there
    assert familiar("OpenShift", p) == ["OpenShift"]
    assert p.skills_main[0].items == ["Kubernetes", "Helm"]
    assert gate.skill_errors(MASTER, p, ref()) == []
    p.skills_main[0].items.append("Rancher")
    [error] = gate.skill_errors(MASTER, p, ref())
    assert "goes under 'Familiar with' only" in error
    p = plan()
    p.skills_also.append(PlanRow(label=gate.FAMILIAR, items=["Istio"]))
    assert "'Istio' is not similar" in gate.skill_errors(MASTER, p, ref())[0]


def test_a_skill_you_added_yourself_stays_where_it_is():
    p = plan()
    p.skills_main[0].items.append("OpenShift")
    p.forced_skills = ["OpenShift"]
    assert familiar("OpenShift", p) == [] and "OpenShift" in p.skills_main[0].items


def test_you_can_take_the_row_out():
    p = plan()
    builder.set_familiar(p, MASTER, ref(), job("OpenShift"), "remove the Familiar with row")
    assert gate.familiar_row(p) is None


def test_languages_and_certificates_are_never_similar():
    r = ref(groups=[(("Linux",), ("Go", "Java", "AZ-900", "PowerShell"))])
    assert r.similar_names() == ["PowerShell"]


def test_your_term_map_ticks_replace_the_list():
    r = ref(rows=[TermRow("t1", ("Rancher",), "Kubernetes", "Active", similar=True)])
    assert r.similar_names() == ["Rancher"]


# ------------------------------------------------------------------ screening and cards

def test_it_is_transferable_and_no_gap():
    ext = Extraction(mandatory_requirements=[
        Requirement(text=t, terms=[t], kind="tool", quote=t)
        for t in ("OpenShift", "PowerShell", "Istio")])
    from jobengine.screen.gates import unbacked_tools

    got = {i.text: (i.strength, i.backing) for i in build_matrix(ext, ref())}
    assert got == {"OpenShift": ("Transferable", "Kubernetes"),
                   "PowerShell": ("Transferable", "Linux"), "Istio": ("Gap", None)}
    assert unbacked_tools(ext, ref()) == ["Istio"]


def test_the_ats_check_keeps_its_total():
    text = "Kubernetes, OpenShift, PowerShell, Istio"
    old, new = (Ranker(r).match_text(text) for r in (ref(groups=[]), ref()))
    assert len([*old[0], *old[1]]) == len([*new[0], *new[1]]) == 4
    assert sorted(new[1]) == ["istio"]


def test_the_ai_is_not_told_that_you_own_them():
    assert "OpenShift" not in str(owned_terms(ref()))
    assert not ref().owns_word("OpenShift")


# ---------------------------------------------------------------------------- forms

class Llm:
    def __init__(self, answer):
        self.answer, self.seen = answer, ""

    def complete_json(self, stage, system, user, **kw):
        self.seen = user.split("QUESTIONS", 1)[1]
        return {"answers": [{"n": 1, "answer": self.answer}]}


def test_a_form_question_about_a_similar_tool_is_left_to_you():
    ctx = form_ai.Context(facts={}, profile={}, saved=[], skills=["Kubernetes (Production)"],
                          resume="Kubernetes", similar=ref().similar_names())
    asked = Answer(Field("0", "text", "How many years of OpenShift?"), note="no answer yet")
    other = Answer(Field("1", "text", "What do you like about our stack?"),
                   note="no answer yet")
    llm = Llm("I ran OpenShift in production.")
    assert form_ai.fill(llm, [asked, other], ctx) == 0
    assert asked.value is None and "OpenShift, which you know only through" in asked.note
    assert "How many years of OpenShift" not in llm.seen
    assert "claims OpenShift" in other.note and other.value is None


# ------------------------------------------------------------------------ a whole build

def test_a_built_resume_has_the_row_and_the_preview_says_it(tmp_path):
    deps, _renders = make(tmp_path)
    base = Reference.fake()
    deps = replace(deps, reference=lambda: Reference(base.skills, base.term_map, base.companies,
                                                     GROUPS))
    body = deps.jobs.rows[JOB]["body"]
    end = next(i for i, b in enumerate(body) if b.startswith("Screening ("))
    body[end - 1] += " You also know OpenShift and PowerShell."
    out = build_resume(deps, JOB)
    assert out.status == "built", out.message
    assert gate.familiar_row(out.plan).items == ["OpenShift", "PowerShell"]
    line = "Familiar with (similar to your skills): OpenShift, PowerShell"
    assert line in out.caption and line in out.changes
    assert "+OpenShift" not in str(out.changes)
    again = build_resume(deps, JOB, correction="move Helm first", force=True)
    assert again.status == "built", again.message
    assert gate.familiar_row(again.plan).items == ["OpenShift", "PowerShell"]


@pytest.mark.parametrize("skill", ["Kubernetes", "Linux", "Terraform"])
def test_every_group_of_the_list_is_read(skill):
    assert any(skill in skills and tools for skills, tools in GROUPS)
