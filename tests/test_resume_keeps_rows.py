"""RESUME-03 (14 Dec, full test): built resumes lost whole Golden Master rows (Nasdaq no Cloud
(GCP); StepStone and Motorola no Cloud (GCP) and no Databases; Booking.com no GitOps row and
only Oracle of the databases) and still said some skills twice ("ArgoCD" next to "Argo CD",
"CI/CD pipelines" inside the CI/CD row)."""

from resume_helpers import master, plan
from test_resume_render import FakeMeasure, edit

from jobengine.apply import cover
from jobengine.reference import Reference, Skill
from jobengine.resume.builder import (
    already_shown,
    place_keywords,
    restore_rows,
    rows_naming,
    tidy_rows,
)
from jobengine.resume.models import BulletEdit, Plan, PlanRow
from jobengine.resume.render import fit

M = master()
MAIN = [(r.label, list(r.items)) for r in M.skills_main]
ALSO = [(r.label, list(r.items)) for r in M.skills_also]


def without(*labels):
    return plan(M, skills_main=[r for r in MAIN if r[0] not in labels],
                skills_also=[r for r in ALSO if r[0] not in labels])


def rows(p):
    return {r.label: r.items for r in p.skills_main + p.skills_also}


def test_rows_the_ai_left_out_come_back_in_their_place():
    p = without("Cloud (GCP)", "Databases")
    back = restore_rows(p, M)
    assert list(back) == ["Cloud (GCP)", "Databases"]
    assert [r.label for r in p.skills_main] == [label for label, _ in MAIN]
    assert rows(p)["Databases"] == ["PostgreSQL", "MySQL", "Oracle", "MS SQL"]
    assert p.skills_main[-1].label == "Systems & Scripting"


def test_a_row_cut_to_less_than_half_gets_its_items_back():
    p = plan(M, skills_also=[("Azure", ["VNet"]), ("GitOps & Registry", ["Argo CD"]),
                             ("Databases", ["Oracle"])])
    back = restore_rows(p, M)
    assert back == {"Databases": ["PostgreSQL", "MySQL", "MS SQL"]}
    assert rows(p)["Databases"] == ["Oracle", "PostgreSQL", "MySQL", "MS SQL"]
    assert rows(p)["Azure"] == ["VNet"]  # half kept: the AI's choice for this job stands


def test_a_renamed_row_is_not_a_lost_one():
    p = plan(M, skills_main=[(("CI/CD Pipelines", ["Jenkins"]) if label == "CI/CD"
                              else (label, items)) for label, items in MAIN])
    restore_rows(p, M)
    labels = [r.label for r in p.skills_main]
    assert "CI/CD" not in labels and labels.count("CI/CD Pipelines") == 1
    assert rows(p)["CI/CD Pipelines"] == ["Jenkins", "GitLab CI", "Azure DevOps Pipelines"]


def test_a_row_your_correction_names_stays_out():
    p = without("Cloud (GCP)", "Databases")
    assert list(restore_rows(p, M, "remove the databases row")) == ["Cloud (GCP)"]
    p = without("Cloud (GCP)", "Databases")
    assert list(restore_rows(p, M, "Put Kubernetes first")) == ["Cloud (GCP)", "Databases"]


def test_an_item_the_plan_moved_goes_home_and_is_there_once():
    p = without("Azure")
    p.skills_also[0].items += ["VNet"]  # GitOps & Registry: Argo CD, Harbor, VNet
    assert restore_rows(p, M) == {"Azure": ["Azure Monitor"]}
    tidy_rows(p, M)
    assert rows(p)["Azure"] == ["Azure Monitor", "VNet"]
    assert rows(p)["GitOps & Registry"] == ["Argo CD", "Harbor"]


def test_no_room_takes_them_out_first_and_the_jobs_row_last():
    p = without("Cloud (GCP)", "Databases")
    bullet = M.bullets[0]
    p.bullet_edits = [BulletEdit(**edit(bullet.id, "on Kubernetes"))]
    back = restore_rows(p, M)
    needed = rows_naming(p, ["GCP"])
    assert needed == {"Cloud (GCP)"}
    full = fit(M, p, None, FakeMeasure(), 0, 1000, restored=back, needed=needed)
    assert full.steps == []  # room: every row stays
    over = full.measure.fill - 0.1
    tight = fit(M, p, None, FakeMeasure(), 0, over, restored=back, needed=needed)
    assert tight.steps == ["overflow: took Databases out again"]
    assert "Cloud (GCP)" in rows(tight.plan) and tight.plan.bullet_edits


def test_one_tool_in_two_spellings_is_shown_once():
    assert cover._names("ArgoCD", "GitOps: Argo CD, Harbor")
    assert cover._names("Argo CD", "GitOps: ArgoCD")
    assert cover._names("GitHub Actions", "Github-Actions")
    assert not cover._names("Golang", "Ready to go live")
    assert not cover._names("Azure DevOps", "Azure")
    ref = Reference(skills=[Skill("1", "ArgoCD", "Hands-on"), Skill("2", "Argo CD", "Hands-on"),
                            Skill("3", "CI/CD pipelines", "Hands-on")])
    p = Plan.unchanged(M)
    assert place_keywords(p, ref, ["ArgoCD", "CI/CD pipelines"]) == []
    p.skills_main[4].items.append("CI/CD pipelines")  # the AI wrote them in
    p.skills_main[-1].items.append("ArgoCD")
    tidy_rows(p, M)
    clean = Plan.unchanged(M)
    tidy_rows(clean, M)
    assert rows(p) == rows(clean)


def test_a_name_with_brackets_still_needs_each_part():
    p = Plan(skills_main=[PlanRow(label="Kubernetes", items=["EKS", "Helm"])], skills_also=[])
    assert not already_shown(p, "Kubernetes (AKS)")
    p.skills_main[0].items.append("AKS")
    assert already_shown(p, "Kubernetes (AKS)")
