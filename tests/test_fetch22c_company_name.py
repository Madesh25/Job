"""FETCH-22 part C (24 Dec): the company is searched for as people name it (no legal form,
"Bank Abp" or "Oddział w Polsce"), and a careers site found only by its name counts only when
its text names the company ('Link Group', 'TGS', Robin AI is not Robin Radar)."""

from test_job_links import BOARDS, Search, careers_page, deps, row

from jobengine.sweep import job_links


def test_search_names_without_legal_and_branch_words():
    assert job_links.search_name("TOYOTA MOTOR EUROPE NV/SA  ODDZIAŁ W POLSCE") == (
        "TOYOTA MOTOR EUROPE")
    assert job_links.search_name("Nordea Bank Abp") == "Nordea"
    assert job_links.search_name("Darize Sp. z o.o.") == "Darize"
    assert job_links.search_name("Prosta Firma Prosta Spółka Akcyjna") == "Prosta Firma"
    assert job_links.search_name("Global Payments Inc.") == "Global Payments"
    assert job_links.search_name("Sii") == "Sii"


def test_the_search_is_sent_with_the_plain_name():
    search = Search()
    d = deps([row(company="Nordea Bank Abp", city="Warszawa", country="Poland")], llm=search)
    job_links.run(d, BOARDS)
    assert search.calls and all(c[1].startswith("Company: Nordea\n") for c in search.calls)


def test_a_site_found_by_name_must_name_the_company():
    robin = "https://www.robinradar.com/careers"
    page = careers_page(("/careers/1", "DevOps Engineer"), ("/careers/2", "QA Engineer"),
                        ("/careers/3", "Data Engineer")).replace("Dune Data", "Robin Radar Systems")
    d = deps([row(company="Robin AI")], pages={robin: page}, llm=Search(careers=robin))
    job_links.run(d, BOARDS)
    assert d.state.get(job_links.KEY)["sites"]["robin ai"]["url"] == ""
    assert job_links.text_names(page, "Robin Radar Systems B.V.")
    assert job_links.text_names("<p>Join Capgemini in Utrecht</p>", "Capgemini Polska Sp. z o.o.")
    assert not job_links.text_names("<p>Link Group Australia</p>", "TGS")
