"""P20 (F25-32 C, 5 Dec): the approved resume PDF lived only in out/, which Cloud Run wipes on
every deploy or restart, so the drafts said "The approved resume is not in out/ any more".
Approve resume now notes the Telegram file id of the PDF you tapped under, and the drafts
download it back when out/ has no copy."""

from types import SimpleNamespace

import pytest
from test_review_one_at_a_time import make_desk

from jobengine.drive_client import DriveError
from jobengine.mail.drafter import TELEGRAM_FILE, file_parts, resume_pdf

PDF = b"%PDF-1.4 approved"


def deps(root, download=None):
    return SimpleNamespace(root=root, drive=None, telegram_download=download)


def test_the_file_value_and_its_telegram_line():
    assert file_parts("DRY RUN: out/r.pdf\nTelegram file: BQACAgI") == (
        "DRY RUN: out/r.pdf", "BQACAgI")
    assert file_parts("DRY RUN: out/r.pdf") == ("DRY RUN: out/r.pdf", "")
    assert file_parts(None) == ("", "")


def test_out_lost_the_pdf_so_it_comes_from_telegram_and_goes_back_to_out(tmp_path):
    asked = []

    def download(file_id):
        asked.append(file_id)
        return PDF

    row = {"File": f"DRY RUN: out/resumes/cv.pdf\n{TELEGRAM_FILE}BQAC-1"}
    assert resume_pdf(deps(tmp_path, download), row) == PDF
    assert asked == ["BQAC-1"]
    assert (tmp_path / "out" / "resumes" / "cv.pdf").read_bytes() == PDF
    assert resume_pdf(deps(tmp_path, download), row) == PDF
    assert asked == ["BQAC-1"]  # out/ has it again


def test_no_telegram_copy_says_rebuild_as_before(tmp_path):
    with pytest.raises(DriveError, match="not in out/ any more .cv.pdf.. Tap Rebuild"):
        resume_pdf(deps(tmp_path, lambda file_id: PDF), {"File": "DRY RUN: out/cv.pdf"})

    def fails(file_id):
        raise OSError("getFile failed")

    row = {"File": f"DRY RUN: out/cv.pdf\n{TELEGRAM_FILE}BQAC-1"}
    with pytest.raises(DriveError, match="Tap Rebuild"):
        resume_pdf(deps(tmp_path, fails), row)


def approve(d, file_id):
    d.tap("ap:pl-clean")
    log_id = d.resume.resume_log.all_rows()[0][0]
    d.tap_file = file_id  # telegram_bot.handle_callback sets it from the tapped message
    try:
        d.tap("ra:" + log_id.replace("-", ""))
    finally:
        d.tap_file = None
    return d.resume.resume_log.get(log_id)


def test_approve_notes_the_telegram_copy_of_the_pdf():
    row = approve(make_desk(), "BQAC-approved")
    first, telegram = file_parts(row["File"])
    assert first.startswith("DRY RUN: ") and first.endswith(".pdf")
    assert telegram == "BQAC-approved"


def test_without_a_pdf_in_the_tapped_message_the_file_stays_as_it_was():
    row = approve(make_desk(), None)
    assert TELEGRAM_FILE not in row["File"]


def test_the_bot_hands_the_tapped_message_pdf_to_the_desk():
    from test_telegram_bot import talk, tap

    d = make_desk()
    d.tap("ap:pl-clean")
    log_id = d.resume.resume_log.all_rows()[0][0]
    press = tap(1, "ra:" + log_id.replace("-", ""))
    press["callback_query"]["message"]["document"] = {"file_id": "BQAC-chat", "file_name": "cv.pdf"}
    talk(d, press)
    assert file_parts(d.resume.resume_log.get(log_id)["File"])[1] == "BQAC-chat"
    assert d.tap_file is None
