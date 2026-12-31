"""FETCH-47 part A (31 Dec, prod): "DevOpsEngineer" at SLTN was dropped as "title not in scope",
because the two words are written together."""

import pytest
from test_fetch26_not_for_you import saved

from jobengine.sweep import normalize
from jobengine.sweep.normalize import Skipped


@pytest.mark.parametrize("title, role", [
    ("DevOpsEngineer", "DevOps Engineer"), ("DevSecOpsEngineer", "DevSecOps Engineer"),
    ("CloudEngineer", "Cloud Engineer"), ("Senior PlatformEngineers", "Senior Platform Engineers"),
    ("SiteReliabilityEngineer", "Site Reliability Engineer"), ("SREEngineer", "SRE Engineer"),
    ("Devopsengineer", "Devops engineer"), ("cloudengineer Azure", "cloud engineer Azure"),
    ("Infrastructureengineer (m/f)", None)])
def test_a_title_in_one_word_is_in_scope(title, role):
    job = saved(title)
    assert not isinstance(job, Skipped)
    assert role is None or job.role == role


def test_it_is_the_same_job_as_the_title_in_two_words():
    assert saved("DevOpsEngineer").dedupe_key == saved("DevOps Engineer").dedupe_key


@pytest.mark.parametrize("title", [
    "JavaEngineer", "Java Engineer", "DataEngineer", "Data Engineer", "QA Engineer",
    "QAEngineer", "Cloud Sales Specialist", "SalesEngineer", "Reengineer our processes",
    "CloudManager", "DevOpsManager", "CloudArchitect"])
def test_other_titles_stay_out(title):
    assert isinstance(saved(title), Skipped)


@pytest.mark.parametrize("title", [
    "DevOps Engineer", "Site Reliability Engineer", "CI/CD Engineer", "MLOps Engineer",
    "Bioengineer", "bioengineer", "Reengineering Lead", "GitLab Administrator", "eDeveloper"])
def test_a_title_that_is_fine_is_not_changed(title):
    assert normalize.open_words(title) == title
