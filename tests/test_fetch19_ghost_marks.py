"""FETCH-19 part B (23 Dec, DEV): Picnic's AI Platform Engineer got "not on its own job list
(likely a ghost job)": the walk went from picnic.app to Dutch pages of delivery and
warehouse jobs, which counted as its job list, and one of them was saved as the careers
page. From jobs.picnic.app/en/vacancies the same code finds the job at once."""

from test_job_links import BOARDS, deps, job_page, row

from jobengine.bot_state import FakeBotState
from jobengine.screen.autopilot import ghost_note
from jobengine.settings import load_settings
from jobengine.sweep import job_links, normalize

HOME = "https://picnic.app/"
JOBS = "https://jobs.picnic.app"
NL = f"{JOBS}/nl/vacatures-maintenance-technician"
EN = f"{JOBS}/en/vacancies"
ROLE = "AI Platform Engineer"
RULES = normalize.Rules.from_config(load_settings("local", {}).sweep)
DUTCH = ["Maintenance Technician", "Magazijn Medewerker", "Shopper Medewerker",
         "Elektrisch Technician"]


def job_list(titles):
    links = "".join(f'<li><a href="{JOBS}/jobs/{t.lower().replace(" ", "-")}">{t}</a></li>'
                    for t in titles)
    return f"<html><body><h1>Vacancies</h1><ul>{links}</ul></body></html>"


def picnic(home_links, nl_more=""):
    links = "".join(f'<a href="{u}">{t}</a>' for u, t in home_links)
    return {HOME: f"<html><body><h1>Picnic</h1>{links}</body></html>",
            NL: job_list(DUTCH).replace("</body>", f"{nl_more}</body>"),
            EN: job_list(["Data Engineer", ROLE, "Backend Developer"]),
            f"{JOBS}/jobs/ai-platform-engineer": job_page(ROLE, "Picnic")}


def picnic_row():
    return row(company="Picnic", role=ROLE, city="Amsterdam", country="Netherlands")


def test_a_list_counts_only_with_a_job_of_your_kind_on_it():
    assert job_links.job_list_page(job_list(DUTCH))
    assert not job_links.our_list(job_list(DUTCH), RULES)
    assert job_links.our_list(job_list(DUTCH + ["Platform Engineer"]), RULES)
    assert not job_links.our_list(job_list(["Senior Java Developer"] * 3), RULES)


def test_an_english_job_list_is_tried_first():
    html = (f'<a href="{JOBS}/nl/vacatures">Vacatures</a><a href="{JOBS}/careers">Careers</a>'
            f'<a href="{EN}">Vacancies</a>')
    assert job_links.careers_links(HOME, html) == [EN, f"{JOBS}/careers", f"{JOBS}/nl/vacatures"]


def test_picnic_the_dutch_list_is_no_check_and_the_english_one_finds_the_job():
    pages = picnic([(NL, "Werken bij Picnic"), (EN, "Vacancies")])
    d = deps([picnic_row()], pages=pages, careers={"picnic": HOME})
    result = job_links.run(d, BOARDS)
    assert d.repo.rows["p0"]["URL"] == f"{JOBS}/jobs/ai-platform-engineer"
    assert result.not_yet == 0


def test_only_a_list_of_other_jobs_is_could_not_be_checked_not_a_ghost_job():
    pages = picnic([(NL, "Werken bij Picnic")])
    state = FakeBotState()
    d = deps([picnic_row()], pages=pages, state=state)
    d.careers = {}
    key = job_links.company_key("Picnic")
    state.set(job_links.KEY, {"sites": {key: {"url": HOME, "date": "2026-12-20"}},
                              "version": job_links.LOOKUP_VERSION})
    result = job_links.run(d, BOARDS)
    assert (result.not_yet, result.unchecked) == (0, 1)
    assert not ghost_note(d.repo.read_body("p0"))
    assert state.get(job_links.KEY)["sites"][key]["url"] == HOME  # the Dutch page not saved


def test_a_wrong_saved_page_is_replaced_by_the_list_of_your_kind_it_links_to():
    pages = picnic([], nl_more=f'<a href="{EN}">English vacancies</a>')
    state = FakeBotState()
    d = deps([picnic_row()], pages=pages, state=state)
    d.careers = {}
    key = job_links.company_key("Picnic")
    state.set(job_links.KEY, {"sites": {key: {"url": NL, "date": "2026-12-20"}},
                              "version": job_links.LOOKUP_VERSION})
    job_links.run(d, BOARDS)
    assert d.repo.rows["p0"]["URL"] == f"{JOBS}/jobs/ai-platform-engineer"
    assert state.get(job_links.KEY)["sites"][key]["url"] == EN


def test_the_old_ghost_notes_are_taken_back_and_looked_up_once_more():
    ghost = ("Company site check (2026-12-23): not on Picnic's own job list (likely a ghost "
             "job, or not there yet). It is not looked up again: it waits for /jd (paste it "
             "or send its saved page), or skip it.")
    state = FakeBotState()
    state.set(job_links.KEY, {"tried": {"p0": "2026-12-23"}, job_links.MISSES: {
        "p0": ["2026-12-23"], "gone": ["2026-12-22"]}, "version": 10})
    pages = picnic([(EN, "Vacancies")])
    d = deps([picnic_row()], pages=pages, state=state, careers={"picnic": HOME})
    d.repo.append_body("p0", [ghost])
    assert ghost_note(d.repo.read_body("p0"))
    result = job_links.run(d, BOARDS)
    body = d.repo.read_body("p0")
    assert any(job_links.TAKEN_BACK in b for b in body)
    assert not ghost_note(body)
    assert result.tried == 1 and d.repo.rows["p0"]["URL"] == f"{JOBS}/jobs/ai-platform-engineer"
    assert state.get(job_links.KEY)["version"] == job_links.LOOKUP_VERSION


def test_the_autopilot_reads_only_the_latest_site_check():
    ghost = "Company site check (2026-12-20): not on Acme's own job list (likely a ghost job)."
    later = "Company site check (2026-12-23): Acme's own site could not be checked (x)."
    assert ghost_note(["Description source: x", ghost]) == ghost
    assert ghost_note([ghost, later]) == ""
    assert ghost_note([later, ghost]) == ghost
