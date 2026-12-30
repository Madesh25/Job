"""APPLY-30 (30 Dec, Isispace): careers.isispace.nl/o/<job> is a Recruitee site on the company's own
address. The bot fills Recruitee forms, but the card said By hand."""

import pytest
from test_apply25_form_finder import desk, world
from test_fetch25_own_domain import RECRUITEE_PAGE, TEAMTAILOR_PAGE

from jobengine import http
from jobengine.apply import form_bot
from jobengine.apply import form_finder as ff

RE = "https://careers.dune.example/o/platform-software-engineer-2"
TT = "https://careers.dune.example/jobs/7012345-platform-engineer"
PLAIN = "<html><body><h1>Platform Engineer</h1></body></html>"


def look(monkeypatch, url, answer, mark=None, platform=""):
    """One run over a job with this link; (its way, the pages opened, the world)."""
    w = world(monkeypatch, {"URL": url}, source="")
    opened = []

    def page(link):
        opened.append(link)
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, tuple) else (link, answer)

    w.deps.page = page
    if mark:
        ff.save(w.deps.state, {"p0": mark}, w.deps.today)
    ff.run(w.deps, w.jobs, ("linkedin.com",), lambda company: platform)
    return ff.marks(w.deps.state).get("p0") or {}, opened, w


@pytest.mark.parametrize("url, page, why", [
    (RE, RECRUITEE_PAGE, "Recruitee form on the company's own site"),
    (TT, TEAMTAILOR_PAGE, "Teamtailor form on the company's own site")])
def test_the_page_names_the_system(monkeypatch, url, page, why):
    mark, opened, w = look(monkeypatch, url, page)
    assert (mark["way"], mark["why"]) == (ff.AUTOPILOT, why) and opened == [url]
    assert w.repo.rows["p0"][ff.COLUMN] == ff.AUTOPILOT and w.repo.rows["p0"]["URL"] == url
    # the card says the same, from the saved mark
    assert ff.way_of("p0", url, w.deps.state).way == ff.AUTOPILOT


def test_isispace_marked_by_hand_before_is_looked_at_once_more(monkeypatch):
    mark, opened, w = look(monkeypatch, RE, RECRUITEE_PAGE, ff.Way(ff.BY_HAND, ff.UNTESTED))
    assert mark["way"] == w.repo.rows["p0"][ff.COLUMN] == ff.AUTOPILOT and len(opened) == 1


@pytest.mark.parametrize("answer", [
    PLAIN, http.HttpError("HTTP 403", 403), ("https://www.dune.example/", RECRUITEE_PAGE)])
def test_another_site_stays_by_hand_and_is_read_once(monkeypatch, answer):
    mark, opened, w = look(monkeypatch, RE, answer, ff.Way(ff.BY_HAND, ff.UNTESTED))
    assert (mark["way"], mark["read"], len(opened)) == (ff.BY_HAND, "1", 1)
    ff.run(w.deps, w.jobs, ("linkedin.com",), lambda company: "")
    assert len(opened) == 1 and w.repo.writes == []


def test_a_page_that_did_not_answer_is_tried_again(monkeypatch):
    mark, opened, w = look(monkeypatch, RE, http.HttpError("no answer", None),
                           ff.Way(ff.BY_HAND, ff.UNTESTED))
    ff.run(w.deps, w.jobs, ("linkedin.com",), lambda company: "")
    assert "read" not in mark and len(opened) == 2


def test_an_unknown_company_address_is_not_opened(monkeypatch):
    mark, opened, _w = look(monkeypatch, "https://dune.example/careers/sre", PLAIN)
    assert mark["way"] == ff.BY_HAND and opened == []


def test_the_system_target_companies_names():
    url = "https://dune.example/careers/sre"
    assert ff.classify(url, platform="Greenhouse").way == ff.AUTOPILOT
    assert ff.classify(url, platform="Custom").way == ff.BY_HAND
    assert ff.classify("https://www.linkedin.com/jobs/view/1/", platform="Greenhouse",
                       blocked=("linkedin.com",)).way == ff.BY_HAND
    # what a dry run learned about this job is stronger
    saved = {"p0": {"way": ff.ASSISTED, "why": "this site did not let the bot fill its form"}}
    assert ff.way_of("p0", url, None, saved, "Greenhouse").way == ff.ASSISTED


def test_the_desk_hands_such_a_job_to_the_finder_once():
    d = desk([{"URL": RE, ff.COLUMN: ff.BY_HAND},
              {"URL": "https://dune.example/careers/sre", ff.COLUMN: ff.BY_HAND}])
    ff.save(d.state, {"p0": ff.Way(ff.BY_HAND, ff.UNTESTED),
                      "p1": ff.Way(ff.BY_HAND, ff.UNTESTED)}, d.today())
    seen = []
    d.find_forms = lambda rows, platform, progress: (
        seen.append([r.page_id for r in rows]) or ff.Result())
    d._find_forms()
    assert seen == [["p0"]]


def test_the_form_page_of_teamtailor_on_the_companys_own_address():
    assert form_bot.form_page(TT, TEAMTAILOR_PAGE) == f"{TT}/applications/new"
    assert form_bot.form_page(TT, PLAIN) is None
    assert form_bot.form_page(RE, RECRUITEE_PAGE) == f"{RE}/c/new"
