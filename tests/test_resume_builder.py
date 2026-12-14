import dataclasses
import json
import os
from types import SimpleNamespace

import pytest

from jobengine.llm import FakeLLM
from jobengine.resume import builder
from jobengine.resume.builder import (
    APPLY_TEXT,
    NEWER_TEXT,
    build_resume,
    fake_deps,
    finalise,
    find_log_by_ref,
    mark_applied,
)
from jobengine.resume.models import Measure
from jobengine.resume.sections import NO_CERT_DATE, PROJECTS_REFUSED, fake_rows
from jobengine.settings import ROOT_DIR, load_settings

JOB = "fixture-clean-pl"
LINKS = ["mailto:alex@example.com", "tel:+15550100000", "https://alex.example.com",
         "https://github.com/alex-example", "https://www.linkedin.com/in/alex-example/"]
TAILOR = ROOT_DIR / "fixtures" / "llm" / "tailor"


class Renders:
    def __init__(self, fill=91.0):
        self.fill = fill
        self.htmls = []

    def render(self, html):
        self.htmls.append(html)
        return b"%PDF-fake " + str(len(self.htmls)).encode()

    def measure(self, html):
        return Measure(pages=1, fill=self.fill, text="", links=LINKS, fonts={"Lato"})


def make(tmp_path, env="local", **environ):
    s = load_settings(env, environ)
    deps = fake_deps(s, out_dir=tmp_path)
    renders = Renders()
    deps.render, deps.measure = renders.render, renders.measure
    return deps, renders


@pytest.fixture
def deps(tmp_path):
    return make(tmp_path)[0]


def test_build_writes_resume_log_row_and_updates_job(deps):
    out = build_resume(deps, JOB)
    assert out.status == "built" and out.revision == 1
    row = deps.resume_log.get(out.log_id)
    assert row["Resume name"] == "Alex_Devops_VistulaCloud.pdf r1"
    assert row["Job"] == [JOB] and row["Revision"] == 1 and row["Approved"] is False
    assert row["Page fill"] == "91.0%"
    assert row["Engine version"].startswith("V16 gm:") and len(row["Engine version"]) == 15
    assert row["Diff score"].startswith("+8 words in 3 bullets, ")
    assert row["Summary focus"] == "unchanged"
    assert row["Evidence used"] == ["ev-eks-migration", "ev-pipelines"]
    body = deps.resume_log.read_body(out.log_id)
    assert body[0] == "Plan" and json.loads(body[1])["skills_main"][0]["label"] == "Kubernetes"
    assert "Changes" in body and "skills: +GitHub Actions" in body
    assert "skills: -MS SQL" not in body  # RESUME-04: the page has room, so it came back
    assert body[-2:] == ["Gaps reported", "Istio"]
    job = deps.jobs.rows[JOB]
    assert job["Status"] == "Resume built" and job["Resume"] == [out.log_id]


def test_caption(deps):
    out = build_resume(deps, JOB)
    assert out.caption == "\n".join([
        "Resume for Vistula Cloud, DevOps Engineer (version 1)",
        "One page, 91.0% full (the target is 88 to 96%)",
        "",
        "Skills",
        "- Added: GitHub Actions",
        "- Renamed: CI/CD -> CI/CD Pipelines",
        "- Moved: GitOps & Registry row to main table; Cloud (GCP) row to Also worked with",
        "",
        "Experience: 8 words added in 3 bullets",
        '- EXAMPLE CORP bullet 1: "cloud" -> "Kubernetes"; added "on AWS,"',
        '- EXAMPLE CORP bullet 4: added "Kubernetes"; added "GitLab CI"',
        '- SAMPLE SYSTEMS bullet 2: added "with EKS,"',
        "",
        "Not in your skills (saved to the job's Gaps, see /gaps): Istio",
        "Ref RL-00000001",
        "Reply to this message to change something, or tap a button.",
    ])
    # The reported gap is saved on the job for /gaps.
    assert "Istio" in deps.jobs.rows[JOB]["Gaps"]


def test_caption_is_cut_to_telegram_limit():
    from types import SimpleNamespace as NS

    from jobengine.resume import gate as g
    from jobengine.resume.builder import caption

    notes = [f"COMPANY bullet {i}: added \"{'x' * 40}\"" for i in range(30)]
    changes = g.Changes(words=40, bullets=30, skills=["-A"], bullet_notes=notes)
    plan = NS(gaps_reported=[], forced_skills=[])
    text = caption(1, {"Company": "C", "Role": "R"}, 90.0, changes, plan, "a" * 32)
    assert len(text) <= 1024
    assert "- ... (full list in Resume Log)" in text
    assert text.endswith("Reply to this message to change something, or tap a button.")


def test_merge_gaps_adds_each_gap_once():
    from jobengine.resume.builder import merge_gaps

    assert merge_gaps("Istio, Go", ["go", "PowerShell"]) == "Istio; Go; PowerShell"
    assert merge_gaps(None, ["PowerShell"]) == "PowerShell"
    assert merge_gaps("", []) == ""


def test_second_approve_shows_existing_build(deps):
    first = build_resume(deps, JOB)
    again = build_resume(deps, JOB)
    assert again.status == "existing" and again.log_id == first.log_id
    assert len(deps.resume_log.rows) == 1


def test_correction_builds_revision_two(deps):
    llm = FakeLLM(default={})
    deps.llm = lambda config: llm
    build_resume(deps, JOB)
    out = build_resume(deps, JOB, correction="drop Oracle", force=True)
    assert out.status == "built" and out.revision == 2
    assert "Oracle" in out.caption.split("- Removed: ")[1].splitlines()[0]
    prompt = llm.calls[-1]["user"]
    assert "drop Oracle" in prompt and "previous_plan" in prompt
    assert deps.jobs.rows[JOB]["Resume"] == [f"{n:08x}-0000-4000-8000-{n:012x}" for n in (1, 2)]


def test_refused_correction_builds_nothing(deps):
    build_resume(deps, JOB)
    build_resume(deps, JOB, force=True)
    out = build_resume(deps, JOB, correction="add Istio", force=True)  # r3 fixture refuses
    assert out.status == "correction_refused"
    assert out.message.startswith("Correction not applied: Istio is not in Skills Inventory")
    assert out.message.endswith("learn it before the interview.")
    assert len(deps.resume_log.rows) == 2


@pytest.mark.parametrize("job, text", [
    ("fixture-skip", "its verdict is Skip"),
    ("fixture-new", "its Status is New"),
    ("missing", "No Job Opportunities row missing"),
])
def test_skip_and_unapproved_jobs_are_refused(deps, job, text):
    out = build_resume(deps, job)
    assert out.status == "refused" and text in out.message
    assert deps.resume_log.rows == {}


def test_gate_failure_retries_then_leaves_out_the_broken_parts(deps, tmp_path):
    (tmp_path / "llm" / "tailor").mkdir(parents=True)
    bad = (TAILOR / "plan_unbacked_skill.json").read_text(encoding="utf-8")
    for key in (f"{JOB}-r1", f"{JOB}-r1-a1", f"{JOB}-r1-a2"):
        (tmp_path / "llm" / "tailor" / f"{key}.json").write_text(bad, encoding="utf-8")
    llm = FakeLLM(tmp_path / "llm")
    deps.llm = lambda config: llm
    out = build_resume(deps, JOB)
    assert len(llm.calls) == 3
    assert "gate_errors_to_fix" in llm.calls[1]["user"]
    # The unbacked skill (Istio) is left out; P7 (4 Dec): the rest of the skills changes stay,
    # and the note names the rule.
    assert out.status == "built"
    assert "Istio" not in str(out.plan.skills_main + out.plan.skills_also)
    left = next(line for line in out.changes if line.startswith("Left out (broke a rule): "))
    assert "skills items that broke a rule ('Istio' is not backed by Skills Inventory" in left
    assert deps.jobs.rows[JOB]["Status"] == "Resume built"


def test_salvage_drops_only_the_broken_bullet_edits():
    from jobengine.resume.builder import salvage
    from jobengine.resume.models import BulletEdit, Plan, PlanRow

    master = SimpleNamespace()
    plan = Plan(skills_main=[PlanRow(label="A", items=["x"])], skills_also=[],
                bullet_edits=[BulletEdit(id="j0b0", text="bad"), BulletEdit(id="j0b1", text="ok")])
    fixed, remaining, left_out = salvage(
        plan, ["j0b0: inserted word 'Foo' is not a backed term or a connector word"], master,
        lambda p: [])
    assert [e.id for e in fixed.bullet_edits] == ["j0b1"]
    assert fixed.skills_main == plan.skills_main  # skills passed: untouched
    assert remaining == [] and left_out == ["edits to j0b0"]


def test_salvage_drops_all_bullet_edits_when_the_total_is_too_high():
    from jobengine.resume.builder import salvage
    from jobengine.resume.models import BulletEdit, Plan

    plan = Plan(skills_main=[], skills_also=[],
                bullet_edits=[BulletEdit(id="j0b0", text="a"), BulletEdit(id="j0b1", text="b")])
    fixed, remaining, left_out = salvage(
        plan, ["experience: +30 words in total, at most 25"], SimpleNamespace(),
        lambda p: ["experience: +30 words in total, at most 25"] if p.bullet_edits else [])
    assert fixed.bullet_edits == [] and remaining == []
    assert left_out == ["all bullet edits"]


def test_finalise_in_dry_run_writes_out_dir_not_drive(tmp_path):
    deps, renders = make(tmp_path)
    out = build_resume(deps, JOB)
    built_html = renders.htmls[-1]
    result = finalise(deps, out.log_id)
    assert result.status == "approved"
    assert result.message == APPLY_TEXT.format(url="https://jobs.example.com/fixture-clean-pl")
    row = deps.resume_log.get(out.log_id)
    assert row["Approved"] is True
    assert row["File"].startswith("DRY RUN: ")
    assert row["File"].endswith("Alex_Devops_VistulaCloud.pdf")
    assert (tmp_path / "Alex_Devops_VistulaCloud.pdf").exists()
    assert deps.drive().calls == []
    assert renders.htmls[-1] == built_html  # re-rendered from the stored plan


def test_finalise_uploads_when_not_dry_run_and_ticks_only_that_revision(tmp_path):
    deps, _ = make(tmp_path, DRY_RUN="false")
    first = build_resume(deps, JOB)
    second = build_resume(deps, JOB, correction="drop Oracle", force=True)
    old = finalise(deps, first.log_id)
    assert old.status == "newer" and old.message == NEWER_TEXT
    assert old.latest.log_id == second.log_id
    result = finalise(deps, second.log_id)
    assert result.file == "https://drive.example.com/1/Alex_Devops_VistulaCloud.pdf"
    assert deps.resume_log.get(second.log_id)["Approved"] is True
    assert deps.resume_log.get(first.log_id)["Approved"] is False
    assert finalise(deps, second.log_id).status == "approved"  # double tap: same answer
    assert len(deps.drive().calls) == 1


def test_role_in_filename_when_company_already_has_an_approved_resume(deps):
    finalise(deps, build_resume(deps, JOB).log_id)
    out = build_resume(deps, "fixture-second-vistula")
    assert out.filename == "Alex_Devops_VistulaCloud_SiteReliabilityEngineer.pdf"


def test_i_applied_only_from_resume_built(deps):
    assert mark_applied(deps, JOB) == ("No approved resume for this job yet: tap Approve "
                                       "resume under it first.")
    build_resume(deps, JOB)
    text = mark_applied(deps, JOB)
    assert text.startswith("Marked as applied on ")
    job = deps.jobs.rows[JOB]
    assert job["Status"] == "Applied"
    assert job["Applied date"] == job["Last activity date"] == deps.today()
    assert mark_applied(deps, JOB).startswith("Already handled (Status is Applied)")


def test_sections_errors_stop_the_build(deps):
    rows = fake_rows()
    deps.sections = lambda: [dataclasses.replace(r, enabled=True) if r.section == "Certifications"
                             else r for r in rows]
    assert build_resume(deps, JOB).message == NO_CERT_DATE
    deps.sections = lambda: [dataclasses.replace(r, enabled=True) if r.section == "Projects"
                             else r for r in rows]
    assert build_resume(deps, JOB).message == PROJECTS_REFUSED


def test_missing_golden_master(deps):
    deps.blocks = lambda: []
    out = build_resume(deps, JOB)
    assert out.message == "Golden Master not found in Notion. Nothing built."


def test_max_revisions(deps, tmp_path):
    deps.llm = lambda config: FakeLLM(tmp_path, default={})  # every revision: unchanged plan
    for _ in range(5):
        build_resume(deps, JOB, force=True)
    out = build_resume(deps, JOB, force=True)
    assert out.status == "refused" and "already has 5 revisions" in out.message


def test_no_write_saves_preview_only(tmp_path):
    deps, _ = make(tmp_path)
    deps.write = False
    out = build_resume(deps, JOB)
    assert out.status == "built" and out.log_id is None
    assert deps.resume_log.rows == {}
    assert (tmp_path / "Alex_Devops_VistulaCloud_r1.pdf").exists()
    assert deps.jobs.rows[JOB]["Status"] == "Approved"


def test_find_log_by_ref(deps):
    out = build_resume(deps, JOB)
    assert find_log_by_ref(deps, "Resume r1 ...\nRef RL-00000001\nReply") == out.log_id
    assert find_log_by_ref(deps, "no reference here") is None
    assert builder.job_for_log(deps, out.log_id) == JOB


def _can_render():
    from jobengine.resume.render import measure_html

    try:
        m = measure_html("<html><body><p style='font-family: Lato'>x</p></body></html>")
    except Exception:
        return False
    return all("Lato" in f for f in m.fonts)


@pytest.mark.render
@pytest.mark.skipif(not os.environ.get("REQUIRE_RENDER") and not _can_render(),
                    reason="WeasyPrint with Pango and Lato needed")
def test_real_build_and_finalise(tmp_path):
    import io

    import pdfplumber

    deps = fake_deps(load_settings("local", {}), out_dir=tmp_path)
    out = build_resume(deps, JOB)
    assert out.status == "built", out.message
    assert 88 <= out.fill <= 96
    with pdfplumber.open(io.BytesIO(out.pdf)) as pdf:
        assert len(pdf.pages) == 1
        text = pdf.pages[0].extract_text()
    assert "ALEX EXAMPLE" in text and "CI/CD Pipelines" in text
    assert finalise(deps, out.log_id).status == "approved"
    assert (tmp_path / "Alex_Devops_VistulaCloud.pdf").read_bytes()[:4] == b"%PDF"


def test_notion_ids_from_buttons():
    assert builder.notion_id("0123456789abcdef0123456789abcdef") == (
        "01234567-89ab-cdef-0123-456789abcdef")
    assert builder.notion_id("pl-clean") == "pl-clean"


def test_force_skills_marks_only_requested_unbacked_items():
    from jobengine.reference import Reference, Skill
    from jobengine.resume.builder import force_skills
    from jobengine.resume.models import Plan, PlanRow

    master = SimpleNamespace(all_items=lambda: ["Bash"])
    ref = Reference(skills=[Skill("1", "Python", "Production")])
    plan = Plan(skills_main=[PlanRow(label="Scripting", items=["Bash", "Python", "Go"])],
                skills_also=[])
    force_skills(plan, master, ref, "add PowerShell and Go please", ["PowerShell"])
    assert plan.skills_main[0].items == ["Bash", "Python", "Go", "PowerShell"]
    assert plan.forced_skills == ["Go", "PowerShell"]  # Python is backed, Bash is in master


def test_the_llm_cannot_force_a_skill(tmp_path):
    from jobengine.llm import FakeLLM
    from jobengine.resume.plan import make_plan

    llm = FakeLLM(default={"forced_skills": ["Istio"]})
    deps, _ = make(tmp_path)
    ctx = builder._context(deps, JOB, deps.jobs.get_values(JOB))
    job = builder._job_context(JOB, deps.jobs.get_values(JOB), deps.jobs.read_body(JOB))
    assert make_plan(llm, ctx.master, job, ctx.reference, key="x").forced_skills == []


def test_refusal_without_a_correction_is_ignored(tmp_path):
    # 1 Oct test T9: on the first Approve the model's answer had a "correction_refused"
    # note although nothing was asked, and the build stopped with "Correction not applied".
    deps = make(tmp_path)[0]
    base = tmp_path / "llm"
    (base / "tailor").mkdir(parents=True)
    plan = json.loads((TAILOR / f"{JOB}-r1.json").read_text(encoding="utf-8"))
    plan["correction_refused"] = "The previous plan attempted to insert non-backed terms."
    (base / "tailor" / f"{JOB}-r1.json").write_text(json.dumps(plan), encoding="utf-8")
    deps.llm = lambda config: FakeLLM(base)
    out = build_resume(deps, JOB)
    assert out.status == "built"
    assert "Correction not applied" not in out.message


def test_a_drive_refusal_keeps_the_approval_with_a_copy_here(tmp_path):
    """26 Oct: the Drive API was off; Approve resume stopped and nothing was sent."""
    from jobengine.drive_client import DriveError, google_problem
    from jobengine.mail.drafter import resume_pdf

    class Refuses:
        def upload_pdf(self, name, data):
            raise DriveError(google_problem(Exception(
                "<HttpError 403 when requesting https://www.googleapis.com/drive/v3/files "
                "returned \"Google Drive API has not been used in project 552320739844 before "
                "or it is disabled.\". Details: accessNotConfigured>")))

    deps, _ = make(tmp_path, DRY_RUN="false")
    deps.drive = Refuses
    out = build_resume(deps, JOB)
    result = finalise(deps, out.log_id)
    assert result.status == "approved" and result.pdf
    assert result.message.startswith("Not saved to Google Drive: the Google Drive API is "
                                     "turned off")
    assert "apis/library/drive.googleapis.com?project=552320739844" in result.message
    assert result.message.endswith(APPLY_TEXT.format(url=result.job_url))
    row = deps.resume_log.get(out.log_id)
    assert row["Approved"] is True and row["File"].startswith(builder.LOCAL_PREFIX)
    mail = SimpleNamespace(root=ROOT_DIR, drive=None)
    assert resume_pdf(mail, row) == result.pdf  # the mails attach the copy


def test_refs_use_the_end_of_the_page_id():
    """26 Oct: Notion ids made the same day start alike; both resumes showed RL-4056edc2."""
    from jobengine.notion_repo import find_by_ref, page_ref

    first = "4056edc2-b0d4-8136-9d96-f2b5854d90cd"
    second = "4056edc2-b0d4-810e-87f2-eb36abc90e35"
    assert builder.short_ref(first) != builder.short_ref(second)
    assert builder.short_ref(second) == "RL-abc90e35"
    assert find_by_ref([first, second], page_ref(second)) == second
    assert find_by_ref([first, second], "4056edc2") is None  # an old ref names both
    assert find_by_ref([first, "3e66edc2-b0d4-8156-949b-e71e660d93db"], "4056edc2") == first


def test_added_skills_go_to_their_row_and_master_skills_stay_home():
    """Phase 23 4-03 (8 Nov): "CI/CD pipelines" and "Kubernetes (AKS)" went to the last row
    (Systems & Scripting) too; Azure sat under GitOps & Registry, the Cloud row had AWS only."""
    from jobengine.reference import Reference, Skill
    from jobengine.resume.builder import force_skills, tidy_rows
    from jobengine.resume.models import Plan, PlanRow, SkillRow

    master = SimpleNamespace(
        skills_main=[SkillRow("Cloud", ("AWS", "Azure", "GCP")),
                     SkillRow("Kubernetes", ("EKS", "AKS", "Helm")),
                     SkillRow("CI/CD Pipelines", ("GitLab CI", "Jenkins", "GitHub Actions")),
                     SkillRow("GitOps & Registry", ("Argo CD", "Harbor", "Nexus")),
                     SkillRow("Systems & Scripting", ("Linux", "Python", "Bash"))],
        skills_also=[], all_items=lambda: [])
    ref = Reference(skills=[Skill("1", "Kubernetes (AKS)", "Hands-on"),
                            Skill("2", "CI/CD pipelines", "Hands-on")])
    plan = Plan(skills_main=[PlanRow(label="Cloud", items=["AWS", "GCP"]),
                             PlanRow(label="Kubernetes", items=["EKS", "AKS", "Helm"]),
                             PlanRow(label="CI/CD Pipelines", items=["GitLab CI", "Jenkins"]),
                             PlanRow(label="GitOps & Registry",
                                     items=["Argo CD", "Harbor", "Azure"]),
                             PlanRow(label="Systems & Scripting",
                                     items=["Linux", "Python", "Bash"])],
                skills_also=[])
    force_skills(plan, master, ref, "", ["CI/CD pipelines", "Kubernetes (AKS)"])
    tidy_rows(plan, master)
    rows = {r.label: r.items for r in plan.skills_main}
    assert rows["Kubernetes"] == ["EKS", "Kubernetes (AKS)", "Helm"]  # in place of AKS
    assert rows["Systems & Scripting"] == ["Linux", "Python", "Bash"]  # nothing appended
    assert rows["Cloud"] == ["AWS", "GCP", "Azure"]  # Azure back home
    assert "Azure" not in rows["GitOps & Registry"]
    assert "CI/CD pipelines" not in rows["CI/CD Pipelines"]  # the row itself shows it


def test_i_applied_on_an_approved_row_that_has_an_approved_resume(deps):
    """F26-01 (7 Dec, Full test 1 D-12): /add on a row with a resume set it back to Approved,
    and I applied answered "Already handled (Status is Approved)"."""
    out = build_resume(deps, JOB)
    finalise(deps, out.log_id)
    deps.jobs.update(JOB, {"Status": "Approved"})  # what /add did
    assert mark_applied(deps, JOB).startswith("Marked as applied on ")
    assert deps.jobs.rows[JOB]["Status"] == "Applied"


def test_approve_resume_sets_resume_built_on_an_approved_row(deps):
    out = build_resume(deps, JOB)
    deps.jobs.update(JOB, {"Status": "Approved"})
    assert finalise(deps, out.log_id).status == "approved"
    assert deps.jobs.rows[JOB]["Status"] == "Resume built"


def test_the_first_build_puts_in_the_jobs_keywords_you_have():
    """ATS-01 (9 Dec, final test: ATS 45% on EY and 64% on OPP, "Add keywords" offered
    after the build): the job's keywords you have go in on the first build, never one
    nothing backs, and none is marked as forced (they are yours)."""
    from jobengine.reference import Reference, Skill
    from jobengine.resume.builder import place_keywords
    from jobengine.resume.models import Plan, PlanRow

    ref = Reference(skills=[Skill("1", "Python", "Production", category="Scripting"),
                            Skill("2", "Helm", "Hands-on", category="Containers"),
                            Skill("3", "Bash", "Production", category="Scripting")])
    plan = Plan(skills_main=[PlanRow(label="Kubernetes", items=["Docker"]),
                             PlanRow(label="Scripting", items=["Bash"])], skills_also=[])
    added = place_keywords(plan, ref, ["Python", "Helm", "Zscaler", "Bash", "Python"])
    assert added == ["Python", "Helm"]  # Zscaler is not yours; Bash is already there
    items = [i for row in plan.skills_main for i in row.items]
    assert "Python" in items and "Helm" in items and "Zscaler" not in items
    assert plan.forced_skills == []


def test_build_resume_never_adds_a_keyword_nothing_backs(deps):
    out = build_resume(deps, JOB, keywords=["Zscaler", "Crowdstrike"])
    assert out.status == "built"
    plan = json.loads(deps.resume_log.read_body(out.log_id)[1])
    items = [i for row in plan["skills_main"] + plan["skills_also"] for i in row["items"]]
    assert "Zscaler" not in items and "Crowdstrike" not in items
    assert plan.get("forced_skills", []) == []
