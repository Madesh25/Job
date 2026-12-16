"""P25 (F25-31, 5 Dec): the Lufthansa row kept "4+ years" from Adzuna's snippet after the
full page ("2-4+ years") was saved, because the cell was only ever raised. From the full page
the posted value now replaces the cell whenever it differs; a snippet still only raises it."""

from jobengine.screen.runner import job_row, years_update

FULL = "We are looking for an engineer with 2-4+ years of experience in DevOps and Azure."


def row(years):
    return job_row("lh", {"Company": "Lufthansa Systems", "Role": "DevOps Engineer",
                          "Years required": years})


def test_the_full_page_lowers_a_snippets_value():
    assert years_update(row("4+ years"), FULL, full=True) == {"Years required": "2-4 years"}


def test_a_snippet_still_only_raises_it():
    assert years_update(row("4+ years"), "2 years of experience needed.") == {}
    assert years_update(row("2 years"), "4+ years of experience needed.") == {
        "Years required": "4+ years"}


def test_the_same_number_or_no_number_changes_nothing():
    assert years_update(row("2 years"), FULL, full=True) == {}
    assert years_update(row("4+ years"), "No years named here.", full=True) == {}


def test_an_empty_cell_is_filled_from_either():
    assert years_update(row(None), FULL, full=True) == {"Years required": "2-4 years"}
    assert years_update(row("Not stated"), FULL) == {"Years required": "2-4 years"}
