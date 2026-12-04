"""P12 / F25-24 (4 Dec): the approved cold mail templates said "is hiring a Azure DevOps
Engineer" and "ABN AMRO International Services B.V. is hiring". The fill step picks "a" or
"an" by the role's first sound and uses the short company name; the template words stay."""

import pytest

from jobengine.mail.fill import article, fill_text, fix_articles


@pytest.mark.parametrize("role, word", [
    ("Azure DevOps Engineer", "an"), ("Integration Systems Engineer", "an"),
    ("Platform Engineer", "a"), ("SRE", "an"), ("DevOps Engineer", "a"),
    ("Unix Administrator", "a"), ("Embedded Engineer", "an"), ("MLOps Engineer", "a"),
    ("UX Engineer", "a"), ("Infrastructure Engineer", "an"),
])
def test_article(role, word):
    assert article(role) == word


def test_only_the_word_before_the_role_changes():
    values = {"role": "Azure DevOps Engineer", "company": "ABN AMRO"}
    text = fill_text("{company} is hiring a {role}. A {role} like me is a good fit.", values)
    assert fix_articles(text, values) == (
        "ABN AMRO is hiring an Azure DevOps Engineer. An Azure DevOps Engineer like me is a "
        "good fit.")
    platform = {"role": "Platform Engineer"}
    assert fix_articles("hiring an Platform Engineer", platform) == "hiring a Platform Engineer"


def test_the_short_company_name_goes_into_mails():

    from jobengine.config_store import ConfigStore
    from jobengine.mail.fill import job_from_values, placeholder_values

    job = job_from_values("p", {"Company": "ABN AMRO International Services B.V.",
                                "Role": "Azure DevOps Engineer", "Country": "Netherlands",
                                "City": "Amsterdam", "URL": "https://x.example/1"}, [])
    values = placeholder_values(job, "Anna Example", ConfigStore.from_values({}), None)
    assert values["company"] == "ABN AMRO"
