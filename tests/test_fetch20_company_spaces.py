"""FETCH-20 (23 Dec, DEV): 'Cloud Security Software Engineer', Dublin, was saved twice:
'JPMorgan Chase' from its own site and 'JPMorganChase' from a LinkedIn alert. The Dedupe
keys differed only by a space in the company part."""

from test_telegram_bot import settings

from jobengine.bot_state import FakeBotState
from jobengine.sweep.fakes import FAKE_TODAY
from jobengine.sweep.normalize import dedupe_company, dedupe_key, key_parts, variant_key
from jobengine.sweep.runner import fake_deps, run_sweep

ROLE = "Cloud Security Software Engineer"


def test_a_space_in_the_company_name_is_the_same_company_when_keys_are_compared():
    a = dedupe_key("JPMorgan Chase", ROLE, "Dublin", "Ireland")
    b = dedupe_key("JPMorganChase", ROLE, "Dublin", "Ireland")
    assert a != b  # the stored key is not changed
    assert variant_key(a) == variant_key(b)
    assert key_parts(a) == key_parts(b)
    assert key_parts(a)[0] == "jpmorganchase"
    other = dedupe_key("JPMorgan Chase", ROLE, "Glasgow", "United Kingdom")
    assert variant_key(other) != variant_key(a)  # another city is another job


def test_a_later_fetch_finds_the_row_when_the_name_is_written_without_a_space():
    s = settings()
    deps = fake_deps(s)
    run_sweep(s, deps, FAKE_TODAY, state=FakeBotState())
    repo = deps.repo
    repo.writes.clear()
    run_sweep(s, deps, FAKE_TODAY, state=FakeBotState())
    seen_again = {pid for kind, pid, _ in repo.writes if kind == "update"}
    before = len(repo.rows)
    pid = next(p for p in sorted(seen_again)
               if " " in dedupe_company(str(repo.rows[p].get("Company"))))
    # as another site wrote it ("JPMorganChase"; a legal suffix such as "Ltd" glued to the
    # name is another matter, left as it is)
    repo.rows[pid]["Company"] = dedupe_company(str(repo.rows[pid]["Company"])).replace(" ", "")
    repo.rows[pid]["Posting IDs"] = ""  # found by its key only, not by the same posting
    repo.writes.clear()
    run_sweep(s, deps, FAKE_TODAY, state=FakeBotState())
    assert len(repo.rows) == before  # the same row: updated, not saved again
    assert any(kind == "update" and p == pid for kind, p, _ in repo.writes)
