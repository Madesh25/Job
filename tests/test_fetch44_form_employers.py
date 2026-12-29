"""FETCH-44 (29 Dec): the companies behind job board copies are looked for on the form systems the
autopilot can fill. Made-up companies."""

from datetime import timedelta
from types import SimpleNamespace

from test_discover import SEEN, TODAY, job
from test_telegram_bot import Clock, settings

from jobengine.bot_state import FakeBotState
from jobengine.config_store import ConfigStore
from jobengine.screen.desk import fake_desk
from jobengine.sweep import discover, form_employers, job_links
from jobengine.sweep.dedupe import link_rank
from jobengine.sweep.fakes import FAKE_TODAY
from jobengine.sweep.models import SweepSummary
from jobengine.sweep.sources import ats
from jobengine.track import audit

CONFIG = ConfigStore.from_values({})


def posting(title, place="Kraków, Poland"):
    return SimpleNamespace(url="https://jobs.lever.co/dune/1", title=title, location_text=place,
                           description="", description_is_snippet=False)


def world(monkeypatch, jobs, boards, unsure=()):
    """`boards`: company name -> (board, postings)."""
    state, asked = FakeBotState(), []
    discover.record(state, discover.find(jobs, [], [], CONFIG, (), TODAY), TODAY)

    class Detector:
        def __init__(self, *a):
            self.unsure = False

        def guess(self, company):
            asked.append(company.name)
            self.unsure = company.name in unsure
            return boards.get(company.name, (None, []))[0]

    monkeypatch.setattr(ats, "Detector", Detector)
    monkeypatch.setattr(job_links, "board_postings",
                        lambda deps, name, board, role, cache: boards[name][1])
    deps = SimpleNamespace(s=settings(), state=state, get=lambda *a: None, today=TODAY)

    def look(day=TODAY):
        deps.today = day
        return form_employers.look(deps, lambda title, place: "DevOps" in title)

    return state, look, asked


DUNE = [job("Dune Works", "DevOps Engineer")]
LEVER = ats.Board("lever", "duneworks")


def test_a_company_is_found_by_one_of_its_own_jobs(monkeypatch):
    state, look, _ = world(monkeypatch, DUNE, {"Dune Works": (LEVER, [
        posting("DevOps Engineer"), posting("Senior DevOps Engineer"), posting("Cook")])})
    assert look() == ["Dune Works (Lever, 2 jobs)"]
    [(_key, item)] = discover.suggestions(state, [])
    assert (item["form"], item["form_url"], item["fits"]) == (
        "Lever", "https://jobs.lever.co/duneworks", 2)


def test_a_list_of_another_company_with_the_same_name_is_left_out(monkeypatch):
    for others in ([posting("Cook")], [posting("DevOps Engineer", "Berlin, Germany")], []):
        state, look, _ = world(monkeypatch, DUNE, {"Dune Works": (LEVER, others)})
        assert look() == [] and "form" not in discover.suggestions(state, [])[0][1]


def test_only_systems_the_bot_can_fill(monkeypatch):
    board = ats.Board("smartrecruiters", "DuneWorks")
    _state, look, _ = world(monkeypatch, DUNE, {"Dune Works": (board, [
        posting("DevOps Engineer")])})
    assert look() == []


def test_a_company_without_a_list_is_asked_again_after_two_weeks(monkeypatch):
    _state, look, asked = world(monkeypatch, DUNE, {})
    look()
    look(TODAY + timedelta(days=3))
    assert asked == ["Dune Works"]
    look(TODAY + timedelta(days=14))
    assert len(asked) == 2


def test_a_system_that_did_not_answer_is_asked_the_next_time(monkeypatch):
    _state, look, asked = world(monkeypatch, DUNE, {}, unsure=("Dune Works",))
    look()
    look()
    assert len(asked) == 2


def test_a_company_whose_link_shows_its_board_is_not_searched(monkeypatch):
    _state, look, asked = world(monkeypatch, SEEN, {})
    look()
    assert "Nova Systems" not in asked  # its job link is on Greenhouse already


def test_newcompanies_names_the_form_first_and_adds_its_own_list(monkeypatch):
    jobs = [*DUNE, *(job("Many Jobs", f"DevOps Engineer {n}") for n in range(5))]
    state, look, _ = world(monkeypatch, jobs, {"Dune Works": (LEVER, [
        posting("DevOps Engineer")])})
    look()
    d = fake_desk(settings(), FAKE_TODAY, now=Clock())
    d.state.set(discover.KEY, state.get(discover.KEY))
    [card] = d.newcompanies_command()
    assert "New company 1 of 2: Dune Works" in card.text
    assert "Form: Lever, the autopilot can fill it" in card.text
    assert "Open jobs there that fit: 1" in card.text
    added = []
    d._add_company = lambda name, url, country, note: added.append((name, url)) or []
    d.tap(card.buttons[0][1])
    assert added == [("Dune Works", "https://jobs.lever.co/duneworks")]


def test_the_fetch_report_names_them():
    summary = SweepSummary(form_employers=["Dune Works (Lever, 2 jobs)"])
    assert "Companies whose form the autopilot can fill: Dune Works (Lever, 2 jobs)" in \
        summary.friendly_text()


def test_the_companys_own_link_beats_a_job_board_copy():
    own = link_rank("https://jobs.lever.co/dune/1")
    assert own > link_rank("https://nofluffjobs.com/job/x") > link_rank(None)
    assert own > link_rank("https://www.adzuna.pl/details/1")


def test_pending_shows_autopilot_jobs_first_inside_a_verdict():
    d = fake_desk(settings(), FAKE_TODAY, now=Clock())
    d.repo.rows.clear()
    links = {"hard": "https://careers.ey.com/ey/job/1/", "easy": "https://jobs.lever.co/dune/1",
             "best": "https://careers.ey.com/ey/job/2/"}
    for pid, verdict in (("hard", "Apply normal"), ("easy", "Apply normal"),
                         ("best", "Apply high")):
        d.repo.rows[pid] = {
            "Company": pid, "Role": "SRE", "Country": "Poland", "Status": "Screened",
            "Screen verdict": verdict, "First seen": FAKE_TODAY, "Posted date": FAKE_TODAY,
            "URL": links[pid], "Sponsorship": "Stated yes" if pid == "hard" else None}
    assert [r.page_id for r in d.all_ranked()] == ["best", "easy", "hard"]


def test_the_weekly_report_shows_the_share_before_and_after():
    [line] = audit.way_lines({"Autopilot": 3, "By hand": 1}, {}, {"Autopilot": 1, "By hand": 3})
    assert "the autopilot share is 75% (the week before: 25%)" in line
