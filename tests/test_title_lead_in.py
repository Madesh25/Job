"""FETCH-16 (21 Dec 22:29 IST, a LinkedIn alert at /fetch 22:24): Role "De Rijksoverheid zoekt:
Privacy Infrastructure Engineer" kept the Dutch lead-in ("the national government is looking
for:"), and so did the Dedupe key."""

import pytest

from jobengine.bot_state import FakeBotState
from jobengine.notion_repo import FakeJobsRepo
from jobengine.sweep import tidy_links
from jobengine.sweep.normalize import dedupe_key, saved_role, without_lead_in

MIVD = "De Rijksoverheid zoekt: Privacy Infrastructure Engineer"
CLEAN = "Privacy Infrastructure Engineer"


@pytest.mark.parametrize("title,left", [
    (MIVD, CLEAN),
    ("Wij zoeken: DevOps Engineer", "DevOps Engineer"),
    ("We are hiring: Site Reliability Engineer", "Site Reliability Engineer"),
    ("Acme is looking for: Cloud Engineer (AWS)", "Cloud Engineer (AWS)"),
    ("Vacature: Platform Engineer", "Platform Engineer"),
    ("Szukamy: Inżynier DevOps", "Inżynier DevOps"),
    ("Engineer: Platform", "Engineer: Platform"),  # the colon is part of the title
    ("Senior DevOps Engineer: Kubernetes and GitOps", "Senior DevOps Engineer: Kubernetes and "
     "GitOps"),
    ("We are hiring:", "We are hiring:"),  # nothing else would be left
])
def test_a_lead_in_before_the_title_goes(title, left):
    assert without_lead_in(title) == left


def test_the_role_and_the_key_have_no_lead_in():
    assert saved_role(MIVD, "MIVD", "Zoetermeer", "Netherlands") == CLEAN
    key = dedupe_key("MIVD", MIVD, "Zoetermeer", "Netherlands")
    assert key == dedupe_key("MIVD", CLEAN, "Zoetermeer", "Netherlands")
    assert "zoekt" not in key


def test_old_rows_lose_the_lead_in_once():
    repo = FakeJobsRepo([
        {"page_id": "a", "Company": "MIVD", "Role": MIVD, "Board": "LinkedIn",
         "City": "Zoetermeer", "Country": "Netherlands", "URL": "https://example.com/a",
         "Dedupe key": "old", "body": []},
        {"page_id": "b", "Company": "Acme", "Role": "Engineer: Platform", "Board": "LinkedIn",
         "City": "Utrecht", "Country": "Netherlands", "URL": "https://example.com/b",
         "Dedupe key": "old b", "body": []},
    ])
    state = FakeBotState()
    state.set(tidy_links.KEY, {"version": 4, "done": True})  # FETCH-14 ran on DEV already
    assert not tidy_links.done(state)
    result = tidy_links.run(repo, state)
    assert repo.rows["a"]["Role"] == CLEAN
    assert repo.rows["a"]["Dedupe key"] == dedupe_key("MIVD", CLEAN, "Zoetermeer",
                                                      "Netherlands")
    assert repo.rows["b"]["Dedupe key"] == "old b"
    assert result.led == [f"MIVD, {MIVD}"] and result.placed == [] and result.paid == []
    assert tidy_links.done(state)
