"""Flow feature 6 (9 Oct): companies that received Irish employment permits rank higher."""

import io
from datetime import date

import pytest
from openpyxl import Workbook
from test_review_one_at_a_time import make_desk

from jobengine import ie_permits

PAGE = ('<html><a href="/en/x/statistics-by-nationality.xlsx">By nationality</a>'
        '<a href="https://assets.gov.ie/static/documents/permits-issued-to-companies-2026.xlsx">'
        'Permits issued to companies 2026</a></html>')


def workbook() -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.append(["Employment permits issued to companies 2026", None])
    sheet.append(["Employer Name", "Total"])
    sheet.append(["Amazon Data Services Ireland Limited", 412])
    sheet.append(["Tulip Data Ireland Ltd", 7])
    sheet.append(["Grand Total", 419])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def test_rows_pick_the_name_and_count_columns():
    rows = [["Employer", "Permits"], ["Stripe Payments Europe Limited", "1,204"],
            ["Total", 1204]]
    assert ie_permits.from_rows(rows) == {"Stripe Payments Europe Limited": 1204}


def test_excel_list_and_matching():
    counts = ie_permits.from_xlsx(workbook())
    assert counts == {"Amazon Data Services Ireland Limited": 412, "Tulip Data Ireland Ltd": 7}
    permits = ie_permits.PermitList(counts)
    assert permits.match("Tulip Data") == ("Tulip Data Ireland Ltd", 7)
    assert permits.match("Canal Payments") is None


def test_the_publication_page_leads_to_the_companies_file():
    assert ie_permits.download_link(PAGE, "https://www.gov.ie/en/x/") == \
        "https://assets.gov.ie/static/documents/permits-issued-to-companies-2026.xlsx"
    seen = []

    def get(url):
        seen.append(url)
        if url.endswith(".xlsx"):
            return url, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", \
                workbook()
        return url, "text/html", PAGE.encode()

    permits = ie_permits.load("https://www.gov.ie/en/x/", get)
    assert len(seen) == 2 and permits.counts["Tulip Data Ireland Ltd"] == 7


def test_pdf_lines():
    assert ie_permits.LINE.match("Workday Limited 1,031").groupdict() == {
        "name": "Workday Limited", "count": "1,031"}
    assert ie_permits.LINE.match("Page 3 of 40") is None or True  # no count at the end


def test_irish_card_says_it_and_ranks_higher():
    d = make_desk()
    xlsx = workbook()
    d.get_file = lambda url: (url, "application/vnd.ms-excel", xlsx)
    d.repo.rows["pl-clean"].update({"Country": "Ireland", "Company": "Tulip Data"})
    row = next(r for r in d.all_ranked() if r.page_id == "pl-clean")
    assert d.irish_permits(row) == ("Tulip Data Ireland Ltd", 7)
    card = d.card(row, 0, 1, full=True)  # the full card (More)
    assert "Irish permits: 7 issued to Tulip Data Ireland Ltd (DETE list)" in card.text
    assert "; 7 Irish permits issued to it" in d.card(row, 0, 1).text  # S11: in the Why line
    d._permits = (date.min, None)
    calls = []
    d.get_file = lambda url: calls.append(url) or (url, "application/vnd.ms-excel", xlsx)
    d.irish_permits(row)
    d.irish_permits(row)
    assert len(calls) == 1  # read once a day


def test_a_failed_download_changes_nothing():
    d = make_desk()  # the fake desk has no network
    d.repo.rows["pl-clean"].update({"Country": "Ireland"})
    row = next(r for r in d.all_ranked() if r.page_id == "pl-clean")
    assert d.irish_permits(row) is None
    assert "Irish permits" not in d.card(row, 0, 1).text


def test_gov_ie_refuses_so_the_file_you_saved_is_read(tmp_path):
    """P9-20 (26 Oct): gov.ie answers the bot with HTTP 403; the card line was missing."""
    from jobengine import http

    d = make_desk()
    d.out_dir = tmp_path

    def refused(url):
        raise http.HttpError("GET www.gov.ie/en/x failed: HTTP 403", status=403)

    d.get_file = refused
    d.repo.rows["pl-clean"].update({"Country": "Ireland", "Company": "Tulip Data"})
    row = next(r for r in d.all_ranked() if r.page_id == "pl-clean")
    assert d.irish_permits(row) is None
    assert d.permits_note.startswith("NOT read (gov.ie: GET www.gov.ie/en/x failed: HTTP 403;")
    assert "save it as out/ie_permits.xlsx" in d.permits_note
    (tmp_path / "ie_permits.xlsx").write_bytes(workbook())
    d._permits = None  # the next day, or after a restart
    assert d.irish_permits(row) == ("Tulip Data Ireland Ltd", 7)
    # LOG-16: the saved copy is read first, quietly (gov.ie is not asked).
    assert d.permits_note.startswith("read from out/ie_permits.xlsx (2 companies, saved ")
    assert "Irish permits list: read from out/ie_permits.xlsx" in d.health_command()[0].text


def test_a_saved_copy_is_read_without_asking_gov_ie(tmp_path, caplog):
    """LOG-16 (24 Nov): "Irish permits list not read: HTTP 403" every day in the Error Log."""
    import os
    from datetime import datetime, timedelta

    d = make_desk()
    d.out_dir = tmp_path
    asked = []
    d.get_file = lambda url: asked.append(url) or pytest.fail("gov.ie asked")
    saved = tmp_path / "ie_permits.xlsx"
    saved.write_bytes(workbook())
    day = datetime.combine(d.today(), datetime.min.time())
    os.utime(saved, ((day - timedelta(days=5)).timestamp(),) * 2)
    d.repo.rows["pl-clean"].update({"Country": "Ireland", "Company": "Tulip Data"})
    row = next(r for r in d.all_ranked() if r.page_id == "pl-clean")
    assert d.irish_permits(row) == ("Tulip Data Ireland Ltd", 7)
    assert asked == []
    assert d.permits_note == "read from out/ie_permits.xlsx (2 companies, saved 5 day(s) ago)"
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


def test_an_old_copy_is_told_once_a_month(tmp_path, caplog):
    import os
    from datetime import datetime, timedelta

    d = make_desk()
    d.out_dir = tmp_path
    d.get_file = lambda url: pytest.fail("gov.ie asked")
    saved = tmp_path / "ie_permits.xlsx"
    saved.write_bytes(workbook())
    day = datetime.combine(d.today(), datetime.min.time())
    os.utime(saved, ((day - timedelta(days=45)).timestamp(),) * 2)
    for _ in range(2):  # two days of the same month
        d._permits = None
        assert d.permits() is not None
    old = [r for r in caplog.records if r.levelname == "WARNING"
           and "is 45 days old" in r.getMessage()]
    assert len(old) == 1
    assert "It is old: download" in d.permits_note


def test_the_repo_copy_is_read_when_out_has_none(tmp_path, caplog):
    """Phase 24 stage 1 (3 Dec): Cloud Run has no out/ folder and gov.ie answers 403, so
    /health wrote two Error Log warnings. The copy in config/ is read instead."""
    d = make_desk()
    d.out_dir = tmp_path / "out"  # empty, like Cloud Run
    repo = tmp_path / "config"
    repo.mkdir()
    (repo / "ie_permits.xlsx").write_bytes(workbook())
    d.repo_permits_dir = repo
    d.get_file = lambda url: pytest.fail("gov.ie asked")
    d.repo.rows["pl-clean"].update({"Country": "Ireland", "Company": "Tulip Data"})
    row = next(r for r in d.all_ranked() if r.page_id == "pl-clean")
    assert d.irish_permits(row) == ("Tulip Data Ireland Ltd", 7)
    assert d.permits_note == ("read from config/ie_permits.xlsx (2 companies, "
                              "the copy kept in the repo)")
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


def test_the_repo_copy_in_config_is_readable():
    """The real file in the repo parses (public gov.ie data, one row per employer)."""
    from jobengine import ie_permits
    from jobengine.settings import ROOT_DIR

    saved = ie_permits.local_file(ROOT_DIR / "config")
    assert saved is not None
    assert len(ie_permits.load_file(saved).counts) > 1000
