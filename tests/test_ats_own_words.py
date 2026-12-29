"""ATS-06 (14 Dec, resume test): Just Eat Takeaway's preview called "cluster operations, dns,
root cause analysis" tools you do not have, although your Term Map backs them with your own
work; they only wait for your "Use the job's word" tick. They are named apart now."""

from jobengine.apply import cover
from jobengine.reference import Reference, Skill, TermRow, tool_name


def row(key, terms, notes="", ticked=False, status="Active", says="your own work"):
    return TermRow(row_id=key, jd_terms=terms, truthful_equivalent=says, status=status,
                   notes=notes, use_job_words=ticked)


REF = Reference(skills=[Skill("1", "Kubernetes", "Production", category="Containers")], term_map=[
    row("net", ("Cloud networking", "VPC design", "DNS", "load balancing")),
    row("ops", ("Kubernetes troubleshooting", "cluster operations")),
    row("rca", ("Incident management", "root cause analysis", "RCA"), "Real basis: on-call."),
    row("go", ("Go", "Golang"), "Never claim Go itself."),
    row("mon", ("Datadog", "Splunk", "New Relic")),
    row("cfg", ("Configuration tooling", "Chef", "Puppet")),
    row("db", ("DB2", "Sybase", "other RDBMS")),
    row("cut", ("Blue/green", "canary deployments"), "NEVER claim blue/green or canary."),
    row("ha", ("High availability",), ticked=True),
    row("mesh", ("Service mesh",), says="(none)", status="Needs review"),
])
JOB = ["kubernetes", "cluster operations", "datadog", "dns", "go", "root cause analysis",
       "vault"]
RESUME = "Kubernetes, EKS, Helm"


def test_only_words_for_your_own_work_are_offered():
    assert REF.unticked_words(JOB) == ["cluster operations", "dns", "root cause analysis"]
    # A tick would claim a product you do not have, or what the Notes forbid.
    assert REF.unticked_words(["golang", "splunk", "configuration tooling", "sybase",
                               "blue green", "canary deployments", "service mesh"]) == []
    assert REF.unticked_words(["high availability", "kubernetes"]) == []  # yours already


def test_the_line_names_them_apart():
    line = cover.ats_line(JOB, RESUME, yours=["Kubernetes"],
                          unticked=REF.unticked_words(JOB))
    assert "names 1 of the 7" in line and "(14%)" in line  # the count stays the same
    assert "tools you do not have (Datadog, Go, Vault), never added" in line
    assert ("3 are words for work you do (cluster operations, DNS, root cause analysis): if "
            'true, tick "Use the job\'s word" in the Term Map, then Rebuild.') in line


def test_only_such_words_left():
    line = cover.ats_line(["kubernetes", "dns"], RESUME, yours=["Kubernetes"], unticked=["dns"])
    assert "tools you do not have" not in line
    assert "; 1 is a word for work you do (DNS): if true" in line


def test_enough_is_said_without_them():
    assert cover.ats_line(["kubernetes"], RESUME, unticked=[]).endswith("(100%).")
    without = cover.ats_line(JOB, RESUME, yours=["Kubernetes"])
    assert "words for work" not in without and "cluster operations" in without


def test_dns_in_capitals():
    assert tool_name("dns") == "DNS"
