"""FETCH-45 E (30 Dec, prod): Data Platform Engineer was saved twice, from Adzuna as "Recruitment
Loop" with only "Poland" and from freehire.me as "RecruitmentLoop" in Krakow. One job in several
places is one row; that rule compared the names with their spaces."""

import pytest
from test_fetch23c_double_rows import existing, sweep

ROLE = "Data Platform Engineer"


@pytest.mark.parametrize("old, new, place, saved", [
    (("Recruitment Loop", None), "RecruitmentLoop", "Krak\u00f3w, Poland", 0),
    (("RecruitmentLoop", "Krak\u00f3w"), "Recruitment Loop", "Poland", 0),
    (("Recruitment Loops", None), "RecruitmentLoop", "Krak\u00f3w, Poland", 1),  # another name
])
def test_a_name_with_and_without_a_space_is_one_company(old, new, place, saved):
    company, city = old
    _repo, summary = sweep([existing(company, ROLE, city, "Poland")], new, ROLE, place)
    assert (summary.new, summary.other_cities) == (saved, 1 - saved)


def test_another_title_stays_its_own_job():
    _repo, summary = sweep([existing("Recruitment Loop", ROLE, None, "Poland")],
                           "RecruitmentLoop", "Cloud Platform Engineer", "Krak\u00f3w, Poland")
    assert summary.new == 1
