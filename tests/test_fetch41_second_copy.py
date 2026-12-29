"""FETCH-41 part B (28 Dec): /jd with the link of a job that has its description said so and
nothing more, while the same advert waited a second time (Quento beside Qualco Group; ITDS from
Adzuna). The waiting copy is a button now, and only a tap fills it. Made-up companies."""

import json

import pytest
from test_jd_company_link import ABOUT, desk_with, waiting_row

from jobengine.screen import jd_link
from jobengine.screen.models import JobRow

LINK = "https://apply.workable.com/dunegroup/j/C8DE4165B8/"
TITLE = "Cloud Engineer (Microsoft Azure)"


def page(title=TITLE, company="Dune Group", city="Warsaw", country="PL"):
    data = {"@type": "JobPosting", "title": title, "hiringOrganization": {"name": company},
            "description": f"<p>{ABOUT * 8}</p>",
            "jobLocation": {"address": {"addressLocality": city, "addressCountry": country}}}
    return f'<script type="application/ld+json">{json.dumps(data)}</script><h1>{title}</h1>'


def desk(verdict="Skip", described=None, waits=None, **shown):
    d = desk_with({LINK: page(**shown)})
    d.repo.rows["dune"] = {
        "Company": "Dune Group", "Role": TITLE, "City": "", "Country": "Poland",
        "Board": "Adzuna", "URL": LINK, "Status": "Screened", "Screen verdict": verdict,
        "body": [f"Description source: company page {LINK} (full)", ABOUT * 8],
        **(described or {})}
    waiting_row(d).update({"Company": "Arrakis ICT", "Role": TITLE, "City": "Warszawa",
                           "Country": "Poland", **(waits or {})})
    return d


def buttons(replies):
    return [b for r in replies for b in r.buttons if b[1].startswith("jl:")]


def test_the_quento_job_is_offered_and_filled_by_a_tap():
    d = desk()
    before = dict(d.repo.rows["dune"])
    replies = d.jd(LINK)
    assert replies[0].text.endswith("Nothing changed.")  # still says so
    assert buttons(replies) == [
        ("Arrakis ICT: Cloud Engineer (Microsoft Azure) (Warszawa, Po...", "jl:li-no-jd")]
    assert "body" not in waiting_row(d) and "New job" not in str(replies[1].buttons)
    filled = d.tap("jl:li-no-jd")
    row = waiting_row(d)
    assert "for the job Arrakis ICT, Cloud Engineer (Microsoft Azure)" in filled[0].text
    assert f"Description source: company page {LINK} (full)" in row["body"]
    assert row["Screen verdict"] != "Unscreened" and row["Company"] == "Arrakis ICT"
    assert d.repo.rows["dune"] == before  # the first copy is not touched
    assert not buttons(d.jd(LINK))  # nothing waits any more


def test_the_itds_job_with_a_cut_title_at_the_same_company():
    long = "Mid-Level Cybersecurity DevOps/SecOps Engineer"
    d = desk(described={"Role": long, "City": "Kraków"}, title=long, city="", country="",
             waits={"Company": "Dune Group", "Role": "Mid-Level SecOps/DevOps Eng",
                    "City": "Kraków"})
    replies = d.jd(LINK)  # the page names no city: the described job's own city counts
    assert [data for _label, data in buttons(replies)] == ["jl:li-no-jd"]


@pytest.mark.parametrize("waits", [
    {"City": "Kraków"}, {"City": ""},  # another city, or not known
    {"Role": "Senior " + TITLE}, {"Role": "Data Analyst"},
    {"Role": "Cloud Engineer"},  # only close, at another company
    {"Company": "Dune Group", "Role": "Senior Cloud Engineer (Microsoft Azure)"},
    {"Company": "Dune Group", "Role": "Data Analyst"}])
def test_another_job_is_not_offered(waits):
    replies = desk(waits=waits).jd(LINK)
    assert len(replies) == 1 and replies[0].text.endswith("Nothing changed.")


def test_a_described_job_without_a_verdict_is_screened_and_the_copy_offered():
    d = desk(verdict="Unscreened")
    replies = d.jd(LINK)
    assert "Screening it now" in replies[0].text
    assert [data for _label, data in buttons(replies)] == ["jl:li-no-jd"]
    assert "body" not in waiting_row(d)


def test_exact_titles_come_first_and_at_most_four():
    described = JobRow(page_id="x", company="Dune", role=TITLE, city="Warszawa")
    from jobengine.screen.add_link import PageJob

    rows = [JobRow(page_id="close", company="Dune", role="Cloud Engineer", city="Warsaw"),
            *(JobRow(page_id=f"e{n}", company=f"Firm {n}", role=TITLE, city="Warsaw")
              for n in range(5))]
    job = PageJob(company="Dune", title=TITLE, url=LINK, location="Warsaw")
    found = [r.page_id for r in jd_link.second_copies(described, job, None, rows)]
    assert found == ["e0", "e1", "e2", "e3"]
    assert [r.page_id for r in jd_link.second_copies(described, job, None, rows[:2])] == [
        "e0", "close"]
