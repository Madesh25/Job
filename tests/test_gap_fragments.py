"""SCREEN-13 (21 Dec, /screen and /pending): Gaps held the fields of a degree line, bullets,
"any other languages", and MLOps while the card said "strong on ... MLOps"."""

import pytest
from test_short_pending_card import row

from jobengine.screen import desk as desk_module
from jobengine.screen.desk import split_gaps
from jobengine.screen.models import MatrixItem, ScreenResult, clean_gaps
from jobengine.screen.runner import plan_props

CAPGEMINI = ("Machine Learning, Generative AI, MLOps; Software Engineering; GenAI tooling and "
             "frameworks; Statistics; related discipline")
STRONG = ["Solid cloud and MLOps experience"]


@pytest.mark.parametrize("cell,strong,want", [
    (CAPGEMINI, STRONG, "Machine Learning; Generative AI; GenAI tooling and frameworks"),
    ("\u2022 Config Connector (KCC); \u2022 Crossplane", [], "Config Connector (KCC); Crossplane"),
    ("Ping/ForgeRock Identity Management (AM/DS/IDM); Java; Groovy; any other languages", [],
     "Ping/ForgeRock Identity Management (AM/DS/IDM); Java; Groovy"),
    ("* Terraform; \u00b7 Ansible; or similar", [], "Terraform; Ansible")])
def test_the_gaps_found_on_real_cards(cell, strong, want):
    assert "; ".join(clean_gaps(split_gaps(cell), strong)) == want


def test_a_strength_is_not_also_a_gap():
    assert clean_gaps(["Java", "JavaScript"], ["Strong Java experience"]) == ["JavaScript"]


def test_the_card_line_drops_a_gap_the_why_line_calls_a_strength():
    body = ["Screening (V16, 2026-12-21)",
            "Strong | Solid cloud and MLOps experience | Kubernetes, 3 years",
            "Gap | Machine Learning | none"]
    line = desk_module.gaps_line(row(gaps="Machine Learning, MLOps; Generative AI"), body)
    assert line == "Gaps: Machine Learning; Generative AI"


def test_screening_writes_no_strength_as_a_gap():
    result = ScreenResult(page_id="p", verdict="Apply", gaps=["MLOps", "Statistics", "Kafka"],
                          matrix=[MatrixItem("Strong", "Solid cloud and MLOps experience",
                                             "Kubernetes", True, "skill")])
    props = plan_props(result, row(), ("New",), None)
    assert props["Gaps"] == "Kafka"
