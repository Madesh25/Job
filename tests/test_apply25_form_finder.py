"""APPLY-25 (29 Dec, your decision): the real form is found before Approve, and each job says who
fills it. Made-up companies in the form of BearingPoint (LinkedIn link, form on Greenhouse)."""

from dataclasses import replace
from datetime import date
from types import SimpleNamespace

import pytest
from test_telegram_bot import Clock, settings

from jobengine import http
from jobengine.apply import form_finder as ff
from jobengine.apply import form_review
from jobengine.bot_state import FakeBotState
from jobengine.notion_repo import NEW_JOB_COLUMNS, FakeJobsRepo
from jobengine.screen.desk import fake_desk
from jobengine.screen.runner import job_row
from jobengine.sweep import freehire, job_links
from jobengine.sweep.fakes import FAKE_TODAY
from jobengine.track import audit

DAY = date(2026, 12, 29)
LINKEDIN = "https://www.linkedin.com/jobs/view/4000000001/"
FORM = "https://job-boards.eu.greenhouse.io/arrakisconsulting/jobs/{}"


def posting(n, title="Cloud Engineer", place="Amsterdam, Netherlands", url=None):
    return SimpleNamespace(url=url or FORM.format(n), title=title, location_text=place,
                           description="", description_is_snippet=False)


# ------------------------------------------------------------------------- who fills it

@pytest.mark.parametrize("url, platform, way", [
    ("https://boards.greenhouse.io/dune/jobs/1", "", ff.AUTOPILOT),
    ("https://apply.workable.com/dune/j/ABC/", "", ff.AUTOPILOT),
    ("https://dune.recruitee.com/o/sre", "", ff.AUTOPILOT),
    ("https://justjoin.it/job-offer/dune-sre", "", ff.AUTOPILOT),
    ("https://dune.example/careers?gh_jid=123", "", ff.AUTOPILOT),
    ("https://careers.ey.com/ey/job/Dublin/1/", "", ff.ASSISTED),
    ("https://dune.wd3.myworkdayjobs.com/en-US/x/job/1", "", ff.ASSISTED),
    (LINKEDIN, "SuccessFactors", ff.ASSISTED), (LINKEDIN, "", ff.BY_HAND),
    ("https://freehire.me/jobs/x", "", ff.BY_HAND), ("https://dune.example/jobs/1", "",
                                                     ff.BY_HAND), (None, "", ff.BY_HAND)])
def test_the_mark_comes_from_the_link_and_the_form_system(url, platform, way):
    assert ff.classify(url, platform=platform).way == way


def test_a_company_form_that_was_filled_completely_is_autopilot():
    state, url = FakeBotState(), "https://jobs.dune.example/apply/7"
    assert ff.classify(url, state=state).way == ff.BY_HAND
    form_review.tally(state, url, "", [])
    assert ff.classify(url, state=state).way == ff.AUTOPILOT
    other = "https://caladan.example/apply"
    form_review.tally(state, other, "the page asks for a login", [])
    assert ff.classify(other, state=state).way == ff.ASSISTED


# ------------------------------------------------------------------------ the one posting

def test_two_cities_with_the_same_title_are_not_mixed_up():
    jobs = [posting(1), posting(2, place="Utrecht, Netherlands")]
    assert ff.pick(jobs, "Cloud Engineer", "Utrecht", "Netherlands") == FORM.format(2)
    assert ff.pick(jobs, "Cloud Engineer", "Rotterdam", "Netherlands") == ""
    assert ff.pick(jobs, "Cloud Engineer", None, "Netherlands") == ""
    twice = [posting(1), posting(3)]
    assert ff.pick(twice, "Cloud Engineer", "Amsterdam", "Netherlands") == ""


def test_a_posting_without_a_city_only_when_it_is_the_only_one():
    lone = [posting(1, place="Netherlands"), posting(2, "Data Engineer")]
    assert ff.pick(lone, "Cloud Engineer", "Amsterdam", "Netherlands") == FORM.format(1)
    assert ff.pick([posting(1, place="Berlin, Germany")], "Cloud Engineer", "Amsterdam",
                   "Netherlands") == ""


# ------------------------------------------------------------------------- the whole run

def world(monkeypatch, *rows, postings=(), source="greenhouse", careers=None, title=None):
    repo = FakeJobsRepo([{"page_id": f"p{n}", "Company": "Arrakis Consulting",
                          "Role": "Cloud Engineer", "City": "Amsterdam",
                          "Country": "Netherlands", "Board": "LinkedIn", "URL": LINKEDIN,
                          "Status": "Screened", "Screen verdict": "Apply high", "body": [], **r}
                         for n, r in enumerate(rows or ({},))])
    asked = []

    def search(s, q, country, limit=20, extra=None):
        asked.append(q)
        return [freehire.Hit(
            slug="x", title=title or "Cloud Engineer", company="Arrakis Consulting",
            location="Amsterdam", countries=("nl",), cities=("Amsterdam",), source=source,
            source_type="ats", posted=DAY, closed=False, text="t",
            links=("https://freehire.me/go/1",), last_seen=DAY)] if source else []

    monkeypatch.setattr(freehire.CLIENT, "search", search)
    read = []

    def board_postings(deps, name, board, role, cache):
        read.append((board.ats, board.token))
        return list(postings) if board.token == "arrakisconsulting" else []

    monkeypatch.setattr(job_links, "board_postings", board_postings)
    deps = job_links.Deps(
        s=settings("prod"), repo=repo, page=lambda url: pytest.fail(f"opened {url}"),
        get=lambda url, params: (_ for _ in ()).throw(http.HttpError("HTTP 404", 404)),
        state=FakeBotState(), today=DAY, careers=careers or {})
    jobs = [job_row(pid, v) for pid, v in repo.query_rows()]
    return SimpleNamespace(repo=repo, deps=deps, jobs=jobs, asked=asked, read=read)


def run(w, platform=""):
    return ff.run(w.deps, w.jobs, ("linkedin.com",), lambda company: platform)


def test_a_linkedin_row_gets_its_greenhouse_form_and_keeps_the_old_link(monkeypatch):
    w = world(monkeypatch, postings=[posting(5), posting(6, place="Utrecht")])
    out = run(w)
    row = w.repo.rows["p0"]
    assert row["URL"] == FORM.format(5) and row["Apply by"] == "Autopilot"
    assert row["body"] == [f"Earlier link (LinkedIn): {LINKEDIN}"]
    assert w.read[0] == ("greenhouse", "arrakisconsulting")  # the system freehire.me named
    assert "Own form link found: Arrakis Consulting, Cloud Engineer (Greenhouse)" in out.line()


def test_no_clear_match_changes_nothing(monkeypatch):
    w = world(monkeypatch, postings=[posting(5), posting(7)])
    run(w)
    row = w.repo.rows["p0"]
    assert (row["URL"], row["body"], row["Apply by"]) == (LINKEDIN, [], "By hand")


@pytest.mark.parametrize("source, platform", [("successfactors", ""), ("", "Workday")])
def test_a_system_that_needs_your_account_is_assisted(monkeypatch, source, platform):
    w = world(monkeypatch, source=source)
    run(w, platform)
    assert w.repo.rows["p0"]["Apply by"] == "Assisted" and w.read == []
    # the mark stays when the link says nothing about it
    assert ff.way_of("p0", LINKEDIN, w.deps.state).way == ff.ASSISTED


def test_another_job_of_the_company_on_freehire_says_nothing(monkeypatch):
    w = world(monkeypatch, title="Tax Advisor")
    run(w)
    assert w.repo.rows["p0"]["Apply by"] == "By hand"


def test_a_job_is_looked_at_once_and_a_form_link_is_not_searched(monkeypatch):
    w = world(monkeypatch, {"URL": FORM.format(9)}, {}, postings=[posting(5)])
    assert run(w).looked == 2 and len(w.asked) == 1
    assert run(w).looked == 0 and len(w.asked) == 1


def test_one_job_that_fails_does_not_stop_the_others(monkeypatch):
    w = world(monkeypatch, {"Company": "Broken"}, {}, postings=[posting(5)])
    real = ff.find
    monkeypatch.setattr(ff, "find", lambda deps, company, *a: 1 / 0 if company == "Broken"
                        else real(deps, company, *a))
    out = run(w)
    assert out.looked == 2 and w.repo.rows["p1"]["URL"] == FORM.format(5)


# --------------------------------------------------------------------------- in the bot

def desk(rows):
    d = fake_desk(settings(), FAKE_TODAY, now=Clock())
    d.deps.repo.rows.clear()
    for n, r in enumerate(rows):
        d.repo.rows[f"p{n}"] = {
            "Company": f"Firm {n}", "Role": "SRE", "Country": "Poland", "City": "Warsaw",
            "Status": "Screened", "Screen verdict": "Apply high", "First seen": FAKE_TODAY,
            "body": [], **r}
    return d


ROWS = [{"URL": "https://jobs.lever.co/dune/1"}, {"URL": "https://careers.ey.com/ey/job/1/"},
        {"URL": LINKEDIN}]


def test_both_cards_say_who_fills_the_form():
    d = desk(ROWS)
    for pid, words in (("p0", "🤖 Autopilot: Lever form"), ("p1", "🔑 Assisted: EY"),
                       ("p2", "✋ By hand: no company form found")):
        row = job_row(pid, d.repo.get_values(pid))
        for full in (True, False):
            assert words in d.card(row, 0, 1, full=full).text


@pytest.mark.parametrize("word, company", [("autopilot", "Firm 0"), ("assisted", "Firm 1"),
                                           ("byhand", "Firm 2"), ("by hand", "Firm 2")])
def test_pending_shows_one_group(word, company):
    d = desk(ROWS)
    card = d.pending_command(word)[0].text
    assert "[1/1]" in card and company in card
    assert "[1/3]" in d.pending_command("all")[0].text  # the next /pending has all again


def test_after_a_screen_the_jobs_for_pending_are_looked_at():
    d = desk(ROWS)
    seen = []
    d.find_forms = lambda rows, platform, progress: seen.append(len(rows)) or ff.Result(
        looked=3, ways={"a": ff.Way(ff.AUTOPILOT), "b": ff.Way(ff.BY_HAND)})
    text = d._find_forms()
    assert seen == [3] and "Who fills the form: 🤖 1 Autopilot, ✋ 1 By hand." in text
    d.find_forms = lambda *a: 1 / 0
    assert "could not be looked for" in d._find_forms()


def test_only_autopilot_jobs_go_to_the_queue_and_the_others_come_at_once():
    d = desk([{**r, "Status": "Resume built"} for r in ROWS])
    d._yours = 0
    assert [d._for_autopilot(p) for p in ("p0", "p1", "p2")] == [True, False, False]
    assert "2 job(s) are yours to apply" in d._approval_line(0)
    done = SimpleNamespace(job_id="p1", pdf=b"%PDF", file="Drive/Resume_EY.pdf")
    [reply] = d._yours_now(done)
    assert "🔑 Assisted" in reply.text and "https://careers.ey.com" in reply.text
    assert "/copy" in reply.text and reply.document == ("Resume_EY.pdf", b"%PDF")
    assert d._yours_now(SimpleNamespace(job_id="p0", pdf=b"%PDF", file=None)) == []


def test_an_untested_company_form_is_tried_once_and_then_known():
    d = desk([{"URL": "https://jobs.dune.example/apply/7"}])
    url, d._yours = d.repo.rows["p0"]["URL"], 0
    row = job_row("p0", d.repo.get_values("p0"))
    assert "✋ By hand: company site, form not tested yet" in d.card(row, 0, 1).text
    assert d._for_autopilot("p0")  # the queue tries it
    form_review.tally(d.state, url, "the page asks for a login", [])
    ff.learn(d.state, "p0", url, DAY)
    d._ways = None
    assert "🔑 Assisted" in d.card(row, 0, 1).text and not d._for_autopilot("p0")


def test_the_weekly_report_counts_the_groups_and_the_success_rate():
    data = audit.AuditInput(
        today=date(2027, 1, 3), jobs=[], contacts=[], issues={},
        ledger={"2026-12-29": {"autopilot.complete": 4, "autopilot.partly": 1}},
        ways={"Autopilot": 6, "Assisted": 13, "By hand": 11})
    lines, _props = audit.scorecard(data, date(2026, 12, 28), date(2027, 1, 3))
    text = "\n".join(lines)
    assert "Autopilot 6, Assisted 13, By hand 11; the autopilot share is 20%" in text
    assert "Autopilot forms filled completely: 4 of 5 (1 partly, 0 blocked)" in text


def test_the_column_is_left_out_until_notion_has_it():
    assert "Apply by" in NEW_JOB_COLUMNS
    assert replace(ff.Way(ff.AUTOPILOT, "x"), why="").line() == "🤖 Autopilot"
