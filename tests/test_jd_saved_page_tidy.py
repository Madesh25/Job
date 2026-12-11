"""P14 / F25-31 (4 Dec, Lufthansa Systems on DEV): the row kept the Adzuna snippet, a pasted
snippet and their "snippet only" notes above the full description; the saved page kept
"Apply now" and a bare date; "2-4+ years" became "4+ years"."""

from test_review_one_at_a_time import make_desk

from jobengine.screen import saved_page
from jobengine.sweep.normalize import experience, years_required

FULL = ("Integration Systems Engineer (Security & Compliance)\n" + "You will advise on cloud "
        "security, governance, risk and compliance across our platforms. " * 20)


def test_a_range_with_a_plus_counts_from_its_low_end():
    text = "What do we expect\n• 2-4+ years of experience in Cybersecurity, Cloud Security."
    assert experience(text) == "2-4 years" and years_required(text) == 2
    assert experience("5+ years of experience") == "5+ years"


def test_saved_page_drops_apply_now_and_bare_dates():
    html = ("<html><body><main><h1>Integration Systems Engineer</h1><p>Apply now</p>"
            "<p>2026-12-18</p><p>Apply now</p><p>" + "You will advise on cloud security. " * 20
            + "</p></main></body></html>")
    text = saved_page.description(html)
    assert "Apply now" not in text and "2026-12-18" not in text
    assert "You will advise on cloud security." in text


def test_older_snippets_give_way_to_the_full_description():
    d = make_desk()
    pid = "pl-clean"
    d.repo.rows[pid]["body"] = [
        "Description source: adzuna (snippet only)", "What do we expect Security ...",
        "Company site check (2026-12-04): its site could not be checked.",
        "Screening (V16, 2026-12-04)", "Gap | x | none", "Verdict: Needs review",
        "Note: snippet only, paste the full JD with /jd",
        "Description source: pasted (full)", "What do we expect: 2-4+ years.",
        "Screening (V16, 2026-12-04)", "Verdict: Needs review",
        "Note: snippet only, paste the full JD with /jd"]
    d._save_description(pid, FULL, "saved page")
    body = d.repo.rows[pid]["body"]
    assert not any("snippet only" in b for b in body)
    assert "What do we expect Security ..." not in body
    assert body[0].startswith("Older snippet text removed (")
    assert any(b.startswith("Description source: saved page (full)") for b in body)
    assert body.count("Screening (V16, 2026-12-04)") >= 2  # the screenings stay (history)


def test_one_description_only_is_left_alone():
    d = make_desk()
    pid = "pl-clean"
    before = list(d.repo.rows[pid].get("body") or [])
    d._fold_old_snippets(pid)
    assert d.repo.rows[pid].get("body") == before or before == []
