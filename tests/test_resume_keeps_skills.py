"""RESUME-04 (14 Dec, resume test): the AI left out single skills of rows it kept (EY: kubeadm,
Windows Server, Oracle, MS SQL; IMC Trading: Azure DevOps Pipelines) although the page had
room. They come back at the end of their row, and go first when there is no room."""

from resume_helpers import master, plan
from test_resume_render import FakeMeasure, edit

from jobengine.resume.builder import merged_rows, restore_items, restore_rows, tidy_rows
from jobengine.resume.models import BulletEdit, PlanRow
from jobengine.resume.render import fit

M = master()
MAIN = [(r.label, list(r.items)) for r in M.skills_main]
ALSO = [(r.label, list(r.items)) for r in M.skills_also]


def cut(**items):
    """The unchanged plan without some items: cut(Databases=["Oracle"])."""
    drop = {i for names in items.values() for i in names}
    return plan(M, skills_main=[(n, [i for i in r if i not in drop]) for n, r in MAIN],
                skills_also=[(n, [i for i in r if i not in drop]) for n, r in ALSO])


def rows(p):
    return {r.label: r.items for r in p.skills_main + p.skills_also}


def test_single_skills_come_back_at_the_end_of_their_row():
    p = cut(Databases=["Oracle", "MS SQL"], CI=["Azure DevOps Pipelines"])
    assert restore_rows(p, M) == {}  # no whole row was lost
    back = restore_items(p, M)
    assert back == {"CI/CD": ["Azure DevOps Pipelines"], "Databases": ["Oracle", "MS SQL"]}
    assert rows(p)["Databases"] == ["PostgreSQL", "MySQL", "Oracle", "MS SQL"]
    again = {label: list(items) for label, items in rows(p).items()}
    tidy_rows(p, M)
    assert restore_items(p, M) == {} and rows(p).keys() == again.keys()


def test_a_renamed_row_gets_its_skill_back():
    p = cut(CI=["Azure DevOps Pipelines"])
    next(r for r in p.skills_main if r.label == "CI/CD").label = "CI/CD Pipelines"
    assert restore_items(p, M) == {"CI/CD Pipelines": ["Azure DevOps Pipelines"]}


def test_a_skill_the_table_still_shows_is_not_said_again():
    p = plan(M)
    row = next(r for r in p.skills_main if "IAM" in r.items)
    row.items[row.items.index("IAM")] = "AWS IAM"  # the job's way to write it
    assert restore_items(p, M) == {}
    assert "IAM" not in row.items


def test_what_you_took_out_stays_out():
    p = cut(Databases=["Oracle"])
    assert restore_items(p, M, "drop Oracle") == {}
    assert restore_items(p, M, "fewer databases") == {}
    # A later change does not bring it back: the version you change did not show it either.
    assert restore_items(p, M, "put Terraform first", previous=cut(Databases=["Oracle"])) == {}
    assert restore_items(p, M, "put Terraform first", previous=plan(M)) == {
        "Databases": ["Oracle"]}


def test_no_room_takes_the_single_skills_out_before_anything_else():
    p = plan(M, skills_also=[(n, [i for i in r if i != "Oracle"]) for n, r in ALSO
                             if n != "Azure"])
    bullet = M.bullets[0]
    p.bullet_edits = [BulletEdit(**edit(bullet.id, "on Kubernetes"))]
    restored = restore_rows(p, M)
    singles = restore_items(p, M)
    assert list(restored) == ["Azure"] and singles == {"Databases": ["Oracle"]}
    back = merged_rows(restored, singles)
    full = fit(M, p, None, FakeMeasure(), 0, 1000, restored=back)
    assert full.steps == [] and "Oracle" in rows(full.plan)["Databases"]
    tight = fit(M, p, None, FakeMeasure(), 0, full.measure.fill - 0.01, restored=back)
    assert tight.steps[0] == "overflow: took Databases out again"
    assert "Azure" in rows(tight.plan) and tight.plan.bullet_edits


def test_a_row_restored_in_part_and_whole_is_one_entry():
    assert merged_rows({"A": ["1"], "B": ["2"]}, {"A": ["3"]}) == {"B": ["2"], "A": ["1", "3"]}
    assert merged_rows({}, {}) == {}


def test_a_row_the_plan_does_not_have_is_not_made_here():
    p = plan(M, skills_also=[r for r in ALSO if r[0] != "Databases"])
    assert restore_items(p, M, "remove the databases row") == {}
    assert all(isinstance(r, PlanRow) and r.label != "Databases" for r in p.skills_also)
