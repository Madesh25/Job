"""FETCH-26 parts C and D (24 Dec): jobs that are not for the user are not saved, with a clear
reason, and three Dutch towns and a plural title are no longer dropped."""

import pytest

from jobengine.settings import load_settings
from jobengine.sweep import normalize
from jobengine.sweep.models import RawPosting

COUNTRIES = ("Poland", "Netherlands", "Ireland")
RULES = normalize.Rules.from_config(load_settings("dev").sweep)


def saved(title="DevOps Engineer", company="Dune Data", place="Amsterdam, Netherlands"):
    raw = RawPosting(source="alerts", board="LinkedIn", title=title, company=company,
                     location_text=place, url="https://x.example/1", posting_id="1")
    return normalize.normalize(raw, RULES, COUNTRIES)


@pytest.mark.parametrize("title, reason", [
    ("Systems Engineer, Marketing Technology", "title excluded (marketing)"),
    ("Cloud Engineer - No Experience Required!", "title excluded (no experience required)"),
    ("Lead Engineers, Kubernetes", "title excluded (lead)"),
    ("DevOps Managers", "title excluded (manager)"),
])
def test_titles_that_are_not_for_you(title, reason):
    assert saved(title).reason == reason


def test_a_building_firms_site_engineer_only_there():
    assert saved("Site Infrastructure Engineer", "Arup").reason == (
        "title excluded (site infrastructure, at Arup)")
    assert saved("DevOps Engineer", "Arup").company == "Arup"
    assert saved("Site Infrastructure Engineer", "Dune Data").company == "Dune Data"


@pytest.mark.parametrize("company", ["Consultancy", "Arbeitnow", "Global Roles", "DOU Polska",
                                     "ROM Utrecht Region", "OverheidZZP"])
def test_a_job_board_is_not_an_employer(company):
    assert saved(company=company).reason == normalize.JOB_SITE


def test_a_company_with_such_a_word_in_its_name_is_kept():
    for company in ("Tata Consultancy Services", "Global Relay", "DOUGLAS"):
        assert saved(company=company).company == company


def test_saved_rows_of_a_job_board_are_not_deleted():
    """Only the reposters of 4 Nov are deleted from the table (sweep/job_links.py)."""
    assert not normalize.reposter("Arbeitnow", RULES)
    assert normalize.reposter("Jobgether", RULES)


def test_the_plural_and_the_three_towns():
    assert saved("Azure Cloud / AKS Engineers").role == "Azure Cloud / AKS Engineers"
    assert saved("Platform Engineers").role == "Platform Engineers"
    for town in ("Lijnden", "Veghel", "Sassenheim"):
        job = saved(place=f"{town} (Hybrid)")
        assert (job.country, job.city) == ("Netherlands", town)
