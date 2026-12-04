"""P5 / F25-12 (4 Dec, DEV on Cloud Run): Adzuna's site refuses Cloud Run (403) and opens
only in Europe, so an Adzuna job with only its snippet says on the card how to get its text.
The direct-link lookup already tries the company's own site for every Adzuna row
(crossmatch.SNIPPET_BOARDS); its note now names the step that failed."""

from test_review_one_at_a_time import make_desk

from jobengine.screen.desk import ADZUNA_ONLY


def test_an_adzuna_snippet_job_says_how_to_get_its_text():
    d = make_desk()
    d.repo.rows["pl-snippet"]["URL"] = "https://www.adzuna.pl/details/5985679318?utm_medium=api"
    row = next(r for r in d.all_ranked() if r.page_id == "pl-snippet")
    assert ADZUNA_ONLY in d.card(row, 0, 1, full=False).text


def test_other_jobs_have_no_adzuna_line():
    d = make_desk()
    row = next(r for r in d.all_ranked() if r.page_id == "pl-clean")
    assert ADZUNA_ONLY not in d.card(row, 0, 1, full=False).text


def test_adzuna_rows_get_the_company_site_lookup():
    from jobengine.sweep import crossmatch

    assert "Adzuna" in crossmatch.SNIPPET_BOARDS
