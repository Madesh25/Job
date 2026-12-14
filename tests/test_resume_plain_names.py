"""RESUME-06 (14 Dec, resume test): Funda's resume said "AWS EC2, AWS VPC, ..., EC2, VPC, ..."
and "On-call / incident response (Production)": the AI copied the names and levels of the
owned terms list, and your own short names came back next to them."""

from resume_helpers import master, plan

from jobengine.resume.builder import plain_names, restore_items, restore_rows, tidy_rows

M = master()


def rows(p):
    return {r.label: r.items for r in p.skills_main + p.skills_also}


def with_row(label, items, new_label=None):
    """The unchanged plan with one row's items replaced."""
    p = plan(M)
    row = next(r for r in p.skills_main + p.skills_also if r.label == label)
    row.items, row.label = list(items), new_label or label
    return p


def test_inventory_names_become_your_own_and_nothing_is_said_twice():
    own = rows(plan(M))["Cloud (AWS)"]
    p = with_row("Cloud (AWS)", [f"AWS {i}" for i in own])
    plain_names(p, M)
    assert rows(p)["Cloud (AWS)"] == own
    assert restore_rows(p, M) == {}
    tidy_rows(p, M)
    assert restore_items(p, M) == {}
    untouched = plan(M)
    tidy_rows(untouched, M)  # this Golden Master lists CloudWatch twice
    assert rows(p) == rows(untouched)


def test_one_name_for_two_of_your_skills():
    own = rows(plan(M))["Cloud (AWS)"]
    p = with_row("Cloud (AWS)", [f"AWS {own[0]} / {own[1]}", own[1], *own[2:]])
    plain_names(p, M)
    assert rows(p)["Cloud (AWS)"] == own


def test_the_level_never_stands_in_the_resume():
    p = with_row("Databases", ["PostgreSQL (Production)", "MySQL (Hands-on)",
                               "On-call / incident response (Production)"])
    plain_names(p, M)
    assert rows(p)["Databases"] == ["PostgreSQL", "MySQL", "On-call / incident response"]


def test_the_rows_own_word_before_the_brackets():
    own = rows(plan(M))["Kubernetes"]
    assert "EKS" in own
    p = with_row("Kubernetes", ["Kubernetes (EKS) (Hands-on)", *own])
    plain_names(p, M)
    assert sorted(rows(p)["Kubernetes"]) == sorted(own)


def test_a_renamed_row_and_the_short_name_of_a_longer_item():
    label, item = next((r.label, i) for r in M.skills_main + M.skills_also
                       for i in r.items if " (" in i)
    p = with_row(label, [item.partition(" (")[0]], new_label=f"{label} tools")
    plain_names(p, M)
    assert rows(p)[f"{label} tools"] == [item]


def test_names_that_say_more_stay():
    p = with_row("CI/CD", ["Jenkins", "GitHub Actions / Tekton"])
    plain_names(p, M)
    assert rows(p)["CI/CD"] == ["Jenkins", "GitHub Actions / Tekton"]
    # GKE is not a skill of this row: the job's way to write it stays.
    p = with_row("Kubernetes", ["EKS", "Kubernetes (GKE)"])
    plain_names(p, M)
    assert rows(p)["Kubernetes"] == ["EKS", "Kubernetes (GKE)"]


def test_the_start_of_one_of_your_skills_is_that_skill():
    """RESUME-08 (14 Dec, Westinghouse): "GitLab CI" next to "GitLab CI/CD", "Kubernetes
    (kubeadm)" next to "kubeadm self-managed clusters"."""
    p = with_row("Kubernetes", ["EKS", "Kubernetes (kubeadm)", "Helm", "Docker"])
    ci = next(r for r in p.skills_main if r.label == "CI/CD")
    ci.items = ["Jenkins", "GitLab", "Azure DevOps"]
    plain_names(p, M)
    assert rows(p)["Kubernetes"] == ["EKS", "kubeadm clusters", "Helm", "Docker"]
    assert rows(p)["CI/CD"] == ["Jenkins", "GitLab CI", "Azure DevOps Pipelines"]
    restore_items(p, M)
    said = [i for i in rows(p)["Kubernetes"] if "kubeadm" in i]
    assert said == ["kubeadm clusters"]


def test_a_cloud_or_the_rows_own_name_is_not_one_of_its_skills():
    p = with_row("Azure", ["Azure", "VNet"])
    plain_names(p, M)
    assert rows(p)["Azure"] == ["Azure", "VNet"]  # not "Azure Monitor"


def test_your_own_table_is_untouched():
    p = plan(M)
    plain_names(p, M)
    assert p == plan(M)
