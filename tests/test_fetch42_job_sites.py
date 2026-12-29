"""FETCH-42 part A (29 Dec): "Arbeitnow" is on the list of job sites, but its job came as
"Arbeitnow NL" and was saved. Bulldogjob, JSON Resume and MexicoDev passed on other companies'
jobs under their own name."""

import pytest
from test_fetch26_not_for_you import saved

from jobengine.settings import load_settings
from jobengine.sweep import normalize
from jobengine.sweep.normalize import Rules, Skipped


@pytest.mark.parametrize("company", [
    "Arbeitnow NL", "Arbeitnow", "arbeitnow nederland", "Arbeitnow (NL)", "Arbeitnow Polska",
    "Bulldogjob", "Bulldogjob PL", "JSON Resume", "MexicoDev", "MexicoDev Ireland",
    "DOU Polska", "DOU"])
def test_a_job_site_is_skipped_with_or_without_a_country(company):
    found = saved(company=company)
    assert isinstance(found, Skipped) and found.reason == normalize.JOB_SITE


@pytest.mark.parametrize("company", [
    "Arbeitnow Software GmbH", "Bulldogjob Technologies Group", "Resume Worded", "Mexico Mining",
    "NL Digital", "Polska", "Double Eleven", "PwC Nederland"])
def test_a_company_whose_name_only_contains_such_a_word_stays(company):
    assert not isinstance(saved(company=company), Skipped)


def test_every_name_of_the_list_is_found_as_it_is_written():
    s = load_settings("prod", {})
    rules = Rules.from_config(s.sweep)
    assert len(rules.job_sites) >= 10
    assert all(normalize.is_job_site(site, rules) for site in rules.job_sites)
