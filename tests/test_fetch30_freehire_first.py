"""FETCH-30 (24 Dec, first live test): freehire.me is asked for every waiting job before the
slow look-up; a job still open counts, not only its posting date; company names as job
systems write them (inetum2, Soprasteria1, mobility); a "| 1" title ending is left out.
Hit fields as the API returns them (made-up texts)."""

from datetime import date

import pytest
from test_fetch27_freehire import S, hit

from jobengine.bot_state import FakeBotState
from jobengine.notion_repo import FakeJobsRepo
from jobengine.sweep import copy_boards, freehire, freehire_pass
from jobengine.sweep.models import SweepSummary
from jobengine.sweep.normalize import dedupe_key, saved_role

TODAY = date(2026, 12, 24)
FULL = ["Description source: company site", " ".join(["Kubernetes and Terraform."] * 60)]


def fits(h, company="Fincons Group", role="Cloud Engineer - Advanced", city="Warsaw",
         country="Poland", seen=TODAY):
    return copy_boards.freehire_fits(S, freehire.to_hit(h), company, role, city, country,
                                     600, ("pracuj.pl",), seen, TODAY)


def row(company, role, city="Warszawa", country="Poland", seen="2026-12-23", ids="gmail:1",
        status="New", body=None):
    return {"Company": company, "Role": role, "City": city, "Country": country,
            "Status": status, "Screen verdict": "Unscreened", "First seen": seen,
            "Posting IDs": ids, "body": list(body or [])}


# ---------------------------------------------------------------- part B: still open


def test_an_open_job_from_its_own_system_counts_whatever_its_age():
    f5 = hit(source="workday", source_type="ats", posted="2026-10-13T00:00:00Z",
             last_seen_at="2026-12-20T05:00:00Z")
    assert fits(f5) == ""  # F5: posted 13 Oct, seen open 4 days ago
    lyten = hit(source="lever", source_type="company", posted="2026-08-07T00:00:00Z",
                last_seen_at="2026-12-15T00:00:00Z")
    assert fits(lyten) == ""
    assert fits({**f5, "last_seen_at": "2026-11-01T00:00:00Z"}) == "too old"  # not seen lately
    assert fits({**f5, "closed_at": "2026-12-21T00:00:00Z"}) == "closed"
    board = hit(source="whatjobs-pl", source_type="aggregator", posted="2026-09-01T00:00:00Z",
                last_seen_at="2026-12-23T00:00:00Z")
    assert fits(board) == "too old"  # a copy from another board keeps the 60 days


# ---------------------------------------------------------------- part C: names and titles


def test_names_as_job_systems_write_them():
    inetum = hit(company="inetum2", title="Cloudflare Platform Engineer", source="smartrecruiters")
    assert fits(inetum, "Inetum", "Cloudflare Platform Engineer") == ""
    assert fits({**inetum, "source_type": "aggregator"}, "Inetum",
                "Cloudflare Platform Engineer") == "another company"  # only from its own system
    sopra = hit(company="Soprasteria1", title="DevOps Engineer", source="workday")
    assert fits(sopra, "Sopra Steria", "DevOps Engineer") == ""
    mobility = hit(company="mobility", title="DevOps Engineer", source="workday",
                   city=None, country="pl")
    mobility["location"] = "PL - GDANSK (Olivia Business Centre)"
    assert fits(mobility, "Mobility Global", "DevOps Engineer", "Gdańsk") == ""
    assert fits(mobility, "Mobility Global", "DevOps Engineer", "Warszawa") == "another company"
    assert fits(mobility, "Mobility Global", "Senior DevOps Engineer",
                "Gdańsk") == "another company"
    assert fits({**mobility, "source_type": "aggregator"}, "Mobility Global",
                "DevOps Engineer", "Gdańsk") == "another company"
    assert fits(hit(company="Swisscom", title="DevOps Engineer (AWS Migration)", city="Rotterdam",
                    country="nl"), "Swisscom", "DevOps Engineer", "Rotterdam",
                "Netherlands") == "another title"


def test_a_running_number_ending_is_left_out():
    assert saved_role("Cloudflare Platform Engineer | 1", "Inetum") == (
        "Cloudflare Platform Engineer")
    assert saved_role("Kubernetes Platform Engineer / 1", "Inetum") == (
        "Kubernetes Platform Engineer")
    assert saved_role("Support Engineer 24/7", "Acme") == "Support Engineer 24/7"
    # Inetum was saved twice on 24 Dec (LinkedIn and Adzuna): one Dedupe key now.
    assert dedupe_key("Inetum Polska", "Cloudflare Platform Engineer | 1", None, "Poland") == (
        dedupe_key("Inetum Polska", "Cloudflare Platform Engineer", None, "Poland"))
    assert freehire.to_hit(hit(title="Cloud Engineer - Advanced | 1")).title == (
        "Cloud Engineer - Advanced")


@pytest.mark.parametrize("source", ["linkedin", "justjoinit"])
def test_linkedin_and_justjoin_copies_are_still_refused(source):
    assert fits(hit(source=source, source_type="social")).startswith("copy from")


# ---------------------------------------------------------------- part A: the quick pass


def answers_by_company(client, by_company):
    calls = []

    def get(url, params, headers):
        calls.append(params["q"])
        found = [h for name, h in by_company.items() if params["q"].startswith(name)]
        return {"data": found, "meta": {}}

    client._get = get
    return calls


def test_every_waiting_job_is_asked_first_and_filled(freehire_quiet):
    repo = FakeJobsRepo([
        {"page_id": "fincons", **row("Fincons Group", "Cloud Engineer - Advanced",
                                     seen="2026-12-21")},
        {"page_id": "cantor", **row("Cantor Fitzgerald", "Platform Engineer")},
        {"page_id": "full", **row("Acme", "SRE", body=FULL)},
        {"page_id": "old", **row("Oldco", "SRE", seen="2026-12-01")},
        {"page_id": "swisscom", **row("Swisscom", "DevOps Fullstack Engineer", "Rotterdam",
                                      "Netherlands", ids="ats:recruitee-swisscom-2813379")},
        {"page_id": "expired", **row("Gone", "SRE", status="Expired")},
        {"page_id": "nowhere", **row("Elsewhere", "SRE", country="Other")},
    ])
    calls = answers_by_company(freehire_quiet, {
        "Fincons Group": hit(),
        "Cantor Fitzgerald": hit(company="Cantor Fitzgerald", title="Platform Engineer",
                                 source="oracle", slug="cantor"),
        "Swisscom": hit(company="Swisscom", title="DevOps Fullstack Engineer",
                        city="Rotterdam", country="nl", slug="other-team")})
    state = FakeBotState()
    result = freehire_pass.run(S, repo, state, TODAY, 600, ("pracuj.pl",))
    assert calls == ["Cantor Fitzgerald Platform Engineer",  # newest first
                     "Fincons Group Cloud Engineer - Advanced"]
    assert result.asked == 2 and sorted(result.page_ids) == ["cantor", "fincons"]
    assert result.filled[0] == "Cantor Fitzgerald, Platform Engineer (freehire.me (Oracle))"
    assert repo.rows["fincons"]["body"][0].startswith(
        "Description source: copy on freehire.me (JazzHR), for reading only")
    assert "body" not in repo.rows["swisscom"] or not repo.rows["swisscom"]["body"]
    assert repo.rows["fincons"]["Status"] == "New"  # the URL and status stay


def test_a_job_without_a_result_is_not_asked_again_for_two_days(freehire_quiet):
    repo = FakeJobsRepo([{"page_id": "a", **row("Nobody", "SRE")}])
    calls = answers_by_company(freehire_quiet, {})
    state = FakeBotState()
    freehire_pass.run(S, repo, state, TODAY, 600, ())
    freehire_pass.run(S, repo, state, TODAY, 600, ())
    freehire_pass.run(S, repo, state, date(2026, 12, 25), 600, ())
    assert len(calls) == 1
    freehire_pass.run(S, repo, state, date(2026, 12, 26), 600, ())
    assert len(calls) == 2


def test_the_request_limit_the_time_limit_and_429(freehire_quiet, monkeypatch):
    rows = [{"page_id": f"r{n}", **row(f"Co {n}", "SRE")} for n in range(90)]
    repo = FakeJobsRepo(rows)
    calls = answers_by_company(freehire_quiet, {})
    result = freehire_pass.run(S, repo, FakeBotState(), TODAY, 600, ())
    assert result.asked == freehire_pass.MAX_REQUESTS == len(calls) == 80
    now = [0.0]
    calls.clear()

    def tick():
        now[0] += 50
        return now[0]

    freehire_pass.run(S, repo, FakeBotState(), TODAY, 600, (), clock=tick)
    assert 0 < len(calls) < 5  # MAX_SECONDS
    freehire_quiet.stopped = "freehire.me answered HTTP 429: no more requests this run"
    stopped = freehire_pass.run(S, repo, FakeBotState(), TODAY, 600, ())
    assert stopped.asked <= 1 and stopped.page_ids == []


def test_the_fetch_summary_says_it():
    summary = SweepSummary(freehire_asked=3,
                           freehire_filled=["Fincons Group, Cloud Engineer (freehire.me (JazzHR))"])
    assert "From freehire.me for waiting jobs: 1 of 3 asked" in summary.short_text()
    assert "- Fincons Group, Cloud Engineer (freehire.me (JazzHR))" in summary.friendly_text()
