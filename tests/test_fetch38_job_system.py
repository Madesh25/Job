"""FETCH-38 (28 Dec): /jd reads one job of a job system through the bot's own reader. The
Workable pages of MORO and Qualco hold no text without a browser and name "Workable" as the
company. Answers in the shape of the real ones, with made-up text."""

import json

import pytest
from test_jd_company_link import ABOUT, desk_with, waiting_row

from jobengine import http
from jobengine.screen import add_link, jd_link, job_system
from jobengine.screen.models import JobRow

TEXT = f"<p>{ABOUT * 8}</p>"
MORO = "https://apply.workable.com/morotechnologycorp/j/6CC448EDF4/"
APP = '<html><head><title>Workable</title></head><body><div id="app"></div></body></html>'


def workable(name="MORO TECHNOLOGY CORPORATION"):
    def job(code, title, city="Wrocław", country="Poland"):
        return {"shortcode": code, "title": title, "city": city, "country": country,
                "url": f"https://apply.workable.com/j/{code}", "description": TEXT}

    return {"name": name, "jobs": [job("28CB2F418D", "Senior Cloud Engineer"),
                                   job("6CC448EDF4", "Cloud Engineer"),
                                   job("AAAAAAAAAA", "Cloud Engineer", "Athens", "Greece")]}


def desk(pages, api, company="MORO Technology Corporation", role="Cloud Engineer",
         city="Wrocław", country="Poland"):
    d = desk_with(pages)
    waiting_row(d).update({"Company": company, "Role": role, "City": city, "Country": country})
    d.asked = []

    def get(url, params):
        d.asked.append(url)
        answer = api.pop(0) if isinstance(api, list) else api
        if isinstance(answer, Exception):
            raise answer
        return answer

    d.get_api = get
    return d


# ------------------------------------------------------------- part A: the job by its id


def test_the_moro_link_is_filled_without_a_paste():
    d = desk({MORO: APP}, workable())
    rows = len(d.repo.rows)
    replies = d.jd(MORO)
    assert replies[0].text.startswith("Read MORO TECHNOLOGY CORPORATION, Cloud Engineer (Wrocław")
    row = waiting_row(d)
    assert row["URL"] == MORO and row["Screen verdict"] != "Unscreened"  # the link you sent
    assert "Kubernetes and Terraform" in " ".join(row["body"]) and len(d.repo.rows) == rows


def test_the_senior_job_is_never_taken_for_the_other_one():
    """The link is the Senior job's; the waiting job has the plain title."""
    link = MORO.replace("6CC448EDF4", "28CB2F418D")
    d = desk({link: APP}, workable())
    [reply] = d.jd(link)
    assert "Senior Cloud Engineer" in reply.text and "body" not in waiting_row(d)


def test_a_job_that_is_not_in_the_list_asks_for_the_text():
    link = MORO.replace("6CC448EDF4", "0000000000")
    d = desk({link: APP}, workable())
    [reply] = d.jd(link)
    assert reply.text.startswith(jd_link.UNREADABLE) and "body" not in waiting_row(d)


def test_the_company_is_the_account_when_the_system_gives_no_name():
    d = desk({MORO: APP}, workable(name=""))
    replies = d.jd(MORO)  # "Morotechnologycorp": the address names MORO, same title and city
    assert "for the job MORO Technology Corporation" in replies[0].text


@pytest.mark.parametrize("first, tries, filled", [
    (http.HttpError("no answer"), 2, True), (http.HttpError("HTTP 503", 503), 2, True),
    ({"name": "MORO", "jobs": []}, 2, True),
    (http.HttpError("HTTP 403", 403), 1, False), (http.HttpError("HTTP 429", 429), 1, False)])
def test_one_more_try_but_never_after_a_refusal(first, tries, filled):
    d = desk({MORO: APP}, [first, workable()])
    d.jd(MORO)
    assert len(d.asked) == tries
    assert ("body" in waiting_row(d)) is filled


def test_a_page_that_refuses_is_not_read_through_its_api():
    d = desk({}, workable())  # the page itself does not open

    def refuse(url):
        raise http.HttpError("HTTP 403", 403)

    d.get_slow_page = refuse
    [reply] = d.jd(MORO)
    assert "Could not open the job page" in reply.text and d.asked == []


UUID = "0f6d1b2c-1111-4222-8333-444455556666"
OTHER = "9f6d1b2c-1111-4222-8333-444455556666"
FEED = """<rss xmlns:tt="https://teamtailor.com/locations"><channel>{}</channel></rss>"""
ITEM = ("<item><title>{}</title><link>https://acme.teamtailor.com/jobs/{}-x</link><guid>{}</guid>"
        "<description><![CDATA[" + TEXT + "]]></description><tt:locations><tt:location><tt:city>"
        "Warsaw</tt:city><tt:country>Poland</tt:country></tt:location></tt:locations></item>")
PERSONIO = ("<workzag-jobs>{}</workzag-jobs>",
            "<position><id>{}</id><office>Warsaw</office><name>{}</name><jobDescriptions>"
            "<jobDescription><name>Tasks</name><value><![CDATA[" + TEXT + "]]></value>"
            "</jobDescription></jobDescriptions></position>")
SYSTEMS = {
    "lever": (f"https://jobs.lever.co/acme/{UUID}", [
        {"id": i, "text": t, "categories": {"location": "Warsaw, Poland"},
         "descriptionPlain": ABOUT * 8,
         "hostedUrl": f"https://jobs.lever.co/acme/{i}"}
        for i, t in ((OTHER, "Cloud Engineer"), (UUID, "DevOps Engineer"))]),
    "ashby": (f"https://jobs.ashbyhq.com/acme/{UUID}", {"jobs": [
        {"id": i, "title": t, "location": "Warsaw, Poland", "descriptionHtml": TEXT,
         "jobUrl": f"https://jobs.ashbyhq.com/acme/{i}"}
        for i, t in ((OTHER, "Cloud Engineer"), (UUID, "DevOps Engineer"))]}),
    "recruitee": ("https://acme.recruitee.com/o/devops-engineer-2", {"offers": [
        {"id": n, "title": t, "careers_url": f"https://acme.recruitee.com/o/{slug}",
         "status": "published", "city": "Warsaw", "country": "Poland", "company_name": "Acme",
         "description": TEXT}
        for n, t, slug in ((1, "Cloud Engineer", "devops-engineer"),
                           (2, "DevOps Engineer", "devops-engineer-2"))]}),
    "traffit": ("https://acme.traffit.com/public/an/abc123?source=x", [
        {"url": f"https://acme.traffit.com/public/an/{h}", "id": h, "advert": {
            "name": t, "locations": [{"iso": "pl", "locality": "Warsaw"}],
            "values": [{"field_id": "d", "value": TEXT}]}}
        for h, t in (("def456", "Cloud Engineer"), ("abc123", "DevOps Engineer"))]),
    "smartrecruiters": ("https://jobs.smartrecruiters.com/Acme/744000012345678-devops-engineer", {
        "id": "744000012345678", "name": "DevOps Engineer", "company": {"name": "Acme"},
        "location": {"city": "Warsaw", "country": "pl"},
        "jobAd": {"sections": {"jobDescription": {"title": "Job", "text": TEXT}}}}),
    "teamtailor": ("https://acme.teamtailor.com/jobs/8697908-devops-engineer", FEED.format(
        ITEM.format("Cloud Engineer", 111, "a") + ITEM.format("DevOps Engineer", 8697908, "b"))),
    "personio": ("https://acme.jobs.personio.de/job/4567", PERSONIO[0].format(
        PERSONIO[1].format(123, "Cloud Engineer") + PERSONIO[1].format(4567, "DevOps Engineer"))),
    "oracle": ("https://acme.fa.em2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/77",
               json.dumps({"items": [{"Title": "DevOps Engineer", "ExternalDescriptionStr": TEXT,
                                      "PrimaryLocation": "Warsaw, Poland"}]})),
}


def read(link, answer, page=APP, final=None):
    text = answer if isinstance(answer, str) else ""
    readers = job_system.Readers(lambda url, params: answer, lambda url: (url, text),
                                 lambda url: (url, text))
    final = final or link
    return job_system.read(link, final, page, add_link.read_page(final, page), readers)


@pytest.mark.parametrize("system", SYSTEMS)
def test_every_system_gives_the_job_of_the_link(system):
    link, answer = SYSTEMS[system]
    job = read(link, answer)
    assert job.title == "DevOps Engineer" and "Kubernetes and Terraform" in job.description
    assert job.location.startswith("Warsaw")
    if system != "oracle":  # its address is a number: the company stays what the page says
        assert job.company == "Acme"


def test_the_employer_on_the_page_and_other_links_stay():
    link, answer = SYSTEMS["lever"]
    page = APP.replace("<head>", '<head><meta property="og:site_name" content="Acme Cloud">')
    assert read(link, answer, page).company == "Acme Cloud"
    for other in ("https://jobs.lever.co/acme", "https://acme.example/jobs/8697908-x"):
        before = add_link.read_page(other, APP)
        assert read(other, answer) == before  # no id, or no job system: the page's values


# ------------------------------------------------- part B: same title and city, another name

CAPGEMINI = "https://careers.capgemini.example/job/Utrecht-DevOps-Engineer/99/"


def capgemini(title="DevOps Engineer", city="Utrecht"):
    return (f'<title>{title}</title><meta property="og:site_name" content="Capgemini"><h1>{title}'
            f"</h1><main><p>Based in {city}, Netherlands.</p><p>{ABOUT * 8}</p></main>")


def sogeti(pages):
    return desk(pages, {}, "Sogeti", "DevOps Engineer", "Utrecht", "Netherlands")


def test_the_waiting_sogeti_job_is_offered_and_never_filled_by_itself():
    d = sogeti({CAPGEMINI: capgemini()})
    [reply] = d.jd(CAPGEMINI)
    assert reply.buttons == [("Sogeti: DevOps Engineer (Utrecht, Netherlands)", "jl:li-no-jd"),
                             ("New job", "jl:new")]
    assert "another company name" in reply.text and "body" not in waiting_row(d)
    replies = d.tap("jl:li-no-jd")
    assert "for the job Sogeti, DevOps Engineer" in replies[0].text
    assert waiting_row(d)["URL"] == CAPGEMINI


@pytest.mark.parametrize("page", [capgemini("Senior DevOps Engineer"), capgemini(city="Rotterdam"),
                                  capgemini().replace("Based in Utrecht, Netherlands.", "")])
def test_another_title_city_or_no_city_is_not_offered(page):
    [reply] = sogeti({CAPGEMINI: page}).jd(CAPGEMINI)
    assert reply.buttons == [("New job", "jl:new")]


def test_at_most_four_are_offered():
    job = add_link.PageJob(CAPGEMINI, "DevOps Engineer", "Capgemini")
    rows = [JobRow(str(n), f"C{n}", "DevOps Engineer", "Netherlands", "Utrecht") for n in range(9)]
    assert len(jd_link.same_job_elsewhere(job, "Utrecht", rows)) == jd_link.MAX_PICKS
