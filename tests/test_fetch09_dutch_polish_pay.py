"""FETCH-09 (15 Dec): the FETCH-06 rule cut English pay endings only. Capgemini's "Devops
Engineer - <amount> - <amount> Per Maand" (Adzuna NL) kept its pay in the title."""

import pytest

from jobengine.sweep.normalize import dedupe_key, saved_role, without_pay


@pytest.mark.parametrize("title", [
    "Devops Engineer - €3.500 - €5.500 Per Maand",
    "Devops Engineer - €4.000 per maand",
    "Devops Engineer - €60.000 per jaar",
    "Devops Engineer - €60.000 - €75.000 op jaarbasis",
    "Devops Engineer - €45 per uur",
    "Devops Engineer 15 000 - 20 000 PLN/mies.",
    "Devops Engineer 20000 PLN brutto miesięcznie",
    "Devops Engineer 100-120 PLN/h netto",
])
def test_dutch_and_polish_pay_leaves_the_title(title):
    assert without_pay(title) == "Devops Engineer"
    assert saved_role(title, "Capgemini") == "Devops Engineer"
    assert dedupe_key("Capgemini", title, "Utrecht", "Netherlands") == \
        dedupe_key("Capgemini", "Devops Engineer", "Utrecht", "Netherlands")


@pytest.mark.parametrize("title", [
    "DevOps Engineer 24/7",
    "Platform Engineer (Uur)",
    "DevOps Engineer 3rd Year Graduate",
    "Engineer 2nd line",
    "Cloud Engineer - Per Maand contract",
])
def test_words_without_an_amount_stay(title):
    assert without_pay(title) == title
