"""SMALL-01 (14 Dec): the /pending card of EY, Cloud Security Engineer said "strong on ...
PowerShell, Bash, Python", but you do not have PowerShell: the job asks for one of them and
you match through Bash. The line names only what you have when the job lets you choose."""

from jobengine.screen.desk import strong_names


def test_a_list_to_choose_from_shows_only_your_skill():
    assert strong_names("Scripting in PowerShell, Bash, Python", "Bash") == "Bash"
    assert strong_names("AWS or Azure", "Microsoft Azure") == "Azure"
    assert strong_names("Python, Go or Java", "Python (3 years)") == "Python"


def test_a_list_the_job_wants_whole_stays_whole():
    assert strong_names("AWS, Terraform and Kubernetes", "AWS") == \
        "AWS, Terraform and Kubernetes"


def test_one_skill_or_no_match_stays_as_before():
    assert strong_names("Experience with Terraform", "Terraform") == "Terraform"
    assert strong_names("PowerShell, Bash", "none") == "PowerShell, Bash"
