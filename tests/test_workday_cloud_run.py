"""P23 (F25-11, your choice Y-10 on 5 Dec): from Cloud Run Workday answered HTTP 429 to the
very first call of every site (LSEG, Motorola, Accenture NL), so it refuses Cloud Run's
addresses and asking slower does not help. /fetch on Cloud Run does not ask Workday at all;
the PC still does. Made-up sites."""

from test_workday_turns import COMPANIES, NOW, TODAY, Workday, keep_all, no_page

from jobengine.bot_state import FakeBotState
from jobengine.settings import load_settings
from jobengine.sweep.sources import ats


def sweep(s, site):
    return ats.fetch(s, COMPANIES, keep_all, get=site.get, post=site.post, page=no_page,
                     state=FakeBotState(), today=TODAY, now=NOW)


def test_cloud_run_does_not_ask_workday_and_says_where_the_jobs_come_from():
    site = Workday()
    result = sweep(load_settings("dev", {}), site)
    assert site.searches == []
    assert result.workday_line == ("Workday: not read from Cloud Run (Workday refuses its "
                                   "addresses); the jobs of its 14 sites come from your Gmail "
                                   "alerts and /jd")
    assert not any("HTTP 429" in note for note in result.notes)


def test_the_pc_still_reads_workday():
    site = Workday()
    result = sweep(load_settings("local", {}), site)
    assert site.tenants() == [f"co{i}" for i in range(10)]
    assert result.workday_line.startswith("Workday: 10 of 14 sites read")


def test_a_yaml_switch_tries_it_again_from_cloud_run():
    s = load_settings("dev", {})
    s.sweep["ats"] = {**(s.sweep.get("ats") or {}), "workday_on_cloud_run": True}
    assert ats.workday_here(s)
    assert not ats.workday_here(load_settings("dev", {}))
    assert ats.workday_here(load_settings("local", {}))
