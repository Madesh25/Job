"""P7 / F25-20 (4 Dec, ABN AMRO): one skills rule broken dropped every skills change, so the
Azure job led with AWS and GCP; and the keyword check said Azure, AKS and CI/CD were "not on
it" while the bullets named them. Y-3 (your answer): Xerago ran on Azure and AWS, so AWS on
a Xerago bullet is true."""

from types import SimpleNamespace

from jobengine.apply.cover import cover, main_words
from jobengine.resume.builder import salvage
from jobengine.resume.models import Plan, PlanRow, SkillRow

MASTER = SimpleNamespace(
    skills_main=[SkillRow("Kubernetes", ("EKS", "Helm")), SkillRow("Cloud (AWS)", ("EC2", "S3")),
                 SkillRow("Cloud (GCP)", ("GKE",)), SkillRow("Azure", ("AKS", "VNet"))],
    skills_also=[SkillRow("Also", ("Bash",))])
MASTER.all_items = lambda: [i for r in MASTER.skills_main + MASTER.skills_also for i in r.items]


def plan(*main):
    return Plan(skills_main=[PlanRow(label=lbl, items=list(items)) for lbl, items in main],
                skills_also=[PlanRow(label="Also", items=["Bash"])])


def test_only_the_item_that_broke_a_rule_goes():
    p = plan(("Azure", ["AKS", "VNet", "Istio"]), ("Kubernetes", ["EKS", "Helm"]),
             ("Cloud (AWS)", ["EC2", "S3"]), ("Cloud (GCP)", ["GKE"]))
    errors = ["skills: 'Istio' is not backed by Skills Inventory (Production or Hands-on) or an "
              "Active Term Map row"]
    fixed, remaining, left_out = salvage(p, errors, MASTER, lambda q: [])
    assert [r.label for r in fixed.skills_main][0] == "Azure"  # the Azure row stays first
    assert "Istio" not in str(fixed.skills_main)
    assert left_out == ["skills items that broke a rule ('Istio' is not backed by Skills "
                        "Inventory (Production or Hands-on) or an Active Term Map row)"]


def test_then_the_row_order_is_kept():
    """A change the repair cannot fix (here an item the error does not name): the master's
    rows, in the plan's order, so the Azure row still leads."""
    p = plan(("Azure", ["AKS", "VNet", "Bicep"]), ("Kubernetes", ["EKS", "Helm"]),
             ("Cloud (AWS)", ["EC2", "S3"]), ("Cloud (GCP)", ["GKE"]))
    errors = ["skills: label 'Azure stack' is not an allowed rename of 'Azure'"]
    known = set(MASTER.all_items())

    def check(q):
        return [] if all(i in known for r in q.skills_main for i in r.items) else ["skills: x"]

    fixed, remaining, left_out = salvage(p, errors, MASTER, check)
    assert remaining == []
    assert [r.label for r in fixed.skills_main] == ["Azure", "Kubernetes", "Cloud (AWS)",
                                                    "Cloud (GCP)"]
    assert left_out == ["skills changes except the row order (label 'Azure stack' is not an "
                        "allowed rename of 'Azure')"]


def test_keywords_match_by_their_main_words():
    assert main_words("Azure (VNet, Azure Monitor)") == ["Azure", "VNet", "Azure Monitor"]
    assert "CI/CD" in main_words("CI/CD pipelines")
    assert main_words("Azure DevOps") == ["Azure DevOps"]  # never just "Azure"
    resume = "Built CI/CD with GitHub Actions and ran AKS on Azure."
    shown, left = cover(["Azure (VNet, Azure Monitor)", "Kubernetes (AKS)", "CI/CD pipelines",
                         "Terraform"], resume)
    assert left == ["Terraform"]
    assert len(shown) == 3
