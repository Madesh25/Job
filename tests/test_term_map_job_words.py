"""ATS-02 (9 Dec retest, your choice a): OPP's resume reached 73%; "disaster recovery, high
availability, incident management" were called tools you do not have, although your Term Map
backs "High availability, disaster recovery, HA/DR". A Term Map row you tick "Use the job's
word" counts as yours, and the first build names the job's words."""

from jobengine.apply import cover
from jobengine.reference import Reference, Skill, TermRow
from jobengine.resume.builder import place_keywords
from jobengine.resume.models import Plan, PlanRow

HA = TermRow(row_id="tm-ha", jd_terms=("High availability", "disaster recovery", "HA/DR"),
             truthful_equivalent="multi-AZ HA topologies with RTO/RPO targets",
             status="Active", category="Cloud", use_job_words=True)
GO = TermRow(row_id="tm-go", jd_terms=("Go", "Golang"),
             truthful_equivalent="scripting and automation", status="Active",
             category="Scripting")  # not ticked: a tool you do not have
REF = Reference(skills=[Skill("1", "AWS", "Production", category="Cloud")],
                term_map=[HA, GO])
JD = ("You keep our platform running: high availability and disaster recovery on AWS, "
      "incident management, some Go.")


def test_only_ticked_rows_give_the_jobs_words():
    assert REF.job_word_terms(JD) == ["High availability", "disaster recovery"]
    assert "Go" not in REF.job_word_terms(JD)
    assert Reference(term_map=[HA.__class__(**{**HA.__dict__, "status": "Needs review"})]) \
        .job_word_terms(JD) == []  # only an Active row backs anything


def test_the_build_names_the_ticked_words():
    plan = Plan(skills_main=[PlanRow(label="Cloud (AWS)", items=["EC2", "VPC"])],
                skills_also=[])
    added = place_keywords(plan, REF, ["High availability", "disaster recovery", "Go"])
    assert added == ["High availability", "disaster recovery"]  # Go is never placed
    assert plan.forced_skills == []


def test_the_ats_line_counts_them_as_yours():
    resume = "AWS, EC2, VPC. High availability, disaster recovery. Incident response."
    terms = ["AWS", "High availability", "disaster recovery", "incident management", "Go"]
    line = cover.ats_line(terms, resume, yours=["AWS", "High availability",
                                                "disaster recovery"])
    assert "names 3 of the 5" in line
    assert "(incident management, Go)" in line  # only these are tools you do not have
