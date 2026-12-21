"""APPLY-13 (21 Dec 18:42 IST, MongoDB on Greenhouse, queue on Cloud Run): "Company careers
page" found no option next to "MongoDB Careers Page"; the newsletter and job-alert Yes/No
questions were left empty; the cover letter's upload was "a file: you attach it"."""

from jobengine.apply import form_bot
from jobengine.apply.form_bot import Field

HEARD = ["LinkedIn", "Glassdoor", "MongoDB Careers Page", "Career Fair", "MongoDB Employee",
         "MongoDB Event", "Other"]


def one(field, saved=()):
    return form_bot.plan([field], {"first_name": "M"}, list(saved))[0]


def test_the_companys_careers_page_is_chosen():
    field = Field("h", "select", "How did you learn about this job?", options=HEARD)
    got = one(field, [{"q": "How did you learn about this job", "a": "Company careers page"}])
    assert got.value == "MongoDB Careers Page"


def test_marketing_and_job_alert_opt_ins_get_no():
    for label in ("Would you like to stay up to date with MongoDB Culture and Careers content?",
                  "Receive alerts for similar jobs?"):
        got = one(Field("o", "select", label, options=["Yes", "No"]))
        assert (got.value, got.source) == ("No", "optin")
    assert "opt-in" in form_bot.SOURCES["optin"]


def test_your_saved_answer_wins_over_the_opt_in_rule():
    field = Field("o", "radio", "Receive alerts for similar jobs?", options=["Yes", "No"])
    assert one(field, [{"q": "Receive alerts for similar jobs", "a": "Yes"}]).value == "Yes"


def test_the_cover_letter_upload_says_where_its_text_is():
    field = Field("c", "file", "Cover Letter", hint="cover_letter")
    assert one(field).note == form_bot.COVER_NOTE
    assert one(Field("x", "file", "Portfolio")).note == "a file: you attach it"


# APPLY-13 retest (21 Dec 21:02 IST): MongoDB's real list has two careers pages.
MONGODB = ["LinkedIn", "Glassdoor", "Indeed", "College Careers Page / Event",
           "MongoDB Careers Page", "MongoDB Employee", "MongoDB Event", "Other"]


def test_the_companys_careers_page_not_the_college_one():
    field = Field("h", "select", "How did you learn about this job?", options=MONGODB)
    got = one(field, [{"q": "How did you learn about this job", "a": "Company careers page"}])
    assert got.value == "MongoDB Careers Page"
