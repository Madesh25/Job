"""ATS-08 (14 Dec, Nord Security): "New surroundings spark new thinking" counted as Apache Spark,
a tool you do not have: 17 of 22 (77%) instead of 17 of 21 (81%)."""

import pytest

from jobengine.reference import Reference
from jobengine.sweep.rank import Ranker


def missing(text):
    return set(Ranker(Reference([], [], [])).match_text(text)[1])


@pytest.mark.parametrize("text", [
    "New surroundings spark new thinking. When you need a reset, switch location.",
    "You react quickly to incidents.", "We start in spring.", "No rust on our processes.",
    "Our chef cooks lunch every day.", "A project that runs off the rails.",
])
def test_everyday_words_are_not_tools(text):
    assert not missing(text) & {"spark", "react", "spring", "rust", "chef", "rails"}


@pytest.mark.parametrize("text, tool", [
    ("Experience with Spark and Hadoop", "spark"), ("kafka, spark, airflow", "spark"),
    ("Apache Spark", "spark"), ("React or Angular", "react"), ("Java/spring", "spring"),
    ("Spring Boot services", "spring boot"), ("Puppet, Chef or Ansible", "chef"),
    ("Go, Rust and Python", "rust"),
])
def test_the_tools_still_count(text, tool):
    assert tool in missing(text)


@pytest.mark.parametrize("text, tool", [
    ("experience with java and spring boot", "spring boot"),
    ("we build with ruby on rails", "rails"), ("knowledge of react and typescript", "react"),
    ("puppet or chef for configuration", "puppet"), ("puppet or chef for configuration", "chef"),
    ("hands-on experience with react", "react"), ("spark streaming pipelines", "spark"),
])
def test_small_tool_names_in_a_sentence_still_count(text, tool):
    """Review of ATS-08: lowercase tool names in a sentence were lost ("java and boot")."""
    assert tool in missing(text)


def test_go_stays_a_verb_next_to_and():
    assert "go" not in missing("go and see the office")
