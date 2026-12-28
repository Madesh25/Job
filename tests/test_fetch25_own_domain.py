"""FETCH-25 step 1 (24 Dec: Knauf IT, Swisscom Rotterdam, Holafly): Teamtailor and Recruitee
career sites on the company's own domain. The pages below keep the shape of the real ones (28
Dec), with the made-up company "Dune Data"."""

import json

from test_fetch24_job_list import lookup
from test_job_links import CAREERS
from test_more_ats import ACME, keep_all

from jobengine import http
from jobengine.settings import load_settings
from jobengine.sweep import boards, fulltext, job_links
from jobengine.sweep.sources import ats

TEXT = "<p>You run Kubernetes and Terraform on AWS for the product teams.</p>" * 20
TT_HOST = "careerit.dunedata.com"
TT_JOB = f"https://{TT_HOST}/jobs/8697908-devops-engineer-m-f-d"
TEAMTAILOR_PAGE = f"""<html><head><title>Jobs - Dune Data IT</title>
<link rel="stylesheet" href="https://assets-aws.teamtailor-cdn.com/assets/careersite-415b.css">
<script src="https://assets-aws.teamtailor-cdn.com/assets/careersite-4467.js"></script></head>
<body><a href="https://{TT_HOST}/departments/platform">Platform</a></body></html>"""
TEAMTAILOR_FEED = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:tt="https://teamtailor.com/locations"><channel><title>Dune Data IT</title>
<item><title>DevOps Engineer (m/f/d)</title><description><![CDATA[{TEXT}]]></description>
<pubDate>Mon, 21 Sep 2026 10:00:00 +0200</pubDate><link>{TT_JOB}</link>
<remoteStatus>hybrid</remoteStatus><guid>7ad8a27f-c956</guid>
<tt:locations><tt:location><tt:city>Amsterdam</tt:city><tt:country>Netherlands</tt:country>
</tt:location></tt:locations></item></channel></rss>"""
RE_HOST = "rotterdam.dunedata.com"
RE_JOB = f"https://{RE_HOST}/o/devops-engineer"
RECRUITEE_PAGE = """<html><head><title>Dune Data</title><link rel="shortcut icon"
href="https://careers.recruiteecdn.com/image/upload/w_100/production/images/BnLj/x.png"></head>
<body><a href="/o/devops-engineer">DevOps Engineer</a></body></html>"""
RECRUITEE_OFFERS = json.dumps({"offers": [{
    "id": 2813379, "title": "DevOps Engineer", "status": "published", "careers_url": RE_JOB,
    "locations": [{"city": "Amsterdam", "country": "Netherlands"}], "hybrid": True, "remote": False,
    "published_at": "2026-09-21 08:00:00 UTC", "description": TEXT,
    "requirements": "<p>3 years of Linux</p>"}]})


def test_the_page_says_which_system_it_is():
    assert ats.board_in_page(f"https://{TT_HOST}/jobs", TEAMTAILOR_PAGE) == ats.Board(
        "teamtailor", TT_HOST, host=TT_HOST)
    assert ats.board_in_page(f"https://{RE_HOST}/", RECRUITEE_PAGE) == ats.Board(
        "recruitee", RE_HOST, host=RE_HOST)
    # the usual addresses keep their short form
    assert ats.board_in_page("https://dune.teamtailor.com/jobs", TEAMTAILOR_PAGE) == ats.Board(
        "teamtailor", "dune")


def test_a_company_page_with_only_a_picture_or_a_widget_is_no_board():
    widget = '<script src="https://scripts.teamtailor-cdn.com/widgets/production/jobs.js">'
    assert ats.board_in_page("https://www.dunedata.com/careers", widget) is None
    picture = '<img src="https://careers.recruiteecdn.com/image/upload/x.png">'
    assert ats.board_in_page("https://www.dunedata.com/careers", picture) is None


def test_the_feeds_are_read_on_the_companys_domain():
    asked = []

    def page(url):
        asked.append(url)
        return url, RECRUITEE_OFFERS if url.endswith("/api/offers/") else TEAMTAILOR_FEED

    def get(url, params):
        raise AssertionError("the allowlisted API reader is not used for a company's domain")

    s = load_settings("dev")
    for host, system, link in ((TT_HOST, "teamtailor", TT_JOB), (RE_HOST, "recruitee", RE_JOB)):
        board = ats.Board(system, host, host=host)
        [job] = boards.read_board(s, ACME, board, get, None, page, None, feed=page)
        assert (job.location_text, job.url) == ("Amsterdam, Netherlands", link)
        assert len(job.description) > 600 and job.posting_id.startswith(f"{system}-{host}-")
        assert ats.Board.from_dict(board.as_dict()) == board  # kept between two /fetch runs
    assert asked == [f"https://{TT_HOST}/jobs.rss", f"https://{RE_HOST}/api/offers/"]


def test_an_answer_that_is_no_json_gives_no_jobs():
    board = ats.Board("recruitee", RE_HOST, host=RE_HOST)
    postings, _, _ = ats.recruitee(ACME, board, None, keep_all, lambda url: (url, "<html>"))
    assert postings == []


def test_the_page_readers_accept_the_offers_answer():
    assert fulltext.wants_json(f"https://{RE_HOST}/api/offers/")
    assert not fulltext.wants_json(f"https://{RE_HOST}/o/devops-engineer")


def test_a_waiting_job_gets_its_text_from_the_companys_own_board():
    for page, feed_url, feed, link in (
            (TEAMTAILOR_PAGE, "/jobs.rss", TEAMTAILOR_FEED, TT_JOB),
            (RECRUITEE_PAGE, "/api/offers/", RECRUITEE_OFFERS, RE_JOB)):
        careers = link.split("/jobs/")[0].split("/o/")[0] + "/"
        d, result = lookup({careers: page, careers.rstrip("/") + feed_url: feed},
                           careers=careers)
        assert len(result.labels) == 1, result
        assert d.repo.rows["p0"]["URL"] == link
        assert "You run Kubernetes" in " ".join(d.repo.rows["p0"]["body"])


def test_a_company_page_that_links_to_its_own_job_site():
    """careers page -> careerit.<company>: one click further."""
    d, result = lookup({CAREERS: f'<a href="https://{TT_HOST}/jobs">Vacancies</a>',
                        f"https://{TT_HOST}/jobs": TEAMTAILOR_PAGE,
                        f"https://{TT_HOST}/jobs.rss": TEAMTAILOR_FEED})
    assert len(result.labels) == 1 and d.repo.rows["p0"]["URL"] == TT_JOB


def test_fetch_reads_a_target_companys_own_board():
    from jobengine.sweep.models import TargetCompany

    pages = {f"https://{RE_HOST}/": RECRUITEE_PAGE, f"https://{RE_HOST}/api/offers/":
             RECRUITEE_OFFERS}

    def page(url):
        if url not in pages:
            raise http.HttpError("GET failed", status=404)
        return url, pages[url]

    dune = TargetCompany("Dune Data", f"https://{RE_HOST}/", "Unknown", True, None)
    result = ats.fetch(load_settings("dev"), [dune], keep_all, get=lambda u, p: {},
                       post=lambda u, b: {}, page=page)
    assert [p.url for p in result.postings] == [RE_JOB]
    assert job_links.LOOKUP_VERSION >= 18
