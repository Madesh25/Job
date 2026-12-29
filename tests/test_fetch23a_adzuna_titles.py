"""FETCH-23 part A (24 Dec): Adzuna rewrites titles ("Azure Cloud Platform Engineer | Digital
Transformation" for the ICC's "Cloud Platform Engineer (P-3)"). For an Adzuna row only, the
main words are compared, with the row's city as a second proof and only when exactly one job
fits. Every other board keeps the exact title rule. Made-up company "Dune Data"."""

from test_job_links import CAREERS, board_api, careers_page, deps, job_page, row

from jobengine.sweep import job_links

ADZUNA = "https://www.adzuna.nl/details/6000000001"
JOB = "https://boards.greenhouse.io/dunedata/jobs/7"


def adzuna_row(role, city="Amsterdam"):
    return row(role=role, city=city, Board="Adzuna", URL=ADZUNA)


def run(rows, postings=(), pages=None, careers=None):
    d = deps(rows, pages=pages or {JOB: job_page("Cloud Platform Engineer (P-3)")},
             get=board_api(list(postings)), careers=careers)
    return d, job_links.run(d, ("Adzuna", "LinkedIn"))


def test_the_examples_fit_by_their_main_words():
    assert job_links.loose_title("Cloud Platform Engineer (P-3)",
                                 "Azure Cloud Platform Engineer | Digital Transformation")
    assert job_links.loose_title("DevOps Engineer",
                                 "MAS DevOps Engineer: Cloud Automation & Security")
    assert job_links.loose_title("Platform / DevOps Engineer",
                                 "Platform & DevOps Engineer \u2014 Sustainable Data SaaS")
    assert not job_links.loose_title("Senior DevOps Engineer", "DevOps Engineer")
    assert not job_links.loose_title("Data Engineer", "DevOps Engineer")


def test_an_adzuna_title_finds_the_one_job_in_its_city():
    d, result = run([adzuna_row("Azure Cloud Platform Engineer | Digital Transformation")],
                    [("Cloud Platform Engineer (P-3)", "Amsterdam, Netherlands", JOB),
                     ("Data Engineer", "Amsterdam, Netherlands", "https://x.example/2")])
    assert result.labels == [
        "Dune Data, Azure Cloud Platform Engineer | Digital Transformation (company job board)"]
    assert d.repo.rows["p0"]["URL"] == JOB


def test_another_city_or_two_jobs_that_fit_give_nothing():
    _d, result = run([adzuna_row("Azure Cloud Platform Engineer | Digital Transformation")],
                     [("Cloud Platform Engineer (P-3)", "Rotterdam, Netherlands", JOB)])
    assert result.labels == []
    _d, result = run([adzuna_row("Azure Cloud Platform Engineer | Digital Transformation")],
                     [("Cloud Platform Engineer (P-3)", "Amsterdam, Netherlands", JOB),
                      ("Cloud Platform Engineer (P-4)", "Amsterdam", "https://x.example/3")])
    assert result.labels == []


def test_other_boards_keep_the_exact_title():
    _d, result = run([row(role="Azure Cloud Platform Engineer | Digital Transformation")],
                     [("Cloud Platform Engineer (P-3)", "Amsterdam, Netherlands", JOB)])
    assert result.labels == []


def test_a_careers_page_link_with_the_main_words_and_the_city_on_its_page():
    job = "https://www.dunedata.com/careers/cloud-platform-engineer"
    page = careers_page((job, "Cloud Platform Engineer (P-3)"), ("/data", "Data Engineer"),
                        ("/qa", "QA Engineer"))
    text = "You run our Azure landing zones in Amsterdam with Terraform and Kubernetes. " * 15
    pages = {CAREERS: page, job: job_page("Cloud Platform Engineer (P-3)", text=text)}
    d, result = run([adzuna_row("Azure Cloud Platform Engineer | Digital Transformation")],
                    pages=pages, careers={"dune data": CAREERS})
    assert result.labels == [
        "Dune Data, Azure Cloud Platform Engineer | Digital Transformation (careers page)"]
    # without the city on the job's page: no second proof, nothing taken
    pages[job] = job_page("Cloud Platform Engineer (P-3)",
                          text=text.replace("Amsterdam", "the office"))
    d, result = run([adzuna_row("Azure Cloud Platform Engineer | Digital Transformation")],
                    pages=pages, careers={"dune data": CAREERS})
    assert result.labels == []
