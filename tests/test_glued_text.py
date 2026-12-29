"""JD-03 (14 Dec, resume test): Reperio's site gives search engines its advert without any space
between the list items, so "Apache AirflowBackground in a startup" hid Airflow, a skill of
yours, from the resume, the ATS check and the skill match."""

import json

from jobengine import textblocks
from jobengine.screen.runner import description
from jobengine.sweep.fulltext import extract
from jobengine.sweep.normalize import canon

GLUED = ("Platform EngineerDublin (Hybrid)Our client is a fast-growing fintech and they're "
         "looking for a Platform Engineer.What you'll be doingBuilding infrastructure on AWS "
         "(EKS, EC2, S3)Managing workloads using Helm and GitOps with ArgoCDWriting reusable "
         "code with Terraform or PulumiDesigning CI/CD pipelines in GitHub Actions or GitLab "
         "CIImproving observability with Prometheus and GrafanaEmbedding security best "
         "practicesSolid scripting skills in PythonA track record of owning systemsExposure to "
         "data platforms like Snowflake or Apache AirflowBackground in a startup")


def named(term, text):
    return f" {canon(term)} " in f" {canon(text)} "


def test_the_tools_at_the_joints_are_found():
    assert not any(named(t, GLUED) for t in ("Airflow", "Pulumi", "Grafana"))
    text = textblocks.unglue(GLUED)
    assert all(named(t, text) for t in (
        "Airflow", "Pulumi", "Grafana", "ArgoCD", "GitOps", "GitHub Actions", "GitLab", "Helm"))
    assert {"Background in a startup", "A track record of owning systems"} <= set(
        text.splitlines())
    assert text.replace("\n", "").replace(" ", "") == GLUED.replace(" ", "")  # nothing lost
    assert textblocks.unglue(text) == text


def test_the_page_and_a_saved_description_are_read_apart():
    page = ('<html><script type="application/ld+json">' + json.dumps(
        {"@type": "JobPosting", "description": GLUED * 1 + " " + "More about the job. " * 60})
        + "</script></html>")
    assert named("Airflow", extract(page))
    body, _kind = description(["Description source: company site", GLUED, "Screening (V16)"])
    assert named("Airflow", body)
    assert named("Airflow", textblocks.tidy(GLUED))


def test_a_text_that_is_fine_stays_as_it_is():
    fine = ("We use GitHub, GitLab, PowerShell, CloudFormation, OpenShift, JavaScript, "
            "ServiceNow and DevSecOps.\nAcmeCloud is our product. Join AcmeCloud!\n"
            "Read https://example.com/AbcDefGhiJklMnoPqrStu and BrandName, OtherBrand.")
    assert textblocks.unglue(fine) == fine
    assert textblocks.tidy(fine) == fine


def test_an_advert_full_of_product_names_is_not_glued():
    names = ("We use NetApp, SolarWinds, BitBucket, DataBricks, KeyCloak, WebLogic, MongoDB, "
             "AcmeTool, OtherThing, ThirdName, FourthName and FifthName on an iPhone.")
    assert textblocks.unglue(names) == names


def test_names_stay_whole_in_a_glued_text():
    text = textblocks.unglue(GLUED + "AcmeCloud GmbHWe like AcmeCloud and AcmeCloud likes you.")
    assert "AcmeCloud likes you" in text and "Acme\nCloud" not in text
    assert "Git\n" not in text and "Dev\n" not in text
