import pytest

from jobengine.reference import Reference, canon_term, split_terms, term_keys

REF = Reference.fake()


@pytest.mark.parametrize(
    "term, kind, level",
    [
        ("Kubernetes", "skill", "Production"),
        ("kubernetes", "skill", "Production"),
        ("Terraform 1.5", "skill", "Production"),
        ("Prometheus", "skill", "Hands-on"),
        ("Amazon EKS", "term_map", None),
        ("GitHub Actions", "term_map", None),
    ],
)
def test_lookup_backed(term, kind, level):
    backing = REF.lookup(term)
    assert backing is not None
    assert (backing.kind, backing.level) == (kind, level)


@pytest.mark.parametrize("term", ["Go", "Rust", "Pulumi", "Nomad", "Consul", "Java", "Cobol", ""])
def test_lookup_not_backed(term):
    # Learning skills, Needs review rows, "(none)" rows and unknown terms never back a term.
    assert REF.lookup(term) is None


@pytest.mark.parametrize("term", ["Azure Cloud", "AWS cloud", "AWS Cloud Services",
                                  "Azure public cloud platform", "Microsoft Azure Cloud",
                                  "Google Cloud services"])
def test_cloud_after_a_providers_name_changes_nothing(term):
    """SCREEN-06 (10 Dec, Motorola Solutions): "Azure Cloud" was a gap, Azure is yours."""
    provider = next(p for p in ("azure", "aws", "gcp")
                    if p in term.lower().replace("google cloud", "gcp"))
    assert provider in term_keys(term)


@pytest.mark.parametrize("term", ["Azure networking", "AWS Lambda", "Cloud Foundry", "cloud",
                                  "AWS or Azure cloud", "Oracle Cloud", "Azure DevOps"])
def test_words_that_say_more_are_not_the_cloud(term):
    assert not {"azure", "aws", "gcp"} & set(term_keys(term))


def test_none_rows_are_known_gaps_and_never_owned():
    assert REF.is_known_gap("Consul") and REF.is_known_gap("java")
    owned = REF.owned_terms()
    assert {"kubernetes", "prometheus", "github actions", "kubernetes on aws"} <= owned
    assert not {"go", "rust", "nomad", "java", "pulumi"} & owned


def test_canonical_terms():
    assert canon_term("CI/CD") == canon_term("CI CD") == "ci cd"
    assert canon_term("Python 3.11") == "python"
    assert canon_term("EC2") == "ec2"
    assert split_terms("Go, Golang; GoLang ") == ["Go", "Golang", "GoLang"]


def test_company_lookup_uses_canonical_names():
    assert REF.company("Vistula Cloud Sp. z o.o.").tier_number == 2
    assert REF.company("Harbour Soft").name == "Harbour Soft (IE)"
    assert REF.company("Tulip Data").ind_sponsor == "Verified"
    assert REF.company("Unknown Corp") is None
    assert REF.company(None) is None


def test_combined_skill_names_back_their_parts():
    from jobengine.reference import Reference, Skill, skill_aliases

    assert skill_aliases("Kubernetes (AKS)") == ["Kubernetes", "AKS", "Kubernetes AKS"]
    assert skill_aliases("GCP Compute Engine / Cloud Storage") == [
        "GCP Compute Engine", "Cloud Storage", "Compute Engine"]
    assert skill_aliases("AWS EC2") == ["EC2"]
    assert skill_aliases("GCP Monitoring") == []  # never the bare word "Monitoring"
    ref = Reference(skills=[
        Skill("1", "Kubernetes (EKS)", "Hands-on"),
        Skill("2", "Kubernetes (kubeadm)", "Production"),
        Skill("3", "GCP Compute Engine / Cloud Storage", "Production"),
        Skill("4", "Kubernetes", "Learning"),
    ])
    assert ref.skill_level("Kubernetes") == "Learning"  # a full name always wins
    assert ref.lookup("GCP Compute Engine") is not None
    assert ref.lookup("Compute Engine") is not None
    assert ref.lookup("kubeadm").level == "Production"
    ref2 = Reference(skills=[Skill("1", "Kubernetes (EKS)", "Hands-on"),
                             Skill("2", "Kubernetes (kubeadm)", "Production")])
    assert ref2.lookup("Kubernetes").level == "Production"  # the higher level wins
    assert "kubernetes" in ref2.skill_terms()
