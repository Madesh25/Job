"""APPLY-14 (21 Dec 18:45 IST, Mistral on Ashby): "What is your gender identity?" with Man,
Woman, Non - Binary, I prefer not to answer: your answer "Male" found no option."""

import pytest

from jobengine.apply import form_bot
from jobengine.apply.form_bot import Field

MISTRAL = ["Man", "Woman", "Non - Binary", "I prefer not to answer"]


@pytest.mark.parametrize("answer,want", [("Male", "Man"), ("Female", "Woman"),
                                         ("Non-binary", "Non - Binary")])
def test_your_gender_finds_the_lists_word(answer, want):
    field = Field("g", "radio", "What is your gender identity?", options=MISTRAL)
    got = form_bot.plan([field], {"gender": answer}, [])[0]
    assert (got.value, got.note) == (want, "")


def test_a_list_with_the_same_word_is_unchanged():
    field = Field("g", "select", "Gender", options=["Male", "Female", "Decline to self identify"])
    assert form_bot.plan([field], {"gender": "Male"}, [])[0].value == "Male"


def test_gender_words_only_on_a_gender_question():
    assert form_bot.alternatives("Your title", "Male") == []
