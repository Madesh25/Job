"""FETCH-18 step 1.1 (23 Dec, DEV): JPMorganChase's job was on its Oracle job list, but "its
page could not be read": an Oracle job page is a JavaScript app with no text, and the direct
job link search read only the page. Its own public detail call has the whole job."""

import json

from test_full_descriptions import DETAIL, ORACLE_URL, pages

from jobengine.bot_state import FakeBotState
from jobengine.notion_repo import FakeJobsRepo
from jobengine.settings import load_settings
from jobengine.sweep import job_links

EMPTY_APP = "<html><body><div id='app'></div><script src='app.js'></script></body></html>"


def deps(get_page):
    return job_links.Deps(s=load_settings("local", {}), repo=FakeJobsRepo([]), page=get_page,
                          state=FakeBotState())


def test_an_oracle_job_page_is_read_from_its_detail_call():
    get_page = pages({"recruitingCEJobRequisitionDetails": json.dumps(DETAIL),
                      "/hcmUI/": EMPTY_APP})
    text = job_links._page_text(deps(get_page), ORACLE_URL)
    assert text and "Responsibilities" in text and "3+ years with Terraform" in text
    assert len(text) >= job_links._full_min(deps(get_page))
    assert get_page.seen == [get_page.seen[0]] and "hcmRestApi" in get_page.seen[0]


def test_a_failed_detail_call_falls_back_to_the_page():
    get_page = pages({"/hcmUI/": EMPTY_APP})  # the detail call answers 404
    assert job_links._page_text(deps(get_page), ORACLE_URL) in (None, "")
    assert any("/hcmUI/" in u for u in get_page.seen)  # the page itself was still tried


def test_other_pages_are_read_as_before():
    get_page = pages({"careers.acme.com": "<html><body><h1>DevOps</h1><p>text</p></body></html>"})
    job_links._page_text(deps(get_page), "https://careers.acme.com/jobs/1")
    assert get_page.seen == ["https://careers.acme.com/jobs/1"]
