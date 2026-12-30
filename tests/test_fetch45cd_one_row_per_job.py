"""FETCH-45 C and D (30 Dec, your rule "no duplicates"): in prod Axient had 3 rows in "JD research"
and eight companies 2, because the same job got a row for each cause; one DEV /fetch added 155."""

import pytest
from test_fetch43_jd_research import NO_CAREERS, TODAY, World, job, lines, pid
from test_telegram_bot import settings

from jobengine.sweep import jd_research as jr

BLOCKED = "the site did not answer the bot (HTTP 403)."
CLEAR = "Careers page not found or wrong"


def hand(n, cause="Not clear yet", company="Dune Pensions", **more):
    """A row the testing chat wrote."""
    return {"Job": f"{company}, Azure DevOps", "Company": company, "Research": "To do",
            "Root cause": cause, "What the bot wrote": "by hand", "Researcher": "Claude Code",
            "Job row": f"https://app.notion.com/p/{pid(n)}?pvs=204", **more}


def causes(w):
    return [p["values"]["Root cause"] for p in w.open_rows()]


def test_another_cause_never_opens_a_second_row_for_the_same_job():
    w = World(job(1))
    w.fetch({}, unreached=[pid(1)])
    w.fetch({pid(1): NO_CAREERS})
    w.fetch({pid(1): BLOCKED})
    [row] = w.table.pages
    assert row["values"]["Root cause"] == jr.BLOCKED and row["values"]["Jobs affected"] == 1


def test_a_cause_a_person_wrote_stays_and_an_unclear_one_gets_clear():
    w = World(job(1), rows=[hand(1, "Wrong company name in the row")])
    assert w.fetch({pid(1): NO_CAREERS}).new == 0
    assert causes(w) == ["Wrong company name in the row"]
    assert w.table.pages[0]["values"]["What the bot wrote"] == "by hand"
    w = World(job(1), rows=[hand(1)])
    assert w.fetch({pid(1): NO_CAREERS}).new == 0 and causes(w) == [CLEAR]


def test_a_job_on_three_open_rows_keeps_one():
    w = World(job(1), rows=[hand(1), hand(1, CLEAR), hand(1, jr.BLOCKED, Researcher="Bot")])
    w.fetch({pid(1): NO_CAREERS})
    assert causes(w) == [CLEAR]  # the one a person wrote
    assert [p["values"]["Research"] for p in w.table.pages] == ["Done", "To do", "Done"]
    assert all("What I found" not in p["values"] for p in w.table.pages)
    calls = list(w.table.calls)
    w.fetch()
    assert w.table.calls == calls  # it stays so, without a write


def test_a_job_in_the_lines_of_a_row_is_found_there():
    w = World(job(1), job(2, role="SRE"), rows=[hand(9), hand(8, CLEAR)])
    w.table.pages[0]["lines"] = [f"- SRE (Zeist) https://app.notion.com/p/{pid(2)}?pvs=204"]
    w.fetch({pid(2): NO_CAREERS, pid(1): NO_CAREERS})
    first, second = w.table.pages
    # job 2 leaves the unclear row for the one with its cause, where job 1 is too
    assert pid(2) not in "".join(t for t in lines(first) if t.startswith("Open"))
    assert pid(1) in str(lines(second)) and pid(2) in str(lines(second))
    assert len(w.table.pages) == 2


def test_the_job_sites_row_and_the_companys_row_do_not_both_have_it():
    site = {"Board": "IrishJobs.ie", "URL": "https://www.irishjobs.ie/jobs/devops?sort=2"}
    w = World(job(1, "Reperio", **site), rows=[hand(1, CLEAR, "Reperio")])
    w.fetch({pid(1): NO_CAREERS})
    assert causes(w) == [CLEAR]


def test_not_clear_yet_joins_the_companys_row():
    w = World(job(1), job(2, role="SRE"))
    assert w.fetch({pid(1): NO_CAREERS}, unreached=[pid(2)]).new == 1
    [row] = w.table.pages
    assert row["values"]["Root cause"] == CLEAR and row["values"]["Jobs affected"] == 2
    w.repo.rows[pid(3)] = {k: v for k, v in job(3, role="Platform").items() if k != "page_id"}
    assert w.fetch(unreached=[pid(3)]).new == 0 and row["values"]["Jobs affected"] == 3


def test_two_clear_causes_of_one_company_are_two_problems():
    w = World(job(1), job(2, role="SRE"))
    w.fetch({pid(1): NO_CAREERS, pid(2): BLOCKED})
    assert sorted(causes(w)) == sorted([CLEAR, jr.BLOCKED])


def test_dev_joins_a_row_and_adds_none():
    w = World(job(1), job(2, "Caladan"), rows=[hand(9, CLEAR)], env="dev")
    out = w.fetch({pid(1): NO_CAREERS, pid(2): NO_CAREERS}, new_rows=False)
    [row] = w.table.pages
    assert out.new == 0 and row["values"]["Jobs affected"] == 2
    assert w.fetch(today=TODAY, new_rows=False).new == 0


@pytest.mark.parametrize("env, adds", [("dev", False), ("prod", True)])
def test_only_prod_adds_rows(env, adds):
    assert bool(settings(env).sweep["jd_research_new_rows"]) is adds
