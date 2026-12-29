"""RESUME-12 (21 Dec 18:24 IST, Volta resume build): "Not in your skills" listed "TCP/IP
networking, high-throughput, multi-region production services"; only the first is a skill."""

from jobengine.reference import Reference
from jobengine.resume.builder import unowned_gaps
from jobengine.screen.models import clean_gaps


def test_the_volta_list_keeps_only_the_skill():
    reported = ["TCP/IP networking", "high-throughput, multi-region production services"]
    assert unowned_gaps(reported, Reference.fake()) == ["TCP/IP networking"]


def test_named_tools_and_real_skills_stay():
    assert clean_gaps(["GPU orchestration, Slurm"]) == ["GPU orchestration", "Slurm"]
    assert clean_gaps(["AWS services", "cloud-native", "microservices"]) == [
        "AWS services", "cloud-native", "microservices"]


def test_adjectives_alone_and_plain_service_phrases_go():
    assert clean_gaps(["fault-tolerant", "scalable", "low-latency", "production workloads",
                       "Kafka"]) == ["Kafka"]
