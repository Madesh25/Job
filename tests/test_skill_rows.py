"""ATS-04 (14 Dec, full test): "Container orchestration" (Nasdaq, Motorola) and "Configuration
management" (Booking.com) stood under Systems & Scripting, not next to Kubernetes and Ansible:
the Term Map has rows for both words. "GCP" stood in the Cloud (AWS) row (StepStone), "Dremio,
Hadoop" under Systems & Scripting (IMC Trading)."""

from jobengine.reference import Reference, Skill, TermRow
from jobengine.resume.builder import place_keywords, rehome
from jobengine.resume.models import MasterResume, Plan, PlanRow, SkillRow

REF = Reference(
    skills=[Skill(str(n), name, "Production", category=kind) for n, (name, kind) in enumerate([
        ("Kubernetes", "Containers"), ("Docker", "Containers"), ("Helm", "Containers"),
        ("Ansible", "IaC"), ("Terraform", "IaC"), ("Bash", "Scripting"), ("Python", "Scripting"),
        ("AWS", "Cloud"), ("GCP", "Cloud"), ("Dremio", "Data"), ("Hadoop", "Data"),
        ("Kafka", "Data"), ("Airflow", "Data"), ("MariaDB", "Databases"),
        ("Perl", None), ("Proxmox", "OS/Virtualisation")])],
    term_map=[
        TermRow("t1", ("Containerisation", "container orchestration"), "Kubernetes", "Active"),
        TermRow("t2", ("Configuration management", "Chef", "Puppet", "SaltStack"), "Ansible",
                "Active")])
MAIN = [("Kubernetes", ("Kubernetes", "Helm", "Docker")),
        ("Cloud (AWS)", ("EC2", "VPC", "IAM")),
        ("Infrastructure as Code", ("Terraform", "Ansible")),
        ("Systems & Scripting", ("Linux", "Bash", "Python")),
        ("Observability", ("Prometheus", "Grafana"))]
ALSO = [("GitOps & Registry", ("Argo CD", "Harbor")), ("Databases", ("PostgreSQL", "MySQL"))]
MASTER = MasterResume(html="", frozen_html="", skills_main=[SkillRow(a, b) for a, b in MAIN],
                      skills_also=[SkillRow(a, b) for a, b in ALSO], subhead_html="",
                      bullets=[], companies=[], version="t")


def plan() -> Plan:
    return Plan(skills_main=[PlanRow(label=a, items=list(b)) for a, b in MAIN],
                skills_also=[PlanRow(label=a, items=list(b)) for a, b in ALSO])


def rows(p: Plan) -> dict[str, list[str]]:
    return {r.label: r.items for r in p.skills_main + p.skills_also}


def test_kind_words_go_next_to_their_skills_with_the_term_map_rows_too():
    p = plan()
    words = ["Container orchestration", "Configuration management"]
    assert place_keywords(p, REF, words) == words
    assert rows(p)["Kubernetes"][-1] == "Container orchestration"
    assert rows(p)["Infrastructure as Code"][-1] == "Configuration management"
    assert rows(p)["Systems & Scripting"] == ["Linux", "Bash", "Python"]


def test_data_tools_go_to_the_databases_row():
    p = plan()
    place_keywords(p, REF, ["Dremio", "Hadoop", "Kafka", "Airflow", "MariaDB"])
    assert rows(p)["Databases"] == ["PostgreSQL", "MySQL", "Dremio", "Hadoop", "MariaDB"]
    # RESUME-13 (29 Dec, Kaizo): Kafka and Airflow are Data skills, but no databases
    assert rows(p)["Systems & Scripting"][-2:] == ["Kafka", "Airflow"]


def test_a_cloud_never_goes_into_another_clouds_row():
    p = plan()
    place_keywords(p, REF, ["GCP"])
    assert "GCP" not in rows(p)["Cloud (AWS)"]
    p = plan()
    p.skills_also.append(PlanRow(label="Cloud (GCP)", items=["GKE"]))
    p.skills_main[1].items.append("GCP")  # the AI put it there
    rehome(p, MASTER, REF)
    assert rows(p)["Cloud (AWS)"] == ["EC2", "VPC", "IAM"]
    assert rows(p)["Cloud (GCP)"] == ["GKE", "GCP"]


def test_what_the_ai_put_under_systems_goes_where_it_belongs():
    p = plan()
    p.skills_main[3].items += ["Dremio", "Container orchestration", "Perl", "Proxmox"]
    rehome(p, MASTER, REF)
    assert rows(p)["Databases"][-1] == "Dremio"
    assert rows(p)["Kubernetes"][-1] == "Container orchestration"
    assert rows(p)["Systems & Scripting"] == ["Linux", "Bash", "Python", "Perl", "Proxmox"]


def test_a_skill_you_asked_for_stays_where_it_is():
    p = plan()
    p.skills_main[3].items.append("Kafka")
    p.forced_skills = ["Kafka"]
    rehome(p, MASTER, REF)
    assert rows(p)["Systems & Scripting"][-1] == "Kafka"


def test_no_row_of_its_own_means_systems_and_scripting_not_the_last_row():
    p = plan()
    place_keywords(p, REF, ["Perl"])
    assert rows(p)["Systems & Scripting"][-1] == "Perl"
    assert rows(p)["Observability"] == ["Prometheus", "Grafana"]
