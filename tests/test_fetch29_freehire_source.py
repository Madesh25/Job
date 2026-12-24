"""FETCH-29 (your approval, 24 Dec): freehire.me as a job source, so new jobs arrive with their
description. Blocked sources and jobs without a company are left out; a job already saved
from a LinkedIn alert gets the text and no second row; HTTP 429 or an empty answer never
stops /fetch. Hit fields as the API returns them (made-up texts)."""

from test_fetch27_freehire import hit
from test_runner import TODAY, S

from jobengine.bot_state import FakeBotState
from jobengine.sweep.models import SourceResult
from jobengine.sweep.normalize import dedupe_key
from jobengine.sweep.runner import fake_deps, run_sweep
from jobengine.sweep.sources import freehire as source

TEXT = "You keep our Kubernetes platform on AWS healthy, with Terraform and Argo CD. " * 15


def answers(client, *pages):
    calls = []
    left = list(pages)

    def get(url, params, headers):
        calls.append(dict(params))
        return {"data": list(left.pop(0)) if left else [], "meta": {}}

    client._get = get
    return calls


def one_term(enabled=True):
    return S.model_copy(update={"sweep": {**S.sweep, "freehire": {
        **S.sweep["freehire"], "enabled": enabled, "search_terms": ["devops engineer"]}}})


def test_a_saved_answer_gives_postings_with_the_full_description(freehire_quiet):
    calls = answers(freehire_quiet, [
        hit(title="DevOps Engineer", company="Dune Data", city="Warsaw", source="lever",
            text=TEXT, slug="devops-dune"),
        hit(title="Site Reliability Engineer", company="Harbour Soft", city="Dublin",
            country="ie", source="greenhouse", text=TEXT, slug="sre-harbour")])
    result = source.fetch(one_term())
    [first, second] = result.postings
    assert (first.source, first.board, first.title, first.company) == (
        "freehire", "Other", "DevOps Engineer", "Dune Data")
    assert first.location_text == "Warsaw, Poland" and second.location_text == "Dublin, Ireland"
    assert first.url == "https://freehire.me/jobs/devops-dune"  # never opened by the bot
    assert first.description == TEXT.strip() and not first.description_is_snippet
    assert first.description_origin == "found on freehire.me (Lever)"
    assert calls == [{"q": "devops engineer", "limit": 100, "description_format": "text",
                      "posted_within_days": 3, "sort": "posted_at", "order": "desc",
                      "offset": 0, "countries": "pl,nl,ie"}]


def test_blocked_sources_closed_jobs_and_no_company_are_left_out(freehire_quiet):
    answers(freehire_quiet, [
        hit(source="linkedin", slug="a"), hit(source="justjoinit", slug="b"),
        hit(source="pracuj-pl", slug="c"), hit(closed_at="2026-12-20T00:00:00Z", slug="d"),
        hit(company="   ", slug="e"),
        hit(source="whatjobs-pl", url="https://www.pracuj.pl/praca/x,oferta,1", slug="f"),
        hit(source="greenhouse", slug="kept")])
    assert [p.posting_id for p in source.fetch(one_term()).postings] == ["kept"]


def test_a_second_page_only_when_the_first_was_full(freehire_quiet):
    full = [hit(slug=f"job-{n}") for n in range(100)]
    calls = answers(freehire_quiet, full, [hit(slug="job-100")])
    result = source.fetch(one_term())
    assert len(result.postings) == 101 and [c["offset"] for c in calls] == [0, 100]
    calls = answers(freehire_quiet, [hit(slug="only")])
    source.fetch(one_term())
    assert [c["offset"] for c in calls] == [0]


def test_429_and_an_empty_answer_never_stop_fetch(freehire_quiet):
    answers(freehire_quiet)
    assert source.fetch(one_term()).notes[-1] == "freehire.me: no new jobs for your search terms"
    freehire_quiet.stopped = "freehire.me answered HTTP 429: no more requests this run"
    result = source.fetch(one_term())
    assert result.postings == [] and result.skipped_reason is None
    assert result.notes == ["freehire.me: freehire.me answered HTTP 429: no more requests this "
                            "run; the next /fetch asks again (0 page(s) read before)"]
    off = source.fetch(one_term(enabled=False))
    assert off.skipped_reason == "freehire.me skipped: switched off (sweep.freehire.enabled)"


def test_a_job_saved_from_linkedin_gets_the_text_and_no_second_row(freehire_quiet):
    deps = fake_deps(S)
    deps.repo.rows["li-netflix"] = {
        "Company": "Netflix", "Role": "Site Reliability Engineer 5", "City": "Amsterdam",
        "Country": "Netherlands", "Board": "LinkedIn",
        "URL": "https://www.linkedin.com/jobs/view/4100000001",
        "Dedupe key": dedupe_key("Netflix", "Site Reliability Engineer 5", "Amsterdam",
                                 "Netherlands"),
        "Posting IDs": "gmail:4100000001", "Times seen": 1, "Status": "New",
        "Screen verdict": "Unscreened", "First seen": TODAY, "Swept date": TODAY}
    answers(freehire_quiet, [
        hit(title="Site Reliability Engineer 5", company="Netflix", city="Amsterdam",
            country="nl", source="lever", text=TEXT, slug="netflix-sre-5"),
        hit(title="Platform Engineer", company="Polder Data", city="Amsterdam", country="nl",
            source="greenhouse", text=TEXT, slug="polder-platform")])
    deps.freehire = lambda: source.fetch(one_term())
    run_sweep(S, deps, TODAY, state=FakeBotState())
    netflix = [r for r in deps.repo.rows.values() if r.get("Company") == "Netflix"]
    assert len(netflix) == 1
    row = netflix[0]
    assert row["URL"] == "https://www.linkedin.com/jobs/view/4100000001"  # never freehire's
    assert "freehire:netflix-sre-5" in row["Posting IDs"]
    assert row["body"][0] == "Description source: freehire (found on freehire.me (Lever))"
    [new] = [r for r in deps.repo.rows.values() if r.get("Company") == "Polder Data"]
    assert new["Board"] == "Other" and new["URL"] == "https://freehire.me/jobs/polder-platform"
    assert new["body"][0] == "Description source: freehire (found on freehire.me (Greenhouse))"


def test_a_failing_source_is_said_in_the_summary():
    deps = fake_deps(S)
    deps.freehire = lambda: SourceResult(name="freehire", skipped_reason="freehire.me failed")
    summary = run_sweep(S, deps, TODAY, state=FakeBotState())
    assert "freehire.me: failed this time" in summary.not_checked
    assert summary.sources["freehire"] == 0 and summary.new > 0  # the other sources went on
