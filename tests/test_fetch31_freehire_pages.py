"""FETCH-31 (24 Dec): the freehire.me source stopped after page 1, because the jobs without a
company were dropped before the page was counted. The answer's own size decides now, up to 4
pages, and a company name that is a web address is no company."""

from test_fetch27_freehire import hit
from test_fetch29_freehire_source import answers, one_term

from jobengine.sweep import freehire
from jobengine.sweep.sources import freehire as source


def test_a_full_page_with_items_without_a_company_reads_the_next_page(freehire_quiet):
    first = [hit(slug=f"job-{n}") for n in range(90)] + [
        hit(company="", slug=f"none-{n}") for n in range(10)]
    calls = answers(freehire_quiet, first, [hit(slug="page-2")])
    result = source.fetch(one_term())
    assert [c["offset"] for c in calls] == [0, 100]
    assert len(result.postings) == 91
    assert "freehire.me: 2 page(s) read for 1 search terms, 91 postings" in result.notes[-1]


def test_a_page_of_sixty_is_the_last(freehire_quiet):
    calls = answers(freehire_quiet, [hit(slug=f"job-{n}") for n in range(60)])
    source.fetch(one_term())
    assert [c["offset"] for c in calls] == [0]


def test_at_most_four_pages(freehire_quiet):
    pages = [[hit(slug=f"p{p}-{n}") for n in range(100)] for p in range(6)]
    calls = answers(freehire_quiet, *pages)
    assert len(source.fetch(one_term()).postings) == 400
    assert [c["offset"] for c in calls] == [0, 100, 200, 300]


def test_a_web_address_is_no_company():
    assert freehire.company_name("hdpc.fa.us2.oraclecloud.com/") == ""
    assert freehire.company_name("https://careers.example.com/jobs") == ""
    assert freehire.company_name("Goldman Sachs") == "Goldman Sachs"
    assert freehire.company_name("Booking.com B.V.") == "Booking.com B.V."
    assert freehire.to_hit(hit(company="hdpc.fa.us2.oraclecloud.com/")) is None
