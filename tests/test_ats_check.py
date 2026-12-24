"""Resume match check before approving (S8, 23 Nov, your ask): the resume preview says how
many of the job's key skills the resume names, with a warning below 60%."""

from test_telegram_bot import desk  # noqa: F401

from jobengine.apply import cover

RESUME = "DevOps Engineer. Kubernetes, Terraform and AWS in production; Jenkins pipelines."


def test_the_share_of_the_jobs_key_skills_the_resume_names():
    terms = ["Kubernetes", "Terraform", "AWS", "Kafka", "Go"]
    assert cover.ats_line(terms, RESUME, minimum=60) == (
        "ATS check: the resume names 3 of the 5 tools the job names (60%).")
    assert cover.ats_line([*terms, "Rust", "Kubernetes"], RESUME, minimum=60,
                          yours=["Rust"]) == (
        "⚠️ ATS check: the resume names 3 of the 6 tools the job names (50%), below 60%: "
        "screening software may filter it out; 1 more are skills you have (the card's Skill "
        "match): Add keywords puts them in.")
    assert cover.ats_line(terms, RESUME, minimum=70).startswith(
        "⚠️ ATS check: the resume names 3 of the 5")
    assert cover.ats_line([], RESUME) is None and cover.ats_line(terms, "") is None


def test_it_says_how_many_more_are_skills_you_have():
    """LOG-06 (24 Nov): the card said Skill match 83% (15 of 18), the preview ATS 44% (8 of
    18): two counts of the same 18 tools; the ATS line now says how they differ."""
    terms = ["Kubernetes", "Terraform", "AWS", "Kafka", "Go"]
    line = cover.ats_line(terms, RESUME, minimum=60,
                          yours=["Kubernetes", "Terraform", "AWS", "Kafka"])
    assert line == ("ATS check: the resume names 3 of the 5 tools the job names (60%); 1 more "
                    "are skills you have (the card's Skill match): Add keywords puts them in.")
    assert "more are skills" not in cover.ats_line(terms, RESUME, yours=["Kubernetes"])


def test_the_preview_shows_the_ats_check_first(desk, monkeypatch):  # noqa: F811
    monkeypatch.setattr(type(desk), "resume_match",
                        lambda self, outcome: ("Resume match: shows 5 of 8 job keywords you "
                                               "have.", []))
    monkeypatch.setattr(type(desk), "resume_ats", lambda self, outcome: (
        "⚠️ ATS check: the resume names 5 of the 10 tools the job names (50%), below 60%: "
        "screening software may filter it out."))
    shown = next(r for r in desk.tap("ap:pl-clean") if r.document)
    lines = shown.text.splitlines()
    assert lines[1].startswith("⚠️ ATS check: the resume names 5 of the 10")
    assert lines[2].startswith("Resume match: shows 5 of 8")


def test_resume_ats_on_a_build_with_the_jobs_description(desk, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cover, "pdf_text", lambda pdf: RESUME)
    shown = next(r for r in desk.tap("ap:pl-clean") if r.document)
    line = next(x for x in shown.text.splitlines() if "ATS check: the resume names " in x)
    assert "tools the job names (" in line
    desk.deps.config = lambda: {"resume.ats_min": "101"}
    assert desk.resume_ats(type("O", (), {"pdf": b"x", "job_id": "pl-clean"})()).startswith(
        "⚠️ ATS check")


def test_the_target_is_80_and_a_shortfall_names_the_tools_you_do_not_have():
    """ATS-01 (9 Dec, your target): 80%; below it, when every skill you have is already in,
    the line names the job's tools you lack (they are never added)."""
    assert cover.ATS_MIN == 80
    terms = ["Kubernetes", "Terraform", "AWS", "Zscaler", "Crowdstrike"]
    line = cover.ats_line(terms, RESUME, yours=["Kubernetes", "Terraform", "AWS"])
    assert line == ("⚠️ ATS check: the resume names 3 of the 5 tools the job names (60%), "
                    "below 80%: screening software may filter it out; the rest are tools you "
                    "do not have (Zscaler, Crowdstrike), never added.")
    full = "Kubernetes, Terraform, AWS, Kafka and Go."
    assert cover.ats_line(["Kubernetes", "Terraform", "AWS", "Kafka", "Go"], full).startswith(
        "ATS check: the resume names 5 of the 5 tools the job names (100%)")


def test_british_and_american_spelling_are_one_keyword():
    """ATS-01 (Europe): European postings write "containerisation", "optimisation"."""
    resume = "Containerization and cost optimization on Kubernetes."
    line = cover.ats_line(["containerisation", "optimisation", "Kubernetes"], resume)
    assert line.startswith("ATS check: the resume names 3 of the 3 tools")


def test_approve_builds_with_the_jobs_keywords_you_have(desk, monkeypatch):  # noqa: F811
    """ATS-01: the first build already gets the job's keywords you have."""
    from jobengine.resume.builder import BuildOutcome
    from jobengine.screen import desk as desk_module

    seen = {}

    def build(deps, page_id, **kw):
        seen.update(kw)
        return BuildOutcome(status="failed", message="stop here", job_id=page_id)

    monkeypatch.setattr(desk_module.resume_builder, "build_resume", build)
    desk.owned_job_keywords = lambda page_id: ["Helm", "Python"]
    desk.on_job_approved("p1", {"Company": "Acme"})
    assert seen["keywords"] == ["Helm", "Python"]
