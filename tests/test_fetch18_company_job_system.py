"""FETCH-18 step 1.3 (23 Dec, DEV): Netflix runs its job system (Eightfold) on its own domain,
explore.jobs.netflix.net, and the bot stopped at jobs.netflix.com. An Eightfold site found on
the way is read through its public search and job calls."""

import json

from test_job_links import BOARDS, TEXT, deps, row

from jobengine.sweep import job_links

CAREERS = "https://jobs.dunedata.com/"
SYSTEM = "https://explore.jobs.dunedata.net/careers"
HOST, DOMAIN = "explore.jobs.dunedata.net", "dunedata.com"
SPA = ('<html><head><script src="https://static.vscdn.net/images/careers/app.js"></script>'
       '<script>window.CONFIG = {"domain": "dunedata.com", "branding": {}};</script></head>'
       '<body><div id="root"></div></body></html>')
POSITIONS = {"positions": [
    {"id": 78, "name": "Data Engineer", "locations": ["Amsterdam, Netherlands"]},
    {"id": 77, "name": "DevOps Engineer", "locations": ["Amsterdam, Netherlands"]}]}


def pages():
    return {
        CAREERS: (f'<html><body><h1>Dune Data jobs</h1><a href="{SYSTEM}">Search all jobs'
                  '</a></body></html>'),
        SYSTEM: SPA,
        job_links.eightfold_search_url(HOST, DOMAIN, "DevOps Engineer", "Netherlands"):
            json.dumps(POSITIONS),
        job_links.eightfold_job_url(HOST, DOMAIN, "77"):
            json.dumps({"job_description": f"<p>{TEXT}</p>"}),
    }


def test_an_eightfold_site_is_found_by_its_page():
    assert job_links.eightfold_site(SYSTEM, SPA, CAREERS) == (HOST, DOMAIN)
    assert job_links.eightfold_site(CAREERS, "<html>jobs</html>", CAREERS) is None
    plain = job_links.eightfold_site(SYSTEM, SPA.replace('"domain": "dunedata.com", ', ""),
                                     CAREERS)
    assert plain == (HOST, DOMAIN)  # the careers page's own domain


def test_the_job_is_read_from_the_company_job_system():
    d = deps([row()], pages=pages(), careers={job_links.company_key("Dune Data"): CAREERS})
    result = job_links.run(d, BOARDS)
    page = d.repo.rows["p0"]
    assert page["URL"] == f"https://{HOST}/careers/job/77?domain={DOMAIN}"
    assert any("Terraform, Kubernetes" in b for b in page["body"])
    assert result.labels and "company job system" in result.labels[0]
