"""FETCH-34 (28 Dec, /fetch on DEV): "Energie Data Services Nederland (EDSN) B.V." was not
recognised as "Energie Data Services Nederland", so the full text of the same job on
freehire.me was refused as another company."""

import pytest
from test_fetch27_freehire import TEXT, answer, find, hit

from jobengine.screen.jd_link import same_company
from jobengine.sweep.normalize import dedupe_company, dedupe_key, index_key

EDSN = "Energie Data Services Nederland (EDSN) B.V."


@pytest.mark.parametrize("name, plain", [
    (EDSN, "Energie Data Services Nederland"),
    ("Energie Data Services Nederland B.V. (EDSN)", "Energie Data Services Nederland"),
    ("Militaire Inlichtingen- en Veiligheidsdienst (MIVD)",
     "Militaire Inlichtingen- en Veiligheidsdienst"),
    ("Tata Consultancy Services (TCS)", "Tata Consultancy Services"),
    ("Bank of Dunes and Sand (BDS)", "Bank of Dunes and Sand"),
])
def test_a_short_name_in_brackets_is_left_out(name, plain):
    assert same_company(name, plain)


def test_two_companies_stay_two():
    assert not same_company(EDSN, "Energie Data Partners")
    assert not same_company("Energie Data Partners (EDP)", "Energie Data Services Nederland")
    assert not same_company("Acme Data (ADS)", "Acme Data")  # not its first letters
    assert dedupe_company("Alpha Bet (Holding)") == "alpha bet holding"  # other words stay
    assert dedupe_company("Dune (Cloud)") == "dune cloud"
    assert dedupe_company("Google (IE)") == "google"  # the country tag has its own rule
    assert dedupe_company("(EDSN)") == "edsn"


def test_a_row_saved_before_is_still_found():
    """Its saved key has the short name in it; the index reads the company again."""
    old = "energie data services nederland edsn|full stack devops|amersfoort"
    new = dedupe_key("Energie Data Services Nederland", "Full stack DevOps", "Amersfoort",
                     "Netherlands")
    assert index_key(old, EDSN) == new


def test_the_waiting_job_gets_its_text(freehire_quiet):
    title = "Full stack DevOps engineer (medior)"
    answer(freehire_quiet, hit(title=title, company="Energie Data Services Nederland",
                               city="Amersfoort", country="nl", source="recruitee", text=TEXT))
    copy = find(EDSN, title, "Amersfoort", "Netherlands")
    assert copy is not None and copy.text.strip() == TEXT.strip()
    # another title or another city: still nothing
    assert find(EDSN, "Data Engineer", "Amersfoort", "Netherlands") is None
    assert find(EDSN, title, "Rotterdam", "Netherlands") is None
