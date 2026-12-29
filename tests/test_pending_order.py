"""F26-08 (7 Dec, Full test 1 C-06): /pending week said "Jobs found in the last 3 days", and
the first card was a weak Apply low ("no requirement matched strongly") while better matches
came later: fresh jobs came before the verdict."""

from datetime import date, timedelta

from test_review_one_at_a_time import make_desk

from jobengine.screen.desk import pending_in_scope, pending_scope_text
from jobengine.screen.models import JobRow

TODAY = date(2026, 12, 7)


def test_pending_week_is_seven_days_and_says_so():
    row = JobRow("p", "Acme", "SRE", first_seen=TODAY - timedelta(days=5))
    assert pending_in_scope(row, "days7", TODAY)
    assert not pending_in_scope(row, "week", TODAY)  # the "Last 3 days" button
    assert pending_scope_text("days7") == "found in the last 7 days"
    d = make_desk()
    d.pending_command("week")
    assert d.chosen_scope() == "days7"


def test_the_best_verdict_comes_first_then_fresh_ones():
    d = make_desk()
    ranked = d.all_ranked()
    tiers = ["Apply high", "Apply normal", "Apply low", "Needs review"]
    order = [tiers.index(r.screen_verdict) for r in ranked if r.screen_verdict in tiers]
    assert order == sorted(order)
    low = next((r for r in ranked if r.screen_verdict == "Apply low"), None)
    high = next((r for r in ranked if r.screen_verdict == "Apply high"), None)
    if low is not None and high is not None:
        d.repo.rows[high.page_id]["Posted date"] = date(2026, 8, 20)  # old
        again = [r.page_id for r in d.all_ranked()]
        assert again.index(high.page_id) < again.index(low.page_id)
