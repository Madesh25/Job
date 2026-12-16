"""F25-02 (3 Dec, DEV bot): the stored job details are fragments of the job page, and
Snowflake's "simplify our large-scale infrastructure" went into the Apply pack and the
thank-you mail as it was: "The role's focus on simplify our ...", "hearing about simplify
your ...". A bare verb now becomes "-ing"; a fragment that is a clause is left out. The pack
also shows your saved interview availability instead of the built-in "Any time"."""

from datetime import date

from jobengine.apply import answers, interview, pack
from jobengine.apply.phrase import as_phrase, first_phrase
from jobengine.bot_state import FakeBotState
from jobengine.config_store import ConfigStore
from jobengine.settings import load_settings

S = load_settings("local", {})
SNOWFLAKE = ["simplify our large-scale infrastructure",
             "protecting us from the cloud providers issues",
             "enabling Snowflake services to operate globally"]


def test_a_bare_verb_becomes_a_gerund():
    assert as_phrase("simplify our large-scale infrastructure") == (
        "simplifying our large-scale infrastructure")
    assert as_phrase("Build the CI platform") == "building the CI platform"
    assert as_phrase("run Kubernetes at scale") == "running Kubernetes at scale"
    assert as_phrase("manage the AWS estate.") == "managing the AWS estate"
    assert as_phrase("to automate releases") == "automating releases"


def test_phrases_and_gerunds_stay_and_clauses_go():
    assert as_phrase(SNOWFLAKE[1]) == SNOWFLAKE[1]
    assert as_phrase("Kubernetes on AWS") == "Kubernetes on AWS"
    assert as_phrase("you will own the platform") is None
    assert as_phrase("We are moving to EKS") is None
    assert as_phrase("  ") is None and as_phrase(None) is None
    assert first_phrase(["you will join us", SNOWFLAKE[0]]) == (
        "simplifying our large-scale infrastructure")


def test_why_line_reads_right():
    line = pack.why_line(S, ConfigStore.from_values({}), SNOWFLAKE)
    assert "simplifying our large-scale infrastructure" in line
    assert "on simplify " not in line


def test_thanks_mail_reads_right():
    text = interview.thanks_text("{greeting}\n{detail}Thanks, {name}", first="Ana",
                                 company="Snowflake", role="Platform Infrastructure Engineer",
                                 detail=SNOWFLAKE[0], name="M")
    assert "I especially enjoyed hearing about simplifying your large-scale infrastructure." in text
    none = interview.thanks_text("{greeting}\n{detail}Thanks, {name}", first=None,
                                 company="X", role="", detail="we are hiring", name="M")
    assert "hearing about" not in none


def test_pack_uses_your_saved_interview_availability():
    state = FakeBotState()
    answers.save(state, "Interview availability", "Weekdays 09:00 to 17:00 CET")
    saved = answers.saved_interviews(state, "Poland")
    assert saved == "Weekdays 09:00 to 17:00 CET"
    values = {"Company": "Snowflake", "Role": "Platform Infrastructure Engineer",
              "Country": "Poland", "URL": "https://example.com/job"}
    text = pack.build(S, ConfigStore.from_values({}), values, SNOWFLAKE, date(2026, 12, 3),
                      interviews=saved)
    assert "- Interview availability: Weekdays 09:00 to 17:00 CET" in text
    assert answers.saved_interviews(FakeBotState(), "Poland") is None
