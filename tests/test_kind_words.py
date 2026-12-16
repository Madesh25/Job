"""ATS-03 (10 Dec, a resume per country): the ATS check was 68% (StepStone IE), 75%
(Booking.com NL) and 73% (Motorola PL). Among the "tools you do not have": "container
orchestration" (your Kubernetes), "configuration management" (your Ansible) and "scripting
and automation" (your Bash and Python). Screening counted these kinds as yours; the resume
never named them. Now the first build names them, next to the skills they are."""

from jobengine.apply import cover
from jobengine.reference import Reference, Skill, kind_word
from jobengine.resume import gate
from jobengine.resume.builder import place_keywords
from jobengine.resume.models import MasterResume, Plan, PlanRow, SkillRow

REF = Reference(skills=[
    Skill("1", "Kubernetes", "Production", category="Containers"),
    Skill("2", "Docker", "Production", category="Containers"),
    Skill("3", "Helm", "Production", category="Containers"),
    Skill("4", "Ansible", "Production", category="IaC"),
    Skill("5", "Terraform", "Production", category="IaC"),
    Skill("6", "Bash", "Production", category="Scripting"),
    Skill("7", "Python", "Production", category="Scripting"),
    Skill("8", "AWS", "Production", category="Cloud"),
    Skill("9", "Istio", "Learning", category="Containers")])
JOB = ["container orchestration", "configuration management", "scripting and automation",
       "chef", "puppet", "least privilege"]
MAIN = [("Kubernetes", ("Kubernetes", "Helm", "Docker")),
        ("Cloud (AWS)", ("EC2", "VPC", "IAM")),
        ("Infrastructure as Code", ("Terraform", "Ansible")),
        ("Systems & Scripting", ("Linux", "Bash", "Python"))]
MASTER = MasterResume(html="", frozen_html="", skills_main=[SkillRow(a, b) for a, b in MAIN],
                      skills_also=[SkillRow("Also", ("Argo CD",))], subhead_html="",
                      bullets=[], companies=[], version="t")


def plan() -> Plan:
    return Plan(skills_main=[PlanRow(label=a, items=list(b)) for a, b in MAIN],
                skills_also=[PlanRow(label="Also", items=["Argo CD"])])


def test_the_jobs_kind_words_that_your_skills_are():
    assert REF.kind_words(JOB) == ["Container orchestration", "Configuration management",
                                   "Scripting and automation"]
    assert REF.owns_word("container orchestration")
    assert not REF.owns_word("Chef") and not REF.owns_word("least privilege")
    only_learning = Reference(skills=[Skill("9", "Istio", "Learning", category="Containers")])
    assert only_learning.kind_words(JOB) == []  # a Learning skill backs no kind


def test_the_build_names_them_next_to_their_skills():
    p = plan()
    added = place_keywords(p, REF, REF.kind_words(JOB))
    assert added == ["Container orchestration", "Configuration management",
                     "Scripting and automation"]
    rows = {r.label: r.items for r in p.skills_main}
    assert rows["Kubernetes"][-1] == "Container orchestration"
    assert rows["Infrastructure as Code"][-1] == "Configuration management"
    assert rows["Systems & Scripting"][-1] == "Scripting and automation"
    assert not [e for e in gate.skill_errors(MASTER, p, REF) if "orchestration" in e
                or "Configuration" in e or "Scripting and" in e]


def test_the_ats_check_counts_them_and_names_only_real_gaps():
    p = plan()
    place_keywords(p, REF, REF.kind_words(JOB))
    resume = "\n".join(f"{r.label}: {', '.join(r.items)}" for r in p.skills_main)
    line = cover.ats_line(JOB, resume, yours=REF.kind_words(JOB))
    assert "names 3 of the 6" in line
    assert "(Chef, Puppet, least privilege)" in line


def test_kind_words_read_as_a_resume_writes_them():
    assert kind_word("ci cd pipelines") == "CI/CD pipelines"
    assert kind_word("iac") == "IaC"
    assert kind_word("configuration management") == "Configuration management"
