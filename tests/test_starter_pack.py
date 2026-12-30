"""The answer starter pack (28 Oct, your OK): the common form questions asked once, saved
like /answer, salaries per country. Made-up answers."""

from datetime import datetime, timedelta

from test_telegram_bot import Clock, settings, talk

from jobengine.apply import answers, autofill, form_review, starter
from jobengine.apply.form_bot import saved_for
from jobengine.bot_state import FakeBotState
from jobengine.config_store import ConfigStore
from jobengine.notion_repo import FakeTable
from jobengine.screen.desk import fake_desk
from jobengine.sweep.fakes import FAKE_TODAY

NOW = datetime(2026, 10, 28, 10, 0)


def run(state, *replies, bank=None):
    out = [starter.start(state, NOW)]
    for text in replies:
        out.append(starter.reply(state, NOW, text, bank))
    return out


def test_the_first_question_with_an_intro_and_the_answer_is_saved():
    state, bank = FakeBotState(), FakeTable()
    first, saved, skipped = run(state, "4", "skip", bank=bank)
    assert first.startswith("Starter pack: the questions forms ask most, once.")
    assert "Starter question 1 of " in first and "years of professional experience" in first
    assert saved.startswith("Saved: How many years of professional experience = 4\n\n📝 "
                            "Starter question 2 of ")
    assert skipped.startswith("Skipped.\n\n📝 Starter question 3 of ")  # AWS skipped
    assert [r["q"] for r in answers.items(state)] == [
        "How many years of professional experience"]
    assert bank.created[0]["Answer"] == "4" and bank.created[0]["Source"] == "You"


def test_no_salary_question_the_salary_rules_decide():
    """SMALL-01 (14 Dec): /answers start asked the expected salary per country again; you
    removed those answers on 8 Dec so the salary rules (FEAT-04) apply."""
    asked = " ".join(q.asks.lower() for q in starter.QUESTIONS)
    assert "salary" not in asked
    assert not any(set(q.saves) & set(starter.SALARY) for q in starter.QUESTIONS)


def test_stop_and_start_again_asks_only_what_is_open():
    state = FakeBotState()
    run(state, "4")
    assert starter.reply(state, NOW, "stop", None).startswith("Stopped.")
    assert starter.reply(state, NOW, "3", None) is None  # nothing waits now
    again = starter.start(state, NOW)
    assert not again.startswith("Starter pack:")  # no intro the second time
    assert "AWS" in again


def test_a_question_waits_one_hour():
    state = FakeBotState()
    starter.start(state, NOW)
    assert starter.reply(state, NOW + timedelta(minutes=61), "4", None) is None
    assert answers.items(state) == []


def test_all_answered():
    state = FakeBotState()
    starter.start(state, NOW)
    last = None
    for _ in starter.QUESTIONS:
        last = starter.reply(state, NOW, "1", None)
    assert last.startswith("Saved: ") and "That was the last one." in last
    assert starter.start(state, NOW).startswith("All starter questions are answered.")


def test_each_answer_fills_its_own_field_only():
    state = FakeBotState()
    for country, pay in (("Netherlands", "60000 EUR"), ("Poland", "18000 PLN")):
        for q in starter.SALARY:
            answers.save(state, q, pay, country)
    answers.save(state, "Years of experience with AWS", "3")
    answers.save(state, "Current title", "DevOps Engineer")
    answers.save(state, "Current employer", "Xerago")
    nl = answers.for_country(answers.items(state), "Netherlands")
    pl = answers.for_country(answers.items(state), "Poland")
    assert saved_for("Salary expectations (EUR, gross per year)", nl) == "60000 EUR"
    assert saved_for("Expected salary", pl) == "18000 PLN"
    assert saved_for("Expected salary", answers.for_country(answers.items(state), "Ireland")) \
        is None  # the profile answer is used there
    assert saved_for("How many years of experience do you have with AWS?", nl) == "3"
    assert saved_for("Years of experience with Azure", nl) is None
    assert saved_for("Current job title", nl) == "DevOps Engineer"
    assert saved_for("Current employer name", nl) == "Xerago"


def test_the_same_question_for_two_countries_is_kept_twice_and_listed_with_the_country():
    state = FakeBotState()
    answers.save(state, "Expected salary", "60000 EUR", "Netherlands")
    answers.save(state, "Expected salary", "18000 PLN", "Poland")
    answers.save(state, "Expected salary", "65000 EUR", "Netherlands")  # replaces
    assert answers.listing(state).splitlines()[1:] == [
        "1. Expected salary (Poland) = 18000 PLN", "2. Expected salary (Netherlands) = 65000 EUR"]
    assert answers.pack_lines(state, "Poland")[2:] == ["- Expected salary (Poland) 18000 PLN"]
    assert answers.command(state, "Expected salary = Open").startswith("Saved:")  # any country
    assert len(answers.items(state)) == 3


def test_answer_bank_rows_keep_their_country():
    bank = FakeTable()
    bank.create({"Question": "Expected salary", "Answer": "55000", "Approved": True,
                 "Country": "Ireland"})
    bank.create({"Question": "Nationality", "Answer": "Indian", "Approved": True,
                 "Country": "Any"})
    assert form_review.bank_answers(bank) == [
        {"q": "Expected salary", "a": "55000", "country": "Ireland"},
        {"q": "Nationality", "a": "Indian"}]


def test_the_autofill_code_has_only_this_countrys_salary():
    state = FakeBotState()
    answers.save(state, "Expected salary", "60000 EUR", "Netherlands")
    answers.save(state, "Expected salary", "18000 PLN", "Poland")
    code = autofill.code(settings(), ConfigStore.from_values({}), state,
                         {"Company": "Acme", "Role": "SRE", "Country": "Poland"})
    assert autofill.decode(code)["answers"] == [["Expected salary", "18000 PLN"]]


def test_in_telegram():
    d = fake_desk(settings(), FAKE_TODAY, now=Clock())
    sent = [t for _, t in talk(d, "/answers start", "4").sent]
    assert "Starter question 1 of " in sent[0]
    assert sent[1].startswith("[LOCAL] Saved: How many years of professional experience = 4")
    assert d.answer_bank.created[0]["Source"] == "You"


def test_an_answer_again_updates_its_answer_bank_row_and_years_are_plain():
    """Phase 23 4-01 (8 Nov): /answer said "Replaced" but the Notion row kept the old text;
    "3+" was saved as a year count."""
    from jobengine.apply import answers
    from jobengine.bot_state import FakeBotState
    from jobengine.notion_repo import FakeTable

    state, bank = FakeBotState(), FakeTable()
    q = "Years of experience with AWS"
    answers.command(state, f"{q} = 3+ years", bank, NOW.date())
    said = answers.command(state, f"{q} = 4", bank, NOW.date())
    assert said.startswith(f"Replaced: {q} = 4")
    assert [(r["Question"], r["Answer"]) for r in bank.rows()] == [(q, "4")]
    assert answers.plain_years(q, "3+") == "3"
    assert answers.plain_years("Expected salary", "5000+") == "5000+"  # not a years question


def test_answer_with_a_country_replaces_the_starter_answer_of_that_country():
    """Phase 23 4-01: the Poland salary was a sentence and /answer could not replace it."""
    from jobengine.apply import answers
    from jobengine.bot_state import FakeBotState
    from jobengine.notion_repo import FakeTable

    state, bank = FakeBotState(), FakeTable()
    for name in ("Expected salary", "Salary expectations", "Desired salary"):
        answers.save(state, name, "visa level", "Poland")
    answers.save(state, "Expected salary", "60000 EUR", "Ireland")
    said = answers.command(state, "Expected salary (Poland) = 15000 PLN", bank, NOW.date())
    assert said.startswith("Replaced: Expected salary (Poland) = 15000 PLN")
    poland = [r for r in answers.items(state) if r.get("country") == "Poland"]
    assert sorted(r["q"] for r in poland) == ["Desired salary", "Expected salary",
                                              "Salary expectations"]
    assert {r["a"] for r in poland} == {"15000 PLN"}
    assert [r["a"] for r in answers.items(state) if r.get("country") == "Ireland"] == \
        ["60000 EUR"]
    assert bank.rows() == [{"Question": "Expected salary", "Country": "Poland",
                            "Answer": "15000 PLN", "Source": "You", "Approved": True,
                            "Last used": NOW.date(), "Times used": 0}]


def test_the_apply_pack_and_the_autofill_use_your_saved_salary():
    """Phase 23 4-04 (8 Nov): the pack said "Expected: Open, any range at or above the visa
    minimum" while your saved answer for Ireland was an amount."""
    from datetime import date

    from test_telegram_bot import settings

    from jobengine.apply import answers, autofill, pack
    from jobengine.bot_state import FakeBotState
    from jobengine.config_store import ConfigStore

    state = FakeBotState()
    answers.save(state, "Expected salary", "60000 EUR a year", "Ireland")
    assert answers.saved_salary(state, "Ireland") == "60000 EUR a year"
    assert answers.saved_salary(state, "Poland") is None
    s, config = settings(), ConfigStore.fake()
    values = {"Company": "Zinkworks", "Role": "DevOps Engineer", "Country": "Ireland"}
    text = pack.build(s, config, values, [], date(2026, 11, 8),
                      salary=answers.saved_salary(state, "Ireland"))
    assert "- Expected: 60000 EUR a year" in text
    data = autofill.decode(autofill.code(s, config, state, values))
    assert data["fields"]["expected_salary"] == "60000 EUR a year"
    poland = autofill.decode(autofill.code(s, config, state, {**values, "Country": "Poland"}))
    # APPLY-27 B: Poland has no visa minimum, so "at or above" it is no answer; you type yours
    assert "expected_salary" not in poland["fields"]
