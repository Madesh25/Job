"""RESUME-09 (14 Dec, resume tests): Funda looks for a Site Reliability Engineer and the row with
Prometheus, Grafana and on-call stood last, under "Also worked with"; PwC asks for Linux first
and got it there too. A main row the job asks for stays in the main table."""

from resume_helpers import master, plan

from jobengine.resume.builder import keep_main

M = master()
MAIN = [(r.label, list(r.items)) for r in M.skills_main]
ALSO = [(r.label, list(r.items)) for r in M.skills_also]


def moved(*labels, rename=None):
    """The unchanged plan with these main rows moved to the end of "Also worked with"."""
    down = [((rename or {}).get(n, n), i) for n, i in MAIN if n in labels]
    return plan(M, skills_main=[r for r in MAIN if r[0] not in labels], skills_also=ALSO + down)


def labels(rows):
    return [r.label for r in rows]


def test_a_row_the_job_asks_for_comes_back_up():
    p = moved("Observability", "Systems & Scripting")
    keep_main(p, M, ["Prometheus", "Terraform"])
    assert labels(p.skills_main)[-1] == "Observability"
    assert "Observability" not in labels(p.skills_also)
    assert "Systems & Scripting" in labels(p.skills_also)  # the job does not name it
    keep_main(p, M, ["Linux"])
    assert labels(p.skills_main)[-1] == "Systems & Scripting"
    assert labels(p.skills_also) == [n for n, _ in ALSO]


def test_a_renamed_row_too():
    p = moved("CI/CD", rename={"CI/CD": "CI/CD Pipelines"})
    keep_main(p, M, ["Jenkins"])
    assert labels(p.skills_main)[-1] == "CI/CD Pipelines"


def test_your_own_second_table_stays_where_it_is():
    p = plan(M)
    keep_main(p, M, ["PostgreSQL", "Argo CD", "Azure Monitor"])
    assert p == plan(M)
    p = moved("Observability")
    keep_main(p, M, [])
    assert p == moved("Observability")


def test_also_worked_with_keeps_a_row():
    p = plan(M, skills_main=[r for r in MAIN if r[0] != "Observability"],
             skills_also=[r for r in MAIN if r[0] == "Observability"])
    keep_main(p, M, ["Prometheus"])
    assert labels(p.skills_also) == ["Observability"]
