"""APPLY-11 (16 Dec, Run Log '/runnow apply 16:12', Reperio on Cloud Run): the job was queued
because its resume r2 is approved, but its File is 'DRY RUN: out/...' (built in a dry run on the
laptop, no Drive file), so the form said "your resume: no approved resume for this job". Of 20
approved resumes on DEV, 15 were like that."""

from datetime import datetime

from test_apply_queue import make_desk
from test_telegram_bot import Clock, settings

from jobengine.apply import form_bot
from jobengine.apply.form_bot import Answer, Field
from jobengine.mail.drafter import pdf_missing
from jobengine.screen.desk import fake_desk
from jobengine.sweep.fakes import FAKE_TODAY
from jobengine.track import run_log


def test_which_files_the_bot_can_open(tmp_path):
    d = fake_desk(settings(), FAKE_TODAY, now=Clock())
    d.mail.root = tmp_path
    assert pdf_missing(d.mail, {"File": "DRY RUN: out/Madeshwaran_Devops_Reperio.pdf"}) == (
        "it was built in a dry run, so there is no Drive file")
    assert pdf_missing(d.mail, {"File": "ON THIS COMPUTER: out/x.pdf"}) == (
        "it is only on the computer that built it")
    assert pdf_missing(d.mail, {"File": "DRY RUN: out/x.pdf\nTelegram file: AbC"}) == ""
    assert pdf_missing(d.mail, {"File": "1aBcDriveFileId"}) == ""
    assert pdf_missing(d.mail, {}) == "it has no file"
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "x.pdf").write_bytes(b"%PDF")
    assert pdf_missing(d.mail, {"File": "DRY RUN: out/x.pdf"}) == ""


def test_a_resume_without_a_file_is_not_queued_and_status_says_why():
    d = make_desk()
    first = list(d.repo.rows)[0]
    for row_id, _row in d.resume.resume_log.rows_for_job(first):
        d.resume.resume_log.update(row_id, {"File": "DRY RUN: out/Madeshwaran_Devops_Reperio.pdf"})
    [head] = d.autoapply_command("")
    assert head.text.startswith("Queued 3 job(s) to fill")
    assert ("1 approved resume(s) have no file the bot can open (built in a dry run, or only "
            "on your laptop): not queued.") in head.text


def test_the_form_and_the_run_log_tell_the_truth(monkeypatch):
    d = fake_desk(settings().model_copy(update={"app_env": "dev"}), FAKE_TODAY, now=Clock())
    page_id = next(iter(d.repo.rows))
    d.repo.rows[page_id]["URL"] = "https://jobs.example.com/job/1"
    d.resume.resume_log.create({"Job": [page_id], "Revision": 2, "Approved": True,
                                "File": "DRY RUN: out/Madeshwaran_Devops_Reperio.pdf"}, [])
    cv = Field("0", "file", "Upload your CV", required=True)
    monkeypatch.setattr(form_bot, "dry_run", lambda *a, **k: form_bot.Result(
        url=a[1], answers=[Answer(cv, note=form_bot.NO_APPROVED_RESUME)]))

    class Table:
        rows = []

        def create(self, row, lines=None):
            self.rows.append((row, lines or []))

    table = Table()
    with run_log.recorded("/dryrun", table, lambda: datetime(2026, 12, 16, 16, 12)) as run:
        run.note(d.dry_run_job(page_id))
    text = "\n".join(lines for _row, page in table.rows for lines in page)
    assert ("your resume: the approved resume (r2) has no file the bot can open: it was built "
            "in a dry run, so there is no Drive file. Tap Rebuild on its card and approve it "
            "again") in text
    assert "no approved resume for this job" not in text
    assert table.rows[0][0]["Summary"].splitlines()[0].endswith("; CV missing: no PDF")
