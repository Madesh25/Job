"""F26-07 (7 Dec, Full test 1 B-08): /add with MongoDB's own job link
(mongodb.com/careers/job/?gh_jid=8349259) said "The page does not show the job's description
in a way the bot can read", while the Greenhouse link of the same job worked. The gh_jid
names the job; the Greenhouse API is asked under the board names that fit. Made-up job."""

import json

from jobengine import http
from jobengine.screen import add_link

LINK = "https://www.mongodb.com/careers/job/?gh_jid=8349259"
API = {"title": "Senior Site Reliability Engineer", "location": {"name": "Dublin, Ireland"},
       "company_name": "MongoDB",
       "content": "&lt;p&gt;" + "You keep our Kubernetes platform reliable. " * 20 + "&lt;/p&gt;"}
BASE = "https://boards-api.greenhouse.io/v1/boards/{}/jobs/8349259"


def test_the_board_names_that_fit_the_link():
    assert add_link.gh_jid_apis(LINK, []) == [BASE.format("mongodb")]
    known = [("MongoDB", "https://boards.greenhouse.io/mongodbinc"), ("Acme", "https://acme.io")]
    assert add_link.gh_jid_apis(LINK, known) == [BASE.format("mongodbinc"),
                                                 BASE.format("mongodb")]
    assert add_link.gh_jid_apis("https://careers.example.com/job/1", known) == []


def test_add_reads_the_job_through_greenhouse():
    from test_review_one_at_a_time import make_desk

    d = make_desk()
    d.say = lambda reply: None
    asked = []

    def api(url):
        asked.append(url)
        if "mongodbinc" in url:
            raise http.HttpError("GET failed: HTTP 404", 404)
        return url, json.dumps(API)

    d.get_json_page = api
    d.reference = lambda: type("R", (), {"companies": [type("C", (), {
        "name": "MongoDB", "careers_url": "https://boards.greenhouse.io/mongodbinc"})()]})()
    job = d._greenhouse_job(LINK)
    assert asked == [BASE.format("mongodbinc"), BASE.format("mongodb")]
    assert (job.title, job.company, job.location) == (
        "Senior Site Reliability Engineer", "MongoDB", "Dublin, Ireland")
    assert job.url == LINK


def test_no_board_fits_then_the_page_is_read_as_before():
    from test_review_one_at_a_time import make_desk

    d = make_desk()

    def missing(url):
        raise http.HttpError("GET failed: HTTP 404", 404)

    d.get_json_page = missing
    assert d._greenhouse_job(LINK) is None  # /add then reads the page itself
