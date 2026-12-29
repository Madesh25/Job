"""SCREEN-16 (21 Dec 22:37 IST, Montrose in /pending): "Gaps: AWS Management Console; AWS CLI;
AWS SDK" while the Why line said "strong on AWS": parts of a strength are not gaps."""

from test_short_pending_card import row

from jobengine.screen import desk as desk_module
from jobengine.screen.desk import split_gaps
from jobengine.screen.models import MatrixItem, ScreenResult, clean_gaps
from jobengine.screen.runner import plan_props

STRONG = ["Hands-on experience with AWS and Terraform"]


def test_a_gap_that_starts_with_a_strength_is_part_of_it():
    cell = "AWS Management Console; AWS CLI; AWS SDK; Datadog"
    assert clean_gaps(split_gaps(cell), STRONG) == ["Datadog"]
    assert clean_gaps(["Terraform Cloud", "Pulumi"], STRONG) == ["Pulumi"]


def test_general_first_words_and_separate_products_stay():
    assert clean_gaps(["Cloud Run", "Data Mesh"], ["Solid cloud and data experience"]) == [
        "Cloud Run", "Data Mesh"]
    assert clean_gaps(["Azure DevOps"], ["Strong Azure background"]) == ["Azure DevOps"]
    assert clean_gaps(["AWS"], ["Kubernetes"]) == ["AWS"]  # no strength names it
    assert clean_gaps(["Java Spring"], ["Strong JavaScript"]) == ["Java Spring"]  # whole word


def test_the_card_and_the_cell_agree():
    body = ["Screening (V16, 2026-12-21)",
            "Strong | Hands-on experience with AWS and Terraform | AWS, 5 years",
            "Gap | Datadog | none"]
    line = desk_module.gaps_line(row(gaps="AWS Management Console; AWS CLI; AWS SDK; Datadog"),
                                 body)
    assert line == "Gaps: Datadog"
    result = ScreenResult(page_id="p", verdict="Apply", gaps=["AWS CLI", "AWS SDK", "Datadog"],
                          matrix=[MatrixItem("Strong", STRONG[0], "AWS", True, "skill")])
    assert plan_props(result, row(), ("New",), None)["Gaps"] == "Datadog"
