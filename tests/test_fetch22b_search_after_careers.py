"""FETCH-22 part B (24 Dec): a careers page that lists no jobs or not this one is no proof,
so the job itself is searched for (one search a job, inside the AI money cap); and the usual
careers addresses (careers.<name>.com, jobs.<name>.com, www.<name>.<country>/careers) are
tried before any AI search. Made-up company "Dune Data"."""

from test_job_links import (
    BOARDS,
    CAREERS,
    Search,
    careers_page,
    deps,
    job_page,
    list_page,
    row,
)

from jobengine.sweep import job_links

FOUND = "https://www.dunedata.com/jobs/devops-engineer-amsterdam-42"


def test_a_careers_page_without_this_job_is_followed_by_one_search():
    """Nordea, Wageningen University, EPAM: the page read listed other jobs only."""
    search = Search(FOUND)
    pages = {CAREERS: list_page("Data Engineer", "QA Engineer", "Product Manager"),
             FOUND: job_page("DevOps Engineer")}
    d = deps([row()], pages=pages, llm=search, careers={"dune data": CAREERS})
    result = job_links.run(d, BOARDS)
    assert result.labels == ["Dune Data, DevOps Engineer (web search)"]
    assert d.repo.rows["p0"]["URL"] == FOUND
    assert len(search.calls) == 1 and "Job title: DevOps Engineer" in search.calls[0][1]


def test_one_search_a_job_when_its_careers_page_took_the_search():
    search = Search(FOUND, careers=CAREERS)
    pages = {CAREERS: list_page("Data Engineer", "QA Engineer", "Product Manager"),
             FOUND: job_page("DevOps Engineer")}
    d = deps([row()], pages=pages, llm=search)
    result = job_links.run(d, BOARDS)
    assert result.labels == []
    assert [c[1] for c in search.calls] == ["Company: Dune Data\nCountry: Netherlands"]


def test_a_guessed_careers_address_is_used_without_any_search():
    guessed = "https://careers.dunedata.com/"
    job = "https://careers.dunedata.com/devops-engineer-amsterdam"
    page = careers_page((job, "DevOps Engineer"), ("/data", "Data Engineer"),
                        ("/qa", "QA Engineer"))
    d = deps([row()], pages={guessed: page, job: job_page("DevOps Engineer")}, llm=None)
    result = job_links.run(d, BOARDS)
    assert result.labels == ["Dune Data, DevOps Engineer (careers page)"]
    assert d.state.get(job_links.KEY)["sites"]["dune data"]["url"] == guessed
    assert job_links.guessed_sites("Solas IT", "Ireland") == [
        "https://careers.solasit.com/", "https://jobs.solasit.com/",
        "https://www.solasit.ie/careers"]


def test_a_guessed_address_of_another_company_is_not_taken():
    guessed = "https://careers.dunedata.com/"
    other = careers_page(("/x", "DevOps Engineer")).replace("Dune Data", "Dune Holidays")
    search = Search(careers=CAREERS)
    d = deps([row()], pages={guessed: other, CAREERS: list_page("Data Engineer", "QA")},
             llm=search)
    job_links.run(d, BOARDS)
    assert d.state.get(job_links.KEY)["sites"]["dune data"]["url"] == CAREERS
