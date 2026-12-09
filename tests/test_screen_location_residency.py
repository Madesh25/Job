"""SCREEN-02 (9 Dec, final test): Air Apps (row Amsterdam, description "fully onsite
position, based at our office in Lisbon") was Apply low with "Sponsorship stated" from a
relocation line; Schuberg Philis ("not able to consider candidates who are not living and
working in the Netherlands") was Apply low; Dot Collective's remote Skip had reason "Other"
and kept its old Gaps."""

from jobengine.screen.extract import _sponsorship
from jobengine.screen.gates import pre_gate
from jobengine.screen.models import JobRow, Quoted, ScreenResult
from jobengine.screen.runner import plan_props
from jobengine.sweep import fit

AIR_APPS = ("Air Apps is a family-owned company. This is a fully onsite position, based at "
            "our office in Lisbon, Portugal. We are open to support with relocation. "
            "Requirements: 3+ years with Kubernetes and Terraform.")
SCHUBERG = ("We are looking for an AWS Platform Engineer. Unfortunately, we are not able to "
            "consider candidates who are not living and working in the Netherlands. At this "
            "moment we are not providing relocation sponsorships.")


def row(**kw):
    base = dict(page_id="p1", company="Air Apps", role="DevOps Engineer",
                country="Netherlands", city="Amsterdam")
    base.update(kw)
    return JobRow(**base)


def test_an_onsite_job_in_another_country_is_skipped_for_location():
    hit = pre_gate(row(), None, jd=AIR_APPS)
    assert hit is not None and (hit.gate, hit.reason) == (2, "Location")
    assert "Portugal" in hit.detail


def test_a_job_that_also_names_your_city_is_kept():
    text = AIR_APPS.replace("Lisbon, Portugal", "Lisbon or Amsterdam")
    assert pre_gate(row(), None, jd=text) is None
    # headquarters abroad, the role in your country
    assert fit.onsite_abroad("Our headquarters are in Lisbon. This onsite role is in "
                             "the Netherlands.", "Netherlands") is None
    # no on-site words: the description only names where the company sits
    assert fit.onsite_abroad("We have offices in Berlin and London.", "Netherlands") is None
    # hybrid at an office abroad is still abroad
    assert fit.onsite_abroad("Hybrid, 2 days at our office in Lisbon", "Netherlands") == \
        "Portugal"


def test_residents_only_is_no_sponsorship():
    hit = pre_gate(row(company="Schuberg Philis", city="Schiphol"), None, jd=SCHUBERG)
    assert hit is not None and (hit.gate, hit.reason) == (7, "No sponsorship")
    for text in ("We only consider candidates currently living in Ireland.",
                 "Applicants must already reside in Poland.",
                 "We are not offering relocation support for this role."):
        assert fit.no_sponsorship(text), text
    assert not fit.no_sponsorship("You will live in a great city with a relocation package.")


def test_relocation_is_not_sponsorship():
    stated = _sponsorship(Quoted(value="stated_yes",
                                 quote="open to support with relocation sponsorship"), [])
    assert stated.value == "not_mentioned"
    visa = _sponsorship(Quoted(value="stated_yes",
                               quote="we sponsor the highly skilled migrant visa"), [])
    assert visa.value == "stated_yes"


def test_a_remote_skip_names_its_reason():
    assert fit.skip_reason(fit.FULLY_REMOTE) == "Fully remote"
    assert fit.skip_reason(fit.LOCATION) == "Location"
    assert fit.skip_reason("German required") == "Other"


def test_a_skip_without_gaps_clears_the_old_gaps():
    old = row(gaps="Kubernetes certifications; Go")
    skip = ScreenResult(page_id="p1", verdict="Skip", skip_reason="Fully remote")
    assert plan_props(skip, old)["Gaps"] == ""
    assert "Gaps" not in plan_props(skip, row())
