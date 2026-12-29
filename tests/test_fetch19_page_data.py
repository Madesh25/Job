"""FETCH-19 part C (23 Dec, DEV): Ubique Systems' /careers shows only 10 jobs as links; all
its jobs, with their descriptions, are in the page's own data (Next.js). 'AWS DevOps
Engineer', TRCI-26-07973, Poland, is there, but the row got a ghost mark."""

import json

from test_job_links import BOARDS, TEXT, deps, row

from jobengine.sweep import job_links

CAREERS = "https://www.ubique-systems.com/careers"
SLUG = "aws-devops-engineer-trci-26-07973"
JOBS = [{"slug": SLUG, "title": "AWS DevOps Engineer", "location": "Warsaw, Poland",
         "description": f"<p>{TEXT}</p>"},
        {"slug": "aws-devops-engineer-pune", "title": "AWS DevOps Engineer",
         "location": {"city": "Pune", "country": "India"}, "description": f"<p>{TEXT}</p>"},
        {"slug": "java-developer", "title": "Java Developer", "location": "Krakow, Poland",
         "description": "<p>Java</p>"}]
LINKS = "".join(f'<a href="/careers/x{i}">Java Developer {i}</a>' for i in range(10))


def next_data_page():
    data = json.dumps({"props": {"pageProps": {"jobs": JOBS, "menu": [
        {"title": "About", "url": "/about"}]}}})
    return (f"<html><body><h1>Careers</h1>{LINKS}<script id=\"__NEXT_DATA__\" "
            f"type=\"application/json\">{data}</script></body></html>")


def next_f_page():
    payload = "1:I[\"chunk\"]\n5:" + json.dumps({"jobs": JOBS}) + "\n"
    half = len(payload) // 2
    pushes = "".join(f"<script>self.__next_f.push([1,{json.dumps(part)}])</script>"
                     for part in (payload[:half], payload[half:]))
    return f"<html><body><h1>Careers</h1>{LINKS}{pushes}</body></html>"


def ubique_row():
    return row(company="Ubique Systems", role="AWS DevOps Engineer", city="Warszawa",
               country="Poland")


def test_the_jobs_in_the_page_data_are_read():
    for html in (next_data_page(), next_f_page()):
        jobs = job_links.page_data_postings(CAREERS, html)
        assert {(j.title, j.url) for j in jobs} == {
            ("AWS DevOps Engineer", f"{CAREERS}/{SLUG}"),
            ("AWS DevOps Engineer", f"{CAREERS}/aws-devops-engineer-pune"),
            ("Java Developer", f"{CAREERS}/java-developer")}
        polish = next(j for j in jobs if j.url.endswith(SLUG))
        assert polish.location_text == "Warsaw, Poland" and "Terraform" in polish.description
    assert job_links.page_data_postings(CAREERS, "<html><a href='/a'>A</a></html>") == []


def test_ubique_the_polish_job_is_found_with_its_description():
    for html in (next_data_page(), next_f_page()):
        d = deps([ubique_row()], pages={CAREERS: html}, careers={"ubique systems": CAREERS})
        result = job_links.run(d, BOARDS)
        assert d.repo.rows["p0"]["URL"] == f"{CAREERS}/{SLUG}"
        assert any("Terraform" in b for b in d.repo.read_body("p0"))
        assert result.not_yet == 0


def test_a_job_only_in_another_country_is_not_taken():
    jobs = [j for j in JOBS if j["slug"] != SLUG]
    data = json.dumps({"props": {"pageProps": {"jobs": jobs}}})
    html = (f"<html><body>{LINKS}<script id='__NEXT_DATA__' type='application/json'>{data}"
            "</script></body></html>")
    d = deps([ubique_row()], pages={CAREERS: html}, careers={"ubique systems": CAREERS})
    job_links.run(d, BOARDS)
    assert d.repo.rows["p0"]["URL"] != f"{CAREERS}/aws-devops-engineer-pune"
