"""P10 / F25-22 (4 Dec, EY): the cover letter read as AI-written ("I am writing to express
my interest in", "aligns with", "I am drawn to", "Additionally", "enterprise-grade"), and the
Apply pack said "The role's focus on building and maintain ...". The prompt asks for your
voice; what slips through is said plainly; joined verbs take the -ing form."""

from jobengine.apply import cover
from jobengine.apply.phrase import as_phrase

STOCK = ("Dear Hiring Team,\n\nI am writing to express my interest in the Azure DevOps "
         "Engineer role at EY. EY's commitment to secure Azure environments aligns with my "
         "focus. I am drawn to the opportunity to contribute to enterprise-grade deployments."
         "\n\nAdditionally, I am proficient in Terraform.\n\nKind regards,\nMadeshwaran")


def test_the_prompt_bans_stock_phrases():
    for phrase in ("express my interest", "aligns with", "I am drawn to", "Additionally",
                   "proficient in", "enterprise-grade"):
        assert phrase in cover.SYSTEM_PROMPT


def test_stock_phrases_are_said_plainly():
    text = cover._clean(STOCK)
    for phrase in ("express my interest", "aligns with", "drawn to", "Additionally",
                   "proficient in", "enterprise-grade"):
        assert phrase.lower() not in text.lower()
    assert "I am applying for the Azure DevOps Engineer role at EY." in text
    assert "I am experienced with Terraform." in text


def test_joined_verbs_take_the_ing_form():
    assert as_phrase("building and maintain Azure DevOps YAML CI/CD pipelines") == (
        "building and maintaining Azure DevOps YAML CI/CD pipelines")
    assert as_phrase("design or build platforms") == "designing or building platforms"
    assert as_phrase("monitoring and alerting") == "monitoring and alerting"
