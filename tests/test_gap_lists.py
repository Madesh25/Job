"""F26-10 (7 Dec, Full test 1 B-08, F-03): the resume's "Not in your skills" and /prep's Gaps
kept the AI's comments ("Golang (modern programming language requirement, candidate has Python
and Bash)") and listed lines every job asks for: "Experience working with systems in
production", "Strong command line experience", "Experience in a modern programming language"."""

from test_telegram_bot import desk, talk  # noqa: F401  (desk is a fixture)

from jobengine.resume.builder import unowned_gaps
from jobengine.screen.models import clean_gaps, requirement_skills, split_gaps

GAPS = ["MongoDB (document database; not in the resume)",
        "Experience working with systems in production",
        "Strong command line experience",
        "Experience in a modern programming language",
        "Golang (modern programming language requirement, candidate has Python and Bash)"]


class Ref:
    def lookup(self, term):
        return None


def test_a_line_every_job_asks_for_names_no_skill():
    for line in [*GAPS[1:4], "Production environments", "Any scripting language"]:
        assert requirement_skills(line) == [], line
    assert requirement_skills("Linux command line") == ["Linux command line"]
    assert clean_gaps(GAPS) == ["MongoDB", "Golang"]


def test_a_semicolon_in_the_ais_comment_does_not_split_the_gap():
    assert split_gaps("MongoDB (document database; not in the resume); Kafka") == [
        "MongoDB (document database; not in the resume)", "Kafka"]


def test_the_resume_lists_skill_names_only():
    assert unowned_gaps(GAPS, Ref()) == ["MongoDB", "Golang"]


def test_prep_gaps_are_skill_names(desk):  # noqa: F811
    desk.repo.rows["pl-clean"]["Gaps"] = "; ".join(GAPS)
    text = talk(desk, "/prep pl-clean").sent[0][1]
    gaps = next(line for line in text.splitlines() if line.startswith("Gaps to answer"))
    assert gaps == "Gaps to answer honestly: MongoDB, Golang"
