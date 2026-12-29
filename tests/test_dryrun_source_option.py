"""P13 / F25-27 (4 Dec, MongoDB on Greenhouse): "How did you learn about this job?" found no
option for your answer "Company careers page". A careers-page answer now matches by meaning."""

from jobengine.apply import form_bot

OPTIONS = ["Select...", "LinkedIn", "Indeed", "Company Website", "Employee Referral", "Other"]


def test_a_careers_page_answer_picks_the_company_website():
    assert form_bot.choice(OPTIONS, "Company careers page") == 3


def test_with_several_it_picks_the_careers_one():
    options = ["Website", "Careers Site", "Job board"]
    assert form_bot.choice(options, "Company careers page") == 1


def test_other_answers_are_not_touched():
    assert form_bot.choice(OPTIONS, "LinkedIn") == 1
    assert form_bot.choice(["Yes", "No"], "Company careers page") is None


def test_the_dropdown_script_has_the_same_rule():
    assert "careersPick" in form_bot.CHOOSE_JS and "company website" in form_bot.CHOOSE_JS
