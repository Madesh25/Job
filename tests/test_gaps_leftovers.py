"""F27-09 (7 Dec, retest of F27-05): /gaps still showed "Kubernetes and CI/CD" and "Apache
Kafka and SQL/Oracle" as one name each, "automation" in lowercase among the skills you have,
and "Azure Kubernetes Service" as a CKA gap while AKS is yours."""

from types import SimpleNamespace

from jobengine.screen.desk import owned_gap, shown_gap
from jobengine.screen.models import clean_gaps, requirement_skills


class Ref:
    """Your skills: AKS and automation."""

    def lookup(self, term):
        return (SimpleNamespace(kind="skill", name=term) if term in ("AKS", "automation")
                else None)


def test_two_tool_names_joined_by_and_are_two_skills():
    assert clean_gaps(["Kubernetes and CI/CD", "Apache Kafka and SQL/Oracle"]) == [
        "Kubernetes", "CI/CD", "Apache Kafka", "SQL/Oracle"]
    assert clean_gaps(["Experience supporting compliance and audit"]) == [
        "compliance and audit"]
    # a card's Why line keeps the pair as written
    assert requirement_skills("Kubernetes and CI/CD") == ["Kubernetes and CI/CD"]


def test_azure_kubernetes_service_is_aks():
    assert owned_gap(Ref(), "Azure Kubernetes Service")
    assert not owned_gap(Ref(), "Google Kubernetes Engine")


def test_a_skill_you_have_is_named_with_a_capital():
    assert shown_gap("automation", Ref()) == "Automation"
