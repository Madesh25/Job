"""FETCH-14 (16 Dec, /fetch 10:15 IST): Solas IT Recruitment's LinkedIn job was saved with
Role "Azure Platform Engineer / Dev Ops Engineer (en dash) Dublin" and the Dedupe key "solas it
recruitment|azure platform engineer dev ops engineer dublin|dublin" (the city twice). The
same job from a source without "(en dash) Dublin" would have been saved again."""

import pytest

from jobengine.bot_state import FakeBotState
from jobengine.notion_repo import FakeJobsRepo
from jobengine.sweep import tidy_links
from jobengine.sweep.normalize import dedupe_key, saved_role, without_place

SOLAS = "Azure Platform Engineer / Dev Ops Engineer \u2013 Dublin"
CLEAN = "Azure Platform Engineer / Dev Ops Engineer"


@pytest.mark.parametrize("title,city,country,left", [
    (SOLAS, "Dublin", "Ireland", CLEAN),
    ("DevOps Engineer - Dublin, Ireland", "Dublin", "Ireland", "DevOps Engineer"),
    ("DevOps Engineer (Warsaw)", "Warszawa", "Poland", "DevOps Engineer"),  # the city alias
    ("Cloud Engineer | Netherlands", None, "Netherlands", "Cloud Engineer"),
    ("DevOps Engineer - Kubernetes", "Dublin", "Ireland", "DevOps Engineer - Kubernetes"),
    ("DevOps Engineer - Cork", "Dublin", "Ireland", "DevOps Engineer - Cork"),  # another city
    ("Dublin Airport Dev-Ops Engineer", "Dublin", "Ireland", "Dublin Airport Dev-Ops Engineer"),
    ("Dublin", "Dublin", "Ireland", "Dublin"),  # nothing else would be left
])
def test_the_jobs_own_place_at_the_end_goes(title, city, country, left):
    assert without_place(title, city, country) == left


def test_the_role_and_the_key_have_no_city_in_the_title():
    assert saved_role(SOLAS, "Solas IT Recruitment", "Dublin", "Ireland") == CLEAN
    key = dedupe_key("Solas IT Recruitment", SOLAS, "Dublin", "Ireland")
    assert key == dedupe_key("Solas IT Recruitment", CLEAN, "Dublin", "Ireland")
    assert key.endswith("|azure platform engineer dev ops engineer|dublin")


def test_old_rows_lose_the_place_once():
    repo = FakeJobsRepo([
        {"page_id": "a", "Company": "Solas IT Recruitment", "Role": SOLAS, "Board": "LinkedIn",
         "City": "Dublin", "Country": "Ireland", "URL": "https://example.com/a",
         "Dedupe key": "old", "body": []},
        {"page_id": "b", "Company": "Acme", "Role": "DevOps Engineer - Kubernetes",
         "Board": "LinkedIn", "City": "Dublin", "Country": "Ireland",
         "URL": "https://example.com/b", "Dedupe key": "old b", "body": []},
    ])
    state = FakeBotState()
    state.set(tidy_links.KEY, {"version": 3, "done": True})  # FETCH-10 ran on DEV already
    assert not tidy_links.done(state)
    result = tidy_links.run(repo, state)
    assert repo.rows["a"]["Role"] == CLEAN
    assert repo.rows["a"]["Dedupe key"] == dedupe_key("Solas IT Recruitment", CLEAN, "Dublin",
                                                      "Ireland")
    assert repo.rows["b"]["Role"] == "DevOps Engineer - Kubernetes"
    assert repo.rows["b"]["Dedupe key"] == "old b"
    assert result.placed == [f"Solas IT Recruitment, {SOLAS}"]
    assert result.paid == []
    assert tidy_links.done(state)
