"""F26-01 (7 Dec, Full test 1 D-12): /add on the MongoDB row, which had a resume, set its
Status back to Approved; Approve resume left it there, and I applied answered "Already handled
(Status is Approved)". Made-up company (the /add fixture)."""

import tempfile
from pathlib import Path

from test_add_link import URL, desk_with
from test_telegram_bot import fake_rendering


def added_twice():
    d = desk_with()
    fake_rendering(d, Path(tempfile.mkdtemp()))
    d.add_command(URL)
    page_id, row = next((p, r) for p, r in d.repo.rows.items()
                        if r.get("Company") == "Wisla Data")
    assert row["Status"] == "Resume built"
    d.add_command(URL)  # the same job again (the 7 Dec /add of an existing row)
    return d, page_id


def test_add_on_a_row_with_a_resume_keeps_its_status():
    d, page_id = added_twice()
    assert d.repo.rows[page_id]["Status"] == "Resume built"


def test_approve_then_i_applied_marks_it_applied():
    d, page_id = added_twice()
    log_id = next(pid for pid, v in d.resume.resume_log.all_rows()
                  if page_id in (v.get("Job") or []))
    d.tap("ra:" + log_id.replace("-", ""))
    text = d.tap(f"ia:{page_id}")[0].text
    assert text.startswith("Marked as applied on ")
    assert d.repo.rows[page_id]["Status"] == "Applied"
