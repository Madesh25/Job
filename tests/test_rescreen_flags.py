"""SCREEN-03 (9 Dec retest): Air Apps was screened again to Skip (Location) with Sponsorship
"Not mentioned", but Visa flags kept "Sponsorship stated" from the old screen."""

from jobengine.screen import visa
from jobengine.screen.models import JobRow, ScreenResult
from jobengine.screen.runner import plan_props


def row(*flags):
    return JobRow(page_id="p1", company="Air Apps", role="DevOps Engineer",
                  country="Netherlands", city="Amsterdam", visa_flags=list(flags))


def test_a_rescreen_replaces_the_flags_screening_decides():
    old = row(visa.SPONSORSHIP_STATED, visa.NOT_ON_IND)
    skip = ScreenResult(page_id="p1", verdict="Skip", skip_reason="Location")
    assert plan_props(skip, old)["Visa flags"] == []
    again = ScreenResult(page_id="p1", verdict="Apply low", visa_flags=[visa.ON_IND])
    assert plan_props(again, old)["Visa flags"] == [visa.ON_IND]


def test_other_flags_are_kept():
    old = row(visa.AGENCY, visa.SPONSORSHIP_STATED)
    result = ScreenResult(page_id="p1", verdict="Apply low", visa_flags=[visa.AGENCY])
    assert plan_props(result, old)["Visa flags"] == [visa.AGENCY]
    same = row(visa.ON_IND)
    unchanged = ScreenResult(page_id="p1", verdict="Apply low", visa_flags=[visa.ON_IND])
    assert "Visa flags" not in plan_props(unchanged, same)
