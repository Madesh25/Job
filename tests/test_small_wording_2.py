"""F27-05 (7 Dec, Full test 2): the small wording and naming fixes, one PR."""

from types import SimpleNamespace

import httpx
import pytest

from jobengine import http
from jobengine.apply import cover
from jobengine.config_store import ConfigStore
from jobengine.contacts.linkedin_notes import short_company
from jobengine.mail.fill import MailJob, placeholder_values
from jobengine.screen import backlog
from jobengine.screen.desk import owned_gap, shown_gap
from jobengine.screen.models import requirement_skills
from jobengine.settings import load_settings
from jobengine.sweep.models import LossReport

S = load_settings("dev", {})
PAGE = "https://api.notion.com/v1/pages/0123456789abcdef0123456789abcdef"
CHILDREN = "https://api.notion.com/v1/blocks/0123456789abcdef0123456789abcdef/children"


@pytest.fixture
def timeouts(monkeypatch):
    calls, plan = [], []

    def handler(request):
        calls.append(request.method)
        if plan and plan.pop(0):
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, json={"object": "page"})

    monkeypatch.setattr(http, "_sleep", lambda s: None)
    http.set_transport(httpx.MockTransport(handler))
    yield calls, plan
    http.set_transport(None)


def test_a_notion_page_write_that_times_out_is_sent_again(timeouts):  # B-02
    calls, plan = timeouts
    plan.append(True)
    assert http.request_json("PATCH", PAGE, json={"properties": {}}, s=S) == {"object": "page"}
    assert calls == ["PATCH", "PATCH"]


def test_appending_blocks_is_not_sent_twice(timeouts):
    calls, plan = timeouts
    plan.append(True)
    with pytest.raises(http.HttpError, match="ReadTimeout"):
        http.request_json("PATCH", CHILDREN, json={"children": []}, s=S)
    assert calls == ["PATCH"]


def test_a_reason_view_says_it_lists_only_its_sources():  # B-04
    report = LossReport(by_source={"adzuna": {"saved": 1, "place not recognised": 2},
                                   "iamexpat": {"saved": 0, "title": 19}},
                        dropped=[("adzuna", "place not recognised", "Job | Co | X")])
    text = report.report_text({"adzuna": "Adzuna", "iamexpat": "IamExpat"}, "2026-12-07",
                              "place")
    assert text.startswith("Last /fetch (2026-12-07), where the postings went (only the "
                           "sources with 'place'; /fetchreport for all):")
    assert "IamExpat" not in text


def test_the_jd_list_leaves_the_register_name_out():  # B-05
    row = SimpleNamespace(company="Darize", role="Data Warehouse Platform Engineer @ Darize "
                          "Sp. z o.o.", board="NoFluffJobs", posted_date=None, swept_date=None,
                          url=None)
    [line] = backlog.top_lines([row])
    assert "Data Warehouse Platform Engineer (" in line and "@" not in line


def test_gaps_read_as_skills():  # D-07
    assert requirement_skills("Expected Linux Kubernetes CI/CD") == ["Linux", "Kubernetes",
                                                                    "CI/CD"]
    assert requirement_skills("Azure DevOps") == ["Azure DevOps"]
    assert shown_gap("alerting") == "Alerting" and shown_gap("gitops") == "GitOps"
    assert short_company("Societe Generale Branch in Poland") == "Societe Generale"

    class Ref:
        def lookup(self, term):
            return object() if term == "AKS" else None

    assert owned_gap(Ref(), "Azure Kubernetes Service (AKS)")
    assert not owned_gap(Ref(), "Azure Functions")


def test_spotcheck_names_tools_properly_and_points_to_rebuild():  # D-08, D-09
    line = cover.cover_line(["go", "golang", "multi cloud", "sre"], "Python and Bash",
                            button=False)
    assert "Go, Multi-cloud, SRE" in line and "Rebuild the resume to add them" in line
    assert "tap Add keywords" in cover.cover_line(["gitops"], "Python")


def test_the_cold_mail_quotes_the_detail_mid_sentence():  # E-03
    job = MailJob(page_id="p", company="Dustin", role="DevOps Engineer", city="Utrecht",
                  country="Netherlands")
    values = placeholder_values(job, "Ada Example", ConfigStore.from_values({}),
                                "Secure and optimize AWS cloud infrastructure.")
    assert values["specific_detail"] == "secure and optimize AWS cloud infrastructure"
