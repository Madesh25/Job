"""FETCH-47 part B (31 Dec, the user's yes, D13): titles that fit and were not on the list."""

import pytest
from test_fetch26_not_for_you import saved

from jobengine.sweep.models import Skipped


@pytest.mark.parametrize("title", [
    "OpenShift Engineer, Platform team", "Infrastructure Automation Engineer",
    "Senior Azure Engineer", "Azure Engineer", "AWS Engineer", "GCP Engineer",
    "Terraform Engineer", "Cloud Automation Engineer", "Cloud Operations Engineer",
    "Cloud Administrator", "Linux Engineer", "Linux Administrators", "Observability Engineer",
    "Reliability Engineer", "AzureEngineer", "AWSEngineer", "linuxengineer"])
def test_these_titles_are_in_scope_now(title):
    assert not isinstance(saved(title), Skipped)


@pytest.mark.parametrize("title", [
    "Java Engineer", "Data Engineer", "QA Engineer", "Cloud Sales Specialist",
    "Automation Engineer", "System Administrator", "Operations Engineer", "Cloud Developer",
    "Cloud Data Engineer", "Azure Data Engineer", "Azure Developer", "AWS Architect",
    "Terraform Lead", "Cloud Operations Manager", "Industrial Reliability Engineer"])
def test_these_titles_stay_out(title):
    assert isinstance(saved(title), Skipped)
