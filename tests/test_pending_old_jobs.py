"""F25-05 (3 Dec, DEV bot): /pending offered jobs posted a month ago first. A job posted
more than PENDING_OLD_DAYS ago now comes after the newer ones, whatever its verdict, and its
card says how old it is; nothing is expired or hidden. Small, same screen: no VPN in the
country question."""

from datetime import date

from test_review_one_at_a_time import make_desk

from jobengine.screen.desk import CHOOSE_COUNTRY, PENDING_OLD_DAYS


def test_an_old_job_comes_after_newer_ones():
    d = make_desk()
    before = [r.page_id for r in d.all_ranked()]
    assert before[0] == "nl-sponsor-yes"
    d.repo.rows["nl-sponsor-yes"]["Posted date"] = date(2026, 8, 20)  # 42 days before 1 Oct
    ranked = d.all_ranked()
    after = [r.page_id for r in ranked]
    # F26-08: the verdict leads; inside it the old job comes after every fresh one.
    old = after.index("nl-sponsor-yes")
    verdict = ranked[old].screen_verdict
    same = [r.page_id for r in ranked if r.screen_verdict == verdict]
    assert same[-1] == "nl-sponsor-yes"
    assert all(r.screen_verdict != verdict for r in ranked[old + 1:])
    assert len(after) == len(before)  # nothing hidden


def test_the_card_says_how_old_the_job_is():
    d = make_desk()
    d.repo.rows["pl-clean"]["Posted date"] = date(2026, 8, 20)
    row = next(r for r in d.all_ranked() if r.page_id == "pl-clean")
    short = d.card(row, 0, 1, full=False).text
    full = d.card(row, 0, 1, full=True).text
    assert "posted 42 days ago" in short
    assert "posted 2026-08-20 (42 days ago)" in full
    young = next(r for r in d.all_ranked() if r.page_id == "seed-seen-again")
    assert "days ago" not in d.card(young, 0, 1, full=False).text
    assert PENDING_OLD_DAYS == 14


def test_country_question_has_no_vpn():
    assert "VPN" not in CHOOSE_COUNTRY
