"""FETCH-17 (23 Dec 12:28 IST, /fetch on DEV): JustJoin IT alert jobs abroad were saved as
Poland with no city (JellyLabs Tech in Ad-Dauha, emagine in Porto; 19 of 19 such rows named a
place abroad in the link): the board's home country was used when the card named no place."""

import pytest
from test_fetch_rules import RULES

from jobengine.bot_state import FakeBotState
from jobengine.notion_repo import FakeJobsRepo
from jobengine.sweep import tidy_links
from jobengine.sweep.models import RawPosting
from jobengine.sweep.normalize import Job, Skipped, normalize

ACTIVE = ["Poland", "Netherlands", "Ireland"]
LINK = "https://justjoin.it/job-offer/{}"


def card(slug, place="", board="JustJoin IT"):
    return RawPosting(source="gmail", board=board, title="DevOps Engineer", company="Acme",
                      location_text=place, url=LINK.format(slug), posting_id=slug,
                      location_area=("Poland",))


@pytest.mark.parametrize("slug,reason", [
    ("jellylabs-tech-devops-engineer-sre-ad-dauha-devops",
     "location not recognised (ad dauha, from the JustJoin IT link)"),
    ("emagine-polska-incident-and-change-management-devops-engineer-porto-devops",
     "location not recognised (porto, from the JustJoin IT link)"),
    ("acme-devops-engineer-stockholm-devops",
     "location not recognised (stockholm, from the JustJoin IT link)"),
    ("acme-devops-engineer-birkirkara-admin",
     "location not recognised (birkirkara, from the JustJoin IT link)"),
    ("acme-devops-engineer-bengaluru-devops", "country not active (India)"),
    ("acme-devops-engineer-pune-devops", "country not active (India)"),
])
def test_a_place_abroad_in_the_link_is_not_poland(slug, reason):
    got = normalize(card(slug), RULES, ACTIVE)
    assert isinstance(got, Skipped) and got.reason == reason


@pytest.mark.parametrize("slug,city", [
    ("cyclad-cloud-engineer-iaas--advanced-level-warszawa-devops", "Warszawa"),
    ("acme-devops-engineer-krakow-devops", "Kraków"),
    ("acme-devops-engineer-bielsko-biala-admin", "Bielsko-Biała"),
])
def test_a_polish_city_in_the_link_stays_poland_with_its_city(slug, city):
    got = normalize(card(slug), RULES, ACTIVE)
    assert isinstance(got, Job) and (got.country, got.city) == ("Poland", city)


def test_a_town_the_rules_do_not_know_is_skipped_with_its_name():
    got = normalize(card("acme-devops-engineer-wolomin-devops"), RULES, ACTIVE)
    assert isinstance(got, Skipped) and "wolomin" in got.reason  # never lost without a note


def test_remote_links_cards_with_a_city_and_other_boards_are_as_before():
    remote = normalize(card("acme-devops-engineer-remote-devops"), RULES, ACTIVE)
    assert isinstance(remote, Job) and remote.country == "Poland"
    named = normalize(card("acme-devops-engineer-porto-devops", place="Warszawa"), RULES, ACTIVE)
    assert isinstance(named, Job) and named.city == "Warszawa"  # the card's city wins
    other = RawPosting(source="gmail", board="NoFluffJobs", title="DevOps Engineer",
                       company="Acme", location_text="", url="https://nofluffjobs.com/x",
                       posting_id="x", location_area=("Poland",))
    assert isinstance(normalize(other, RULES, ACTIVE), Job)


def test_saved_rows_abroad_are_skipped_once_with_a_note():
    base = {"Company": "emagine Polska", "Role": "DevOps Engineer", "Board": "JustJoin IT",
            "Country": "Poland", "City": "", "Dedupe key": "k", "body": []}
    repo = FakeJobsRepo([
        {**base, "page_id": "porto", "Status": "Screened", "Screen verdict": "Needs review",
         "URL": LINK.format("emagine-polska-devops-engineer-porto-devops")},
        {**base, "page_id": "warsaw", "Status": "New", "Screen verdict": "Unscreened",
         "URL": LINK.format("acme-devops-engineer-warszawa-devops")},
        {**base, "page_id": "applied", "Status": "Applied", "Screen verdict": "Apply normal",
         "URL": LINK.format("acme-devops-engineer-porto-devops")},
        {**base, "page_id": "linkedin", "Board": "LinkedIn", "Status": "New",
         "Screen verdict": "Unscreened", "URL": "https://www.linkedin.com/jobs/view/1"},
    ])
    state = FakeBotState()
    state.set(tidy_links.KEY, {"version": 5, "done": True})  # FETCH-16 ran on DEV already
    result = tidy_links.run(repo, state, RULES, "23 Dec")
    assert result.abroad == ["emagine Polska, DevOps Engineer (porto)"]
    assert repo.rows["porto"]["Screen verdict"] == "Skip"
    assert repo.rows["porto"]["Skip reason"] == "Other"
    assert "the JustJoin IT link names Porto" in repo.rows["porto"]["body"][-1]
    for pid in ("warsaw", "applied", "linkedin"):
        assert repo.rows[pid]["Screen verdict"] != "Skip"
    assert tidy_links.done(state)
