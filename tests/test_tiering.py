from datetime import date

from jobengine.reference import Reference
from jobengine.screen import visa
from jobengine.screen.models import Extraction, JobRow, Quoted, Requirement
from jobengine.screen.tiering import (
    build_matrix,
    contract_type,
    days_old,
    employer_size,
    fresh,
    gap_count,
    permanent_contract,
    rank_key,
    tier,
)

REF = Reference.fake()
TODAY = date(2026, 10, 1)


def req(text, *terms, kind="tool"):
    return Requirement(text=text, terms=list(terms), kind=kind, quote="q")


def row(**kw):
    base = dict(page_id="p1", company="Vistula Cloud", role="DevOps Engineer", country="Poland")
    base.update(kw)
    return JobRow(**base)


UOP = [Quoted(value="UoP", quote="q")]


def ext(gaps=0, **kw):
    nice = [req(f"Gap {i}", "Cobol", kind="other") for i in range(gaps)]
    # AI-MIX-08: "Kubernetes operators" is a gap now (running clusters is not building
    # Operators), so the second backed requirement is plain Kubernetes work.
    base = dict(mandatory_requirements=[req("Kubernetes", "Kubernetes"),
                                        req("Kubernetes in production", "Kubernetes")],
                nice_to_have=nice,
                contract_types=UOP)
    base.update(kw)
    return Extraction(**base)


def run(r=None, e=None, flags=(), kind="full"):
    r, e = r or row(), e or ext()
    return tier(r, e, REF, build_matrix(e, REF), list(flags), kind)


def test_matrix_strengths():
    e = Extraction(
        mandatory_requirements=[req("Kubernetes", "Kubernetes"), req("Prometheus", "Prometheus"),
                                req("EKS", "Amazon EKS"), req("CS degree", kind="education")],
        nice_to_have=[req("Go", "Go"), req("Java", "Java")],
    )
    matrix = build_matrix(e, REF)
    assert [(m.strength, m.backing) for m in matrix] == [
        ("Strong", "Kubernetes"),
        ("Transferable", "Prometheus"),
        ("Strong", "Kubernetes on AWS"),
        ("Gap", None),
        ("Gap", None),
        ("Gap", None),
    ]
    assert gap_count(matrix) == 2  # the degree 1, the two nice-to-haves half each


def test_apply_high_needs_zero_gaps_large_employer_and_permanent():
    assert run().verdict == "Apply high"
    assert run(e=ext(contract_types=[Quoted(value="B2B", quote="q")])).verdict == "Apply normal"
    # Odra Systems is Tier 5: normal employer.
    assert run(row(company="Odra Systems S.A.")).verdict == "Apply normal"


def must_gaps(n, **kw):
    """A job with n mandatory requirements you lack (not tools)."""
    return ext(mandatory_requirements=[req("Kubernetes", "Kubernetes"),
                                       req("Kubernetes in production", "Kubernetes"),
                                       *(req(f"Gap {i}", "Cobol", kind="other")
                                         for i in range(n))], **kw)


def test_base_tier_by_gap_count():
    r = row(company="Odra Systems S.A.")
    assert [run(r, must_gaps(n)).verdict for n in range(5)] == [
        "Apply normal", "Apply normal", "Apply low", "Needs review", "Needs review"]


def test_a_nice_to_have_gap_weighs_half():
    """20 Nov audit: Motorola's three "could have" items alone made a strong fit Needs
    review."""
    r = row(company="Odra Systems S.A.")
    assert [run(r, ext(gaps=n)).verdict for n in range(6)] == [
        "Apply normal", "Apply normal", "Apply normal", "Apply low", "Apply low",
        "Needs review"]


def test_sponsorship_stated_moves_up_and_flags():
    yes = Quoted(value="stated_yes", quote="q")
    result = run(row(company="Odra Systems S.A."), must_gaps(2, sponsorship=yes))
    assert result.verdict == "Apply normal"
    assert result.flags == (visa.SPONSORSHIP_STATED,)
    assert run(row(company="Odra Systems S.A."), ext(sponsorship=yes)).verdict == "Apply high"


def test_weak_employer_is_capped_at_apply_low():
    result = run(row(company="Unknown Startup"))
    assert (result.employer, result.verdict) == ("weak", "Apply low")


def test_unknown_company_with_sponsorship_is_not_weak():
    yes = Quoted(value="stated_yes", quote="q")
    result = run(row(company="Unknown Startup"), ext(sponsorship=yes))
    assert result.employer == "normal"
    assert result.verdict == "Apply high"


def test_cannot_sponsor_goes_to_bottom():
    no = Quoted(value="stated_no", quote="q")
    result = run(e=ext(sponsorship=no))
    assert (result.verdict, result.bottom) == ("Apply low", True)
    # Polder Logistics is Tier 6 (large) but Not on IND register: still Apply low, at the bottom.
    nl = row(company="Polder Logistics", country="Netherlands")
    result = run(nl, ext(contract_types=[]), flags=[visa.NOT_ON_IND])
    assert (result.employer, result.verdict, result.bottom) == ("large", "Apply low", True)
    result = run(row(company="Unknown BV", country="Netherlands"), ext(contract_types=[]),
                 flags=[visa.NOT_ON_IND])
    assert (result.employer, result.verdict, result.bottom) == ("weak", "Apply low", True)
    result = run(row(company="Odra Systems S.A."), must_gaps(3, sponsorship=no))
    assert (result.verdict, result.bottom) == ("Needs review", True)


def test_snippet_survivor_needs_review():
    result = run(kind="snippet")
    assert result.verdict == "Needs review"
    assert "paste the full JD with /jd" in result.notes[0]


def test_employer_size_and_contract_rules():
    assert employer_size(row(company="Unknown", country="Netherlands"), ext(), REF,
                         [visa.ON_IND]) == "large"
    assert employer_size(row(company="Odra Systems"), ext(), REF, [visa.AGENCY_IE]) == "weak"
    both = [Quoted(value="UoP", quote="q"), Quoted(value="B2B", quote="q")]
    assert contract_type("Poland", ext(contract_types=both)) == "Both"
    assert contract_type("Netherlands", ext(contract_types=both)) == "Unknown"
    assert permanent_contract("Poland", ext(contract_types=both))
    assert permanent_contract("Ireland", ext(contract_types=[]))
    assert not permanent_contract("Ireland", ext(contract_types=[Quoted(value="contract",
                                                                        quote="q")]))


def test_rank_order():
    def key(verdict, bottom=False, **kw):
        return rank_key(row(**kw), REF, TODAY, verdict=verdict, bottom=bottom, ext=ext())

    good = key("Apply normal", years_required=3, posted_date=date(2026, 9, 29))
    five = key("Apply normal", years_required=5)
    ghost = key("Apply normal", ghost_risk="High")
    bottom = key("Apply normal", True, years_required=3)
    high = key("Apply high", ghost_risk="High")
    review = key("Needs review", years_required=3)
    ordered = sorted([review, bottom, ghost, five, good, high], reverse=True)
    assert ordered == [high, good, five, ghost, bottom, review]


def test_rank_from_written_row():
    written = row(screen_verdict="Apply low", sponsorship="Stated yes", years_required=3)
    blocked = row(screen_verdict="Apply low", visa_flags=(visa.NOT_ON_IND,))
    assert rank_key(written, REF, TODAY) > rank_key(blocked, REF, TODAY)
    assert rank_key(blocked, REF, TODAY)[1] == 0


def test_freshest_first_within_a_tier():
    def key(verdict, posted):
        return rank_key(row(posted_date=posted, years_required=3), REF, TODAY,
                        verdict=verdict, bottom=False, ext=ext())

    today = key("Apply normal", TODAY)
    two_days = key("Apply normal", date(2026, 9, 29))
    five_days = key("Apply normal", date(2026, 9, 26))
    old = key("Apply normal", date(2026, 9, 1))
    unknown = key("Apply normal", None)
    assert today == two_days > five_days > unknown == old
    assert key("Apply high", date(2026, 9, 1)) > today  # the tier still comes first
    assert fresh(row(posted_date=TODAY), TODAY)
    assert not fresh(row(posted_date=date(2026, 9, 28)), TODAY)
    assert days_old(row(posted_date=date(2026, 10, 3)), TODAY) is None  # a future date


def test_a_kind_of_skill_is_backed_by_your_skill_of_that_kind():
    """20 Nov audit: Motorola's NoFluffJobs tags "Scripting language" and the misspelled
    "Continous integration/Continous delivery" were gaps although you have Bash, Python and
    GitLab CI, so a strong DevOps fit was Needs review."""
    e = Extraction(mandatory_requirements=[
        req("Scripting language", "Scripting language", kind="practice"),
        req("Continous integration/Continous delivery",
            "Continous integration/Continous delivery", kind="practice"),
        req("Infrastructure as Code", "Infrastructure as Code", kind="practice"),
        req("Virtualization", "Virtualization", kind="practice"),
    ])
    matrix = build_matrix(e, REF)
    assert [(m.strength, m.backing) for m in matrix] == [
        ("Strong", "Bash"),  # Bash is Production, Python Hands-on: the best one backs it
        ("Strong", "GitLab CI"),
        ("Strong", "Terraform"),
        ("Gap", None),  # no clear skill of that kind: still a gap
    ]
    assert gap_count(matrix) == 1


def test_postings_misspellings_are_the_same_word():
    from jobengine.reference import canon_term

    assert canon_term("Continous integration") == "continuous integration"
    assert canon_term("Virtualisation") == "virtualization"


def test_a_description_with_no_requirements_is_needs_review():
    """20 Nov audit: Rabobank (Google's copy) was Apply high and four Netflix rows (a team
    introduction only) Apply low with no requirement found: no gaps is no evidence."""
    empty = ext(mandatory_requirements=[], nice_to_have=[])
    got = run(e=empty)
    assert got.verdict == "Needs review"
    assert "no requirements found in the description, read it yourself" in got.notes
    one = ext(mandatory_requirements=[req("Kubernetes", "Kubernetes")])
    assert run(e=one).verdict == "Needs review"
    many = ext(mandatory_requirements=[req("Docker, Kubernetes and Azure", "Docker",
                                           "Kubernetes", "Azure")])
    assert run(e=many).verdict != "Needs review"  # one line naming three tools is enough
