"""RESUME-01 (10 Dec, a resume per country): the skills tables said "Linux (RHEL / Ubuntu),
..., Linux", "Cloud (AWS): EC2, VPC, IAM, ..., AWS, AWS IAM, AWS VPC", "Kubernetes:
Kubernetes, EKS, ..., Kubernetes (AKS)" and put "Azure (VNet, Azure Monitor)" in the CI/CD
row next to the Azure row. A skill the table already shows is not added again."""

from jobengine.apply import cover
from jobengine.reference import Reference, Skill
from jobengine.resume.builder import place_keywords, tidy_rows
from jobengine.resume.models import MasterResume, Plan, PlanRow, SkillRow

REF = Reference(skills=[Skill(str(n), name, "Production") for n, name in enumerate([
    "Linux", "AWS", "AWS IAM", "AWS VPC", "Kubernetes (AKS)", "Azure (VNet, Azure Monitor)",
    "GitLab", "Git", "GCP", "Kubernetes", "Azure DevOps", "CI/CD pipelines", "MinIO"])])

MAIN = [("Kubernetes", ("EKS", "kubeadm self-managed clusters", "Helm", "Docker")),
        ("Cloud (AWS)", ("EC2", "VPC", "IAM", "S3", "Route 53")),
        ("CI/CD", ("Jenkins", "GitLab CI/CD", "Azure DevOps Pipelines")),
        ("Observability", ("Prometheus", "Grafana", "GCP Cloud Monitoring")),
        ("Systems & Scripting", ("Linux (RHEL / Ubuntu)", "Bash", "Python"))]
ALSO = [("Azure", ("AKS", "VNet", "Azure Monitor"))]
MASTER = MasterResume(html="", frozen_html="", skills_main=[SkillRow(a, b) for a, b in MAIN],
                      skills_also=[SkillRow(a, b) for a, b in ALSO], subhead_html="",
                      bullets=[], companies=[], version="t")


def plan() -> Plan:
    return Plan(skills_main=[PlanRow(label=a, items=list(b)) for a, b in MAIN],
                skills_also=[PlanRow(label=a, items=list(b)) for a, b in ALSO])


def table(p: Plan) -> str:
    return "\n".join(f"{r.label}: {', '.join(r.items)}" for r in p.skills_main + p.skills_also)


SHOWN = ["Linux", "AWS", "Kubernetes (AKS)",
         "Azure (VNet, Azure Monitor)", "GitLab", "GCP", "Kubernetes", "Azure DevOps"]


def test_a_keyword_the_table_shows_is_not_added_again():
    p = plan()
    added = place_keywords(p, REF, [*SHOWN, "AWS IAM", "AWS VPC", "Git", "MinIO"])
    assert added == ["AWS IAM", "AWS VPC", "Git", "MinIO"]  # what the table did not show yet
    assert table(p).count("Linux") == 1
    # the long name takes the place of the short one, nothing is said twice
    assert p.skills_main[1].items == ["EC2", "AWS VPC", "AWS IAM", "S3", "Route 53"]


def test_leaving_them_out_never_lowers_the_ats_check():
    p = plan()
    place_keywords(p, REF, [*SHOWN, "AWS IAM", "AWS VPC"])
    assert all(cover._names(term, table(p)) for term in [*SHOWN, "AWS IAM", "AWS VPC"])


def test_the_models_own_repeats_go_but_yours_stay():
    p = plan()
    p.skills_main[1].items += ["AWS", "Route 53"]  # the AI wrote them in
    p.skills_main[4].items += ["Linux", "Git"]
    p.skills_main[2].items += ["Azure (VNet, Azure Monitor)"]
    p.skills_main[3].items += ["GCP"]
    p.skills_main[0].items += ["Kubernetes (AKS)"]
    p.forced_skills = ["Kubernetes (AKS)"]  # you asked for this one: it stays
    tidy_rows(p, MASTER)
    assert p.skills_main[1].items == ["EC2", "VPC", "IAM", "S3", "Route 53"]
    assert p.skills_main[3].items == ["Prometheus", "Grafana", "GCP Cloud Monitoring"]
    assert p.skills_main[0].items[-1] == "Kubernetes (AKS)"
    assert p.skills_main[4].items == ["Linux (RHEL / Ubuntu)", "Bash", "Python", "Git"]
    assert p.skills_main[2].items == ["Jenkins", "GitLab CI/CD", "Azure DevOps Pipelines"]
    assert [r.items for r in p.skills_also] == [["AKS", "VNet", "Azure Monitor"]]
