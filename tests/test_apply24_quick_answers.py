"""APPLY-24 (29 Dec, your ask): one word in Telegram gives one form answer to copy."""

import logging

import pytest
from test_telegram_bot import CHAT_ID, Clock, FakeTelegram, settings, update

from jobengine import telegram_bot as tb
from jobengine.apply import answers, quick
from jobengine.apply.form_bot import Field, plan
from jobengine.screen import desk as desk_module
from jobengine.screen.desk import fake_desk
from jobengine.sweep.fakes import FAKE_TODAY


def bot(env="dev"):
    s = settings(env)
    d = fake_desk(s, FAKE_TODAY, now=Clock())
    fake = FakeTelegram()
    client = tb.TelegramClient(fake)

    def say(text, **message):
        before = len(fake.calls)
        note = update(1, text)
        note["message"].update(message)
        tb.handle_one(client, s, note, None, d)
        return [p for m, p in fake.calls[before:] if m == "sendMessage"]

    def tap(data):
        before = len(fake.calls)
        tb.handle_one(client, s, {"update_id": 2, "callback_query": {
            "id": "1", "from": {"id": int(CHAT_ID)}, "data": data}}, None, d)
        return [p for m, p in fake.calls[before:] if m == "sendMessage"]

    return d, say, tap


def copies(payload):
    rows = (payload.get("reply_markup") or {}).get("inline_keyboard") or []
    return [b["copy_text"]["text"] for r in rows for b in r if "copy_text" in b]


# ------------------------------------------------------------------ one word, one value

@pytest.mark.parametrize("text", ["address", "Address", "/address", " ADDRESS? "])
def test_the_message_holds_only_the_value_and_one_tap_copies_it(text):
    d, say, _tap = bot()
    answers.save(d.state, "Address", "7 Dune Street, Arrakeen")
    [sent] = say(text)
    assert sent["text"] == "7 Dune Street, Arrakeen"  # no [DEV] label: pasted as it is
    assert copies(sent) == ["7 Dune Street, Arrakeen"]


@pytest.mark.parametrize("text, value", [
    ("phone", "+1 555 010 0000"), ("email", "alex@example.com"), ("city", "Chennai, India"),
    ("github", "https://github.com/alex-example"), ("english", "C1")])
def test_your_profile_and_apply_pack_answer(text, value):
    _d, say, _tap = bot()
    [sent] = say(text)
    assert sent["text"].startswith(value)


def test_a_long_answer_is_a_code_block():
    d, say, _tap = bot()
    long = "Zażółć gęślą jaźń 🚀 " * 20
    answers.save(d.state, "Notice period", long)
    [sent] = say("notice")
    assert sent["entities"] == [{"type": "pre", "offset": 0,
                                 "length": len(sent["text"].encode("utf-16-le")) // 2}]
    assert "reply_markup" not in sent


def test_it_is_the_answer_the_form_bot_gives():
    d, _say, _tap = bot()
    answers.save(d.state, "Notice period", "2 months")
    source = d._quick_source({})
    [form] = plan([Field("0", "text", "Notice period")], source.profile, source.saved)
    assert quick.answer("notice", source)[0].text == form.value == "2 months"


def test_a_word_without_an_answer_says_how_to_save_it():
    _d, say, _tap = bot()
    [sent] = say("zip")
    assert "no saved answer for \"Postal code\"" in sent["text"]
    assert "/answer Postal code = <your answer>" in sent["text"]


# --------------------------------------------------------------------------- the country

def salaries(d):
    config = d.deps.config()
    real = config.get
    config.get = lambda key, *a: {"apply.salary.poland": "PLN 12000 a month",
                                  "apply.salary.ireland": "EUR 60000 a year",
                                  "apply.salary.netherlands": "EUR 72000 a year"}.get(
        key) or real(key, *a)
    d.deps.config = lambda: config


def test_salary_asks_for_the_country_and_offers_the_forms_sites_ask_for():
    d, say, tap = bot()
    salaries(d)
    [question] = say("salary")
    keys = question["reply_markup"]["inline_keyboard"][0]
    assert [k["text"] for k in keys] == ["Poland", "Netherlands", "Ireland"]
    [sent] = tap(keys[2]["callback_data"])
    assert sent["text"] == "EUR 60,000 a year"
    assert copies(sent) == ["EUR 60,000 a year", "60000", "EUR 5,000 a month", "5000"]


@pytest.mark.parametrize("text", ["salary poland", "/salary Poland", "Salary in Poland",
                                  "salary pl"])
def test_the_country_in_the_message_skips_the_question(text):
    d, say, _tap = bot()
    salaries(d)
    [sent] = say(text)
    assert sent["text"] == "PLN 12,000 a month"


def test_the_job_open_in_the_review_comes_first():
    d, say, _tap = bot()
    salaries(d)
    page_id = next(p for p, r in d.repo.rows.items() if r.get("Country") == "Poland")
    d.repo.rows[page_id].update({"Company": "Arrakis Labs",
                                 "Salary": "18 000 - 22 000 PLN per month"})
    d.card(desk_module.job_row(page_id, d.repo.get_values(page_id)), 0, 1)
    title, value, question = say("salary")
    assert "Arrakis Labs (Poland), the job open in the review" in title["text"]
    assert value["text"] == "PLN 20,000 a month"
    assert "which other country?" in question["text"]


def test_visa_gives_the_permit_line_and_the_sponsorship_answer():
    _d, say, _tap = bot()
    sent = say("visa netherlands")
    assert [s["text"] for s in sent[:2]] == ["Yes", "No"]
    label = sent[0]["reply_markup"]["inline_keyboard"][0][0]["text"]
    assert "Need sponsorship: Yes" in label
    assert "Highly Skilled Migrant" in sent[2]["text"]


# ------------------------------------------------------------- /copy and other free words

def test_copy_shows_every_word_as_a_button():
    d, say, tap = bot()
    [sent] = say("/copy")
    keys = [b for row in sent["reply_markup"]["inline_keyboard"] for b in row]
    assert len(keys) == len(quick.WORDS) and all(len(b["callback_data"]) <= 64 for b in keys)
    assert max(len(row) for row in sent["reply_markup"]["inline_keyboard"]) == 2
    [value] = tap("qa:phone")
    assert value["text"] == "+1 555 010 0000"
    assert "copy" in {c["command"] for c in tb.bot_commands()}


def test_other_words_are_looked_up_in_your_saved_answers():
    d, say, tap = bot()
    answers.save(d.state, "Do you have a driving licence?", "No")
    [sent] = say("driving licence")
    assert sent["text"] == "No"
    answers.save(d.state, "Years of Terraform?", "3 years")
    answers.save(d.state, "Years of Ansible?", "2 years")
    [several] = say("years")
    keys = [b for row in several["reply_markup"]["inline_keyboard"] for b in row]
    assert [k["text"] for k in keys] == ["Years of Terraform?", "Years of Ansible?"]
    [one] = tap(keys[1]["callback_data"])
    assert one["text"] == "2 years"
    [unknown] = say("sandworm riding")
    assert "/answer <question> = <your answer> saves a new one" in unknown["text"]


# ------------------------------------------------------------------- nothing is disturbed

def test_an_open_paste_keeps_its_text_and_gets_the_other_messages():
    d, say, _tap = bot()
    answers.save(d.state, "Address", "7 Dune Street")
    page_id = next(iter(d.repo.rows))
    d.captures.start("https://jobs.dune.example/1", d.now(), page_id)
    say("You run Kubernetes for us.")
    before = d.captures.get()
    [sent] = say("address")
    assert sent["text"] == "7 Dune Street"
    assert d.captures.get() == before
    say("Docker and Helm")  # a short line of the advert is no quick word
    assert d.captures.get().chars > before.chars


def test_a_starter_question_gets_its_answer():
    d, say, _tap = bot()
    say("/answers start")
    [sent] = say("english")
    assert "Saved:" in sent["text"]
    [value] = say("/phone")  # with a slash it is always the quick answer
    assert value["text"] == "+1 555 010 0000"


@pytest.mark.parametrize("text", ["What is my address in this form?", "address: 7 Dune Street",
                                  "address\nphone", "salary poland and ireland"])
def test_a_longer_message_is_not_a_quick_word(text):
    assert quick.asked(text) is None


# ------------------------------------------------------------------------- never in a log

def test_no_value_is_in_a_log_or_the_run_log(caplog):
    d, say, tap = bot()
    caplog.set_level(logging.DEBUG)
    answers.save(d.state, "Address", "7 Dune Street")
    salaries(d)
    [sent] = say("address")
    say("salary ireland")
    tap("qa:phone")
    rows = str(getattr(d.run_log_table, "created", ""))
    for value in ("Dune Street", "60,000", "555 010"):
        assert value not in caplog.text and value not in rows
    # "wrong" under a value saves the report, never the value
    said = []
    d.report_problem = lambda words, message: said.append(message) or "saved"
    say("wrong: old address", reply_to_message={"text": sent["text"], "message_id": 5,
                                                "reply_markup": sent["reply_markup"]})
    assert said and "Dune Street" not in str(said)


def test_only_your_own_chat_gets_an_answer():
    s = settings("dev")
    d = fake_desk(s, FAKE_TODAY, now=Clock())
    assert tb.desk_replies(update(1, "phone", chat_id="999"), s, d) is None
