"""RESUME-10 (14 Dec, Nord Security's case replayed): the plan left GitLab CI/CD out, the job's
keyword "GitLab CI" went into the table, and your own name came back next to it: one skill, two
names. Your name takes the keyword's place."""

from types import SimpleNamespace

from resume_helpers import master, plan

from jobengine.reference import Reference, Skill
from jobengine.resume.builder import place_keywords, plain_names, restore_items, tidy_rows

ROWS = [("Kubernetes", ["EKS", "kubeadm self-managed clusters", "Helm", "Docker"]),
        ("CI/CD", ["Jenkins", "GitLab CI/CD", "Azure DevOps Pipelines"]),
        ("Cloud (AWS)", ["EC2", "VPC", "IAM", "S3"]),
        ("Systems & Scripting", ["Bash", "Python"])]
MINE = SimpleNamespace(
    skills_main=[SimpleNamespace(label=n, items=tuple(i)) for n, i in ROWS], skills_also=[],
    all_items=lambda: [x for _n, items in ROWS for x in items])
REF = Reference([Skill("1", "GitLab CI", "Production", "CI/CD"),
                 Skill("2", "Kubernetes (kubeadm)", "Production", "Containers"),
                 Skill("3", "AWS IAM", "Production", "Cloud")], [], [])
KEYWORDS = ["GitLab CI", "Kubernetes (kubeadm)", "AWS IAM"]


def built(**changed):
    rows = [(n, list(changed.get(n.split("/")[0].split(" ")[0], i))) for n, i in ROWS]
    p = plan(master(), skills_main=rows, skills_also=[])
    plain_names(p, MINE)
    place_keywords(p, REF, KEYWORDS)
    tidy_rows(p, MINE)
    back = restore_items(p, MINE)
    return {r.label: list(r.items) for r in p.skills_main}, back


def test_a_skill_the_plan_left_out_is_said_once():
    rows, back = built(Kubernetes=["EKS", "Helm", "Docker"],
                       CI=["Jenkins", "Azure DevOps Pipelines"])
    assert sorted(rows["CI/CD"]) == ["Azure DevOps Pipelines", "GitLab CI/CD", "Jenkins"]
    assert sorted(rows["Kubernetes"]) == ["Docker", "EKS", "Helm",
                                          "kubeadm self-managed clusters"]
    assert back == {}  # it names a keyword of the job: fit() does not take it out again


def test_the_short_name_the_plan_wrote_too():
    rows, _back = built(Kubernetes=["EKS", "Kubernetes (kubeadm)", "Helm", "Docker"],
                        CI=["Jenkins", "GitLab CI", "Azure DevOps Pipelines"])
    assert rows["CI/CD"] == ["Jenkins", "GitLab CI/CD", "Azure DevOps Pipelines"]
    assert rows["Kubernetes"] == ["EKS", "kubeadm self-managed clusters", "Helm", "Docker"]


def test_the_jobs_longer_word_stays_and_other_skills_come_back():
    rows, back = built(Cloud=["EC2", "VPC", "IAM"])
    assert rows["Cloud (AWS)"] == ["EC2", "VPC", "AWS IAM", "S3"]
    assert back == {"Cloud (AWS)": ["S3"]}
