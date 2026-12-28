"""FETCH-41 part C (28 Dec): JustRelate's page has the heading "DevOps Engineer (m/f/d)", but
its JobPosting data is about a "Senior Account Manager (m/f/d)" in Paris. The heading and the
visible text count then, not the data. Made-up company and texts."""

import json

import pytest
from test_jd_company_link import ABOUT, desk_with, waiting_row

from jobengine.screen.add_link import read_page
from jobengine.sweep import fulltext, job_links, page_data

URL = "https://www.arrakisrelate.example/devops-engineer-germany-or-poland-21a251213fae874b"
SALES = "You sell our software to large customers in France and keep them happy. " * 9


def posting(title, text=SALES, city="Paris", country="FR"):
    data = {"@type": "JobPosting", "title": title, "description": text,
            "hiringOrganization": {"name": "Arrakis Relate"}, "validThrough": "2026-01-01",
            "jobLocation": {"address": {"addressLocality": city, "addressCountry": country}}}
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'


def page(*data, h1="DevOps Engineer (m/f/d)", heads=1):
    return (f"<html><head><title>{h1} | Arrakis Relate</title>{''.join(data)}"
            '<meta property="og:site_name" content="Arrakis Relate"></head><body><main>'
            f"{f'<h1>{h1}</h1>' * heads}<p>{ABOUT * 8}</p></main></body></html>")


def test_the_justrelate_page():
    html = page(posting("Senior Account Manager (m/f/d)"))
    job = read_page(URL, html)
    assert job.title == "DevOps Engineer (m/f/d)" and job.company == "Arrakis Relate"
    assert "Kubernetes" in job.description and "France" not in job.description
    assert not job.location and not job.valid_through  # Paris and the date are the other job's
    # /fetch reads the same way: the other job's title is not this page's
    assert "Kubernetes" in fulltext.extract(html)
    assert "Senior Account Manager (m/f/d)" not in job_links.page_titles(html)


def test_jd_fills_the_waiting_job_with_the_right_text():
    d = desk_with({URL: page(posting("Senior Account Manager (m/f/d)"))})
    waiting_row(d).update({"Company": "Arrakis Relate", "Role": "DevOps Engineer",
                           "City": "", "Country": "Poland"})
    replies = d.jd(URL)
    body = "\n".join(waiting_row(d)["body"])
    assert "Arrakis Relate, DevOps Engineer" in replies[0].text
    assert "Kubernetes" in body and "France" not in body


@pytest.mark.parametrize("title", [
    "DevOps Engineer", "DevOps Engineer (m/w/d) - Remote, Poland", "Inżynier DevOps",
    "Cloud DevOps Engineer", "Engineer"])
def test_another_spelling_of_the_same_job_keeps_the_data(title):
    job = read_page(URL, page(posting(title, ABOUT * 9, "Warsaw", "PL")))
    assert job.title == title and "Warsaw" in job.location


@pytest.mark.parametrize("h1, title", [
    ("DevOps Engineer", "Senior DevOps Engineer"), ("DevOps Engineer", "Data Engineer"),
    ("Azure Data Engineer", "Azure DevOps Engineer"), ("Cloud Engineer", "Cloud Architect"),
    ("Senior Cloud Engineer", "Cloud Engineer")])
def test_another_job_or_level_is_left_out(h1, title):
    job = read_page(URL, page(posting(title), h1=h1))
    assert job.title == h1 and "France" not in job.description


@pytest.mark.parametrize("h1, heads", [
    ("Join our team in Poland", 1), ("Arrakis Relate", 1), ("", 1)])
def test_a_heading_that_is_no_job_title_changes_nothing(h1, heads):
    job = read_page(URL, page(posting("Senior Account Manager"), h1=h1, heads=heads))
    assert job.title == "Senior Account Manager" and "France" in job.description


def test_two_headings_change_nothing():
    html = page(posting("Senior Account Manager")) + "<h1>Data Engineer</h1>"
    assert read_page(URL, html).title == "Senior Account Manager"


def test_of_two_jobs_in_the_data_the_one_of_the_heading_counts():
    html = page(posting("Senior Account Manager"),
                posting("DevOps Engineer (m/f/d)", ABOUT * 9, "Warsaw", "PL"))
    job = read_page(URL, html)
    assert job.title == "DevOps Engineer (m/f/d)" and "Warsaw" in job.location


def test_senior_is_sr():
    assert page_data.same_job("Sr. Cloud Engineer", "Senior Cloud Engineer")
