"""FETCH-01 (9 Dec, final test /fetch): the role kept "@ Company", a B2B day rate was shown
without its period, LinkedIn links were saved with their login tokens, Adzuna jobs that lead
to NoFluffJobs got no description, and /screen offered jobs it then screened 0 of."""

import json
from datetime import date

from jobengine.apply import salary
from jobengine.sweep import fulltext
from jobengine.sweep.normalize import saved_role
from jobengine.sweep.sources import adzuna, nofluffjobs
from jobengine.sweep.sources.gmail_alerts import job_link


def test_the_role_loses_an_at_company_ending_that_names_the_company():
    assert saved_role("GCP Platform Engineer (B2B) @ Reply Polska", "Reply Polska") == \
        "GCP Platform Engineer (B2B)"
    assert saved_role("Java with DevOps Engineer @ Motorola Solutions Systems Polska",
                      "Motorola Solutions Systems Polska Sp. z o.o.") == \
        "Java with DevOps Engineer"
    # another "@" stays
    assert saved_role("DevOps Engineer @ Scale", "Acme") == "DevOps Engineer @ Scale"
    assert saved_role("  DevOps   Engineer ", "Acme") == "DevOps Engineer"


def test_a_day_rate_says_so_and_is_not_a_salary():
    day = adzuna.salary_text({"salary_min": 1200, "salary_max": 1680,
                              "salary_is_predicted": "0"}, "PLN")
    assert day == "1200 - 1680 PLN a day (Adzuna)"
    assert salary.parse_range(day) is None  # FEAT-04 never takes it for a monthly range
    assert adzuna.salary_text({"salary_min": 70000, "salary_max": 90000,
                               "salary_is_predicted": "0"}, "EUR") == \
        "70000 - 90000 EUR a year (Adzuna)"
    assert adzuna.salary_text({"salary_min": 120, "salary_max": 150,
                               "salary_is_predicted": "0"}, "PLN") == \
        "120 - 150 PLN an hour (Adzuna)"


def test_a_linkedin_link_keeps_only_the_job_address():
    href = ("https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=abc%3D%3D"
            "&refId=x&midToken=AQ&midSig=1&otpToken=secret&eid=e")
    assert job_link("LinkedIn", href, "4012345678") == \
        "https://www.linkedin.com/jobs/view/4012345678/"
    # FETCH-02: the other boards lose the mail's tracking too
    other = "https://justjoin.it/job-offer/acme-devops?utm_source=mail"
    assert job_link("JustJoin IT", other, "acme-devops") == \
        "https://justjoin.it/job-offer/acme-devops"


def nfj_page(posting):
    state = json.dumps({"POSTING": posting}).replace('"', "&q;")
    return (f'<html><body><app-root></app-root><script id="serverApp-state" '
            f'type="application/json">{state}</script></body></html>')


POSTING = {
    "id": "devops-engineer-acme-warszawa",
    "requirements": {
        "musts": [{"value": "Kubernetes", "type": "main"}, {"value": "Terraform"},
                  {"value": "AWS"}],
        "nices": [{"value": "Go"}],
        "description": "<p>We run 40 Kubernetes clusters on AWS and keep them healthy.</p>"},
    "details": {"description": "<p>You will build our platform: CI/CD with GitLab, "
                               "observability with Prometheus and Grafana, on-call in a "
                               "small SRE team.</p>"},
    "specs": {"dailyTasks": ["Automate infrastructure with Terraform",
                             "Improve deployment pipelines"]},
}


def test_the_nofluffjobs_posting_is_read_from_its_page_data():
    text = nofluffjobs.posting_text(nfj_page(POSTING))
    assert "You will build our platform" in text
    assert "Requirements: Kubernetes, Terraform, AWS" in text
    assert "Nice to have: Go" in text
    assert "- Improve deployment pipelines" in text
    assert nofluffjobs.posting_text("<html><body>nothing</body></html>") is None


def test_an_adzuna_job_that_lands_on_nofluffjobs_gets_its_description():
    from jobengine.sweep.models import Job

    job = Job(source="adzuna", board="Adzuna", company="Acme", role="DevOps Engineer",
              city="Warszawa", country="Poland",
              url="https://www.adzuna.pl/details/4321", posted_date=date(2026, 12, 9),
              salary=None, seniority=None, years_required=None,
              description="Short Adzuna snippet...", description_is_snippet=True,
              dedupe_key="acme|devops engineer|warszawa", posting_ref="adzuna:4321")
    landed = "https://nofluffjobs.com/pl/job/devops-engineer-acme-warszawa"

    def get_page(url):
        assert "linkedin" not in url
        return landed, nfj_page(POSTING)

    read = fulltext.read(job, get_page)
    assert read is not None and not read.description_is_snippet
    assert read.url == landed and "Requirements: Kubernetes" in read.description


def test_alert_links_of_other_boards_lose_the_mail_tracking():
    """FETCH-02 (9 Dec retest): JustJoin IT with utm_ and d=, Glassdoor with guid, uido,
    jrtk, IrishJobs a click.irishjobs.ie tracking link."""
    jj = ("https://justjoin.it/job-offer/acme-devops-engineer-warszawa-devops?utm_source="
          "newsletter&utm_medium=email&utm_campaign=alert&d=AbCdEf123")
    assert job_link("JustJoin IT", jj, "acme-devops-engineer-warszawa-devops") == \
        "https://justjoin.it/job-offer/acme-devops-engineer-warszawa-devops"
    gd = ("https://www.glassdoor.com/partner/jobListing.htm?pos=101&ao=1136043&s=58&guid="
          "0000018c&src=GD_JOB_AD&t=ESR&extid=1&exst=OL&ist=&ast=OL&vt=e&slr=true&cs=1_abc"
          "&cb=1702&jobListingId=1009012345678&uido=XYZ&jrtk=5-yul1-0-1hh")
    assert job_link("Glassdoor", gd, None) == \
        "https://www.glassdoor.com/partner/jobListing.htm?jobListingId=1009012345678"
    irish = ("https://click.irishjobs.ie/f/a/AbC~~/AAQRxRA~/RgRn?url=https%3A%2F%2Fwww."
             "irishjobs.ie%2Fjob%2Fdevops-engineer%2Facme-job101234567%3Futm_source%3Dalert")
    assert job_link("IrishJobs.ie", irish, None) == \
        "https://www.irishjobs.ie/job/devops-engineer/acme-job101234567"
    # a tracking link without the address inside: kept as it is (never opened)
    opaque = "https://click.irishjobs.ie/f/a/AbC~~/AAQRxRA~/RgRn"
    assert job_link("IrishJobs.ie", opaque, None) == opaque
    # another board: only the known tracking keys go
    other = "https://careers.acme.example/jobs/42?lang=en&utm_source=x&gclid=y"
    assert job_link("Other", other, None) == "https://careers.acme.example/jobs/42?lang=en"
