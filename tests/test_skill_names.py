"""F26-09 (7 Dec, Full test 1 D-10, F-03, F-04, B-08): /keywords said "Go / Golang: you have
it" while the MongoDB resume listed "Golang (modern programming language requirement; ...)"
under "Not in your skills"; tools came out in lowercase (gcp, python, aws) and /thanks wrote
"kubernetes Operators"."""

from dataclasses import dataclass

from jobengine.apply.interview import their_words
from jobengine.reference import tool_name, tool_names
from jobengine.resume.builder import unowned_gaps


@dataclass
class Backing:
    kind: str
    name: str


class Ref:
    """Your Skills Inventory has Go."""

    def lookup(self, term):
        return Backing("skill", "Go") if term.strip().lower() in ("go", "golang") else None


def test_tools_have_their_proper_names_and_go_is_one():
    assert tool_names(["gcp", "python", "aws", "kubernetes"]) == [
        "GCP", "Python", "AWS", "Kubernetes"]
    assert tool_names(["go", "golang"], Ref()) == ["Go"]
    assert tool_name("argo cd") == "Argo CD"
    assert tool_name("some new tool") == "some new tool"


def test_a_gap_you_have_is_not_reported_and_the_ai_comment_goes():
    gaps = ["Golang (modern programming language requirement; candidate has Python and Bash)",
            "Kafka (event streaming; not in the resume)"]
    assert unowned_gaps(gaps, Ref()) == ["Kafka"]


def test_thanks_keeps_a_tools_capital_letter():
    assert their_words("Kubernetes Operators for MongoDB") == "Kubernetes Operators for MongoDB"
    assert their_words("Secure the cloud platforms") == "secure the cloud platforms"
