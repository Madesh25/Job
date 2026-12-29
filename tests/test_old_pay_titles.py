"""FETCH-10 (15 Dec, 11:20 IST): three Adzuna rows saved on 14 Dec, before FETCH-06 and
FETCH-09, still had the pay in Role and the Dedupe key. The one-time tidy pass in /fetch
(version 3) gives every board's rows the title without the pay and builds the key again."""

from jobengine.bot_state import FakeBotState
from jobengine.notion_repo import FakeJobsRepo
from jobengine.sweep import tidy_links
from jobengine.sweep.normalize import dedupe_key


def row(page_id, company, role, board="Adzuna", city="Utrecht"):
    return {"page_id": page_id, "Company": company, "Role": role, "Board": board,
            "City": city, "Country": "Netherlands", "URL": f"https://www.adzuna.nl/details/{page_id}",
            "Dedupe key": f"old|{role.lower()}", "body": []}


PGGM = "Data Platform Engineer - Investment Management It Infrastructure - €4,500 A Month"


def test_old_titles_lose_the_pay_and_get_their_key_again():
    repo = FakeJobsRepo([
        row("a", "PGGM", PGGM, city="Zeist"),
        row("b", "RevoData", "Data Platform Engineer - €60,000 - €75,000 A Year"),
        row("c", "TreeHouse", "Devops Engineer - €5,000 A Month", board="Jooble"),
        row("d", "Acme", "DevOps Engineer 2"),
    ])
    state = FakeBotState()
    result = tidy_links.run(repo, state)
    assert repo.rows["a"]["Role"] == \
        "Data Platform Engineer - Investment Management It Infrastructure"
    assert repo.rows["a"]["Dedupe key"] == dedupe_key(
        "PGGM", "Data Platform Engineer - Investment Management It Infrastructure", "Zeist",
        "Netherlands")
    assert repo.rows["b"]["Role"] == "Data Platform Engineer"
    assert repo.rows["c"]["Role"] == "Devops Engineer"  # any board
    assert repo.rows["d"]["Role"] == "DevOps Engineer 2"  # not pay: untouched
    assert sorted(result.paid) == [f"PGGM, {PGGM}",
                                   "RevoData, Data Platform Engineer - €60,000 - €75,000 A Year",
                                   "TreeHouse, Devops Engineer - €5,000 A Month"]
    assert tidy_links.done(state)


def test_it_runs_again_where_version_2_ran_already():
    state = FakeBotState()
    state.set(tidy_links.KEY, {"version": 2, "done": True})  # FETCH-09 ran on DEV already
    assert not tidy_links.done(state)
    repo = FakeJobsRepo([row("a", "PGGM", PGGM)])
    assert tidy_links.run(repo, state).paid == [f"PGGM, {PGGM}"]
