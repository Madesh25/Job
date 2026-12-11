"""F27-03 (7 Dec, Full test 2 C-05): Serco led /pending as Apply high while its Why said "not
screened (the AI gave no table)". It was screened on 5 Nov, before a description with fewer
than 2 requirements became Needs review (20 Nov)."""

from test_telegram_bot import desk  # noqa: F401  (desk is a fixture)

from jobengine.screen.runner import SECTION_PREFIX


def first_card(d):
    d.choose_country(None, "all")  # every job, every country
    return d.pending(0)[0].text


def test_an_old_apply_verdict_without_a_table_is_set_aside(desk):  # noqa: F811
    before = first_card(desk)
    top = next(pid for pid, row in desk.repo.rows.items()
               if row.get("Company") and row["Company"] in before
               and str(row.get("Screen verdict", "")).startswith("Apply"))
    row = desk.repo.rows[top]
    row["body"] = [b for b in row.get("body") or [] if not b.startswith(SECTION_PREFIX)
                   and " | " not in b] + [f"{SECTION_PREFIX}V16, 2026-11-05)",
                                          "Verdict: Apply high"]
    after = first_card(desk)
    assert row["Company"] not in after.splitlines()[1]
    assert row["Screen verdict"] == "Needs review"
    assert row["body"][-1].startswith("Screening check (")
    assert "no requirement table" in row["body"][-1]


def test_a_screened_row_with_its_table_is_shown(desk):  # noqa: F811
    text = first_card(desk)
    assert "Apply" in text.splitlines()[0]
