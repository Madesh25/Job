"""F25-03 (3 Dec, DEV bot): /gaps ranked "Engineering", "Information Technology", "Strong
experience with Azure Cloud" and whole requirement sentences as skill gaps, each with
Hands-on and Production buttons. Each gap is now cleaned before it is counted: lead-ins go,
fields and sentences are left out, and the rest is looked up again (Azure Cloud is your
Azure)."""

from test_gaps_add_skill import desk_with_gaps

from jobengine.screen.desk import gaps_line
from jobengine.screen.models import JobRow, clean_gap


def test_clean_gap():
    assert clean_gap("Strong experience with Azure Cloud") == "Azure Cloud"
    # P9: "X and/or Y" names two skills; clean_gap gives the first
    assert clean_gap("At least 4 years of experience in CI/CD and/or cloud technologies") == (
        "CI/CD")
    assert clean_gap("2 years experience with Java") == "Java"
    assert clean_gap("Deep dive into Salesforce Developer Experience (DX)") == (
        "Salesforce Developer Experience (DX)")
    assert clean_gap("Engineering") is None
    assert clean_gap("Information Technology") is None
    assert clean_gap("Experience designing and maintaining CI/CD pipelines at scale") is None
    assert clean_gap("ArgoCD") == "ArgoCD"


def test_gaps_counts_skills_only():
    d = desk_with_gaps()
    page = next(iter(d.repo.rows))
    d.repo.rows[page]["Gaps"] = ("Engineering; Information Technology; "
                                 "2 years experience with Java; ArgoCD")
    replies = d.gaps_command()
    text = replies[0].text
    assert ". Java: " in text and "ArgoCD: 1 job" in text
    assert "Engineering" not in text and "Information Technology" not in text
    assert "years" not in text
    asked = {r.text.split(":")[0] for r in replies if r.buttons}
    assert {"Java", "ArgoCD"} <= asked and "Engineering" not in asked


def test_a_gap_you_have_under_a_longer_name_is_left_out():
    d = desk_with_gaps()
    page = next(iter(d.repo.rows))
    d.repo.rows[page]["Gaps"] = "Strong experience with Kubernetes platform; ArgoCD"
    text = d.gaps_command()[0].text
    assert "1. ArgoCD: 1 job" in text
    assert "Kubernetes platform: 1 job" not in text
    assert "Left out, you have them now" in text and "Kubernetes platform" in text


def test_pending_card_shows_the_clean_gaps():
    row = JobRow(page_id="p", company="X", role="Y", gaps="Strong experience with Azure Cloud; "
                 "Engineering; Terraform")
    assert gaps_line(row) == "Gaps: Azure Cloud; Terraform"
