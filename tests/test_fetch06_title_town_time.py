"""FETCH-06 (14 and 15 Dec): Adzuna Netherlands titles kept the pay (PGGM "... - <amount> A
Month", RevoData "<amount> A Year"); /alertcheck did not know Nederhorst den Berg; the own job
link lookup took over 4 of the 11 minutes of /fetch."""

from test_job_links import BOARDS, deps, row

from jobengine.settings import load_settings
from jobengine.sweep import job_links
from jobengine.sweep.normalize import Rules, dedupe_key, detect_location, saved_role, without_pay


def test_the_pay_leaves_the_title_and_the_dedupe_key():
    title = "Data Platform Engineer - Investment Management It Infrastructure - €4,500 A Month"
    assert saved_role(title, "PGGM") == \
        "Data Platform Engineer - Investment Management It Infrastructure"
    assert without_pay("Cloud Engineer - €60,000 - €75,000 A Year") == "Cloud Engineer"
    assert without_pay("SRE 4500 EUR per month") == "SRE"
    assert without_pay("DevOps Engineer €5k \u2013 €6k a month") == "DevOps Engineer"
    assert dedupe_key("PGGM", title, "Zeist", "Netherlands") == dedupe_key(
        "PGGM", "Data Platform Engineer - Investment Management It Infrastructure", "Zeist",
        "Netherlands")


def test_numbers_that_are_not_pay_stay():
    for title in ("DevOps Engineer 2", "Level 3 Support Engineer", "DevOps Engineer (24/7)",
                  "€4,500 A Month"):
        assert without_pay(title) == title


def test_nederhorst_den_berg_is_a_dutch_town():
    rules = Rules.from_config(load_settings("local", {}).sweep)
    assert detect_location("Nederhorst den Berg", rules) == ("Netherlands",
                                                             "Nederhorst den Berg")


def test_the_lookup_stops_starting_jobs_when_its_time_is_up(monkeypatch):
    times = iter([0.0] + [10.0] + [1000.0] * 20)  # the start, one job in time, then late
    monkeypatch.setattr(job_links, "_clock", lambda: next(times))
    d = deps([row("Dune Data", "DevOps Engineer"), row("Dune Data", "SRE")])
    result = job_links.run(d, BOARDS)
    assert result.again == 1  # looked up at the next /fetch
    second = job_links.run(d, BOARDS)
    assert second.tried >= 1  # it was not marked as tried
