"""F27-01 (7 Dec, Full test 2 B-07): /add screened the MongoDB row again and made it Skip: No
sponsorship. The Apply pack on the page ("Authorized to work in Ireland without sponsorship?
No") was read as part of the job description."""

from jobengine.screen.runner import description
from jobengine.sweep import fit

JD = ("We build the MongoDB platform with Kubernetes Operators and Go. " * 40).strip()


def test_the_apply_pack_and_cover_letter_are_not_the_description():
    body = ["Description source: /add (full)", JD,
            "Apply pack (2026-12-07): MongoDB, Senior Platform Engineer (Dublin, Ireland)\n"
            "Authorized to work in Ireland without sponsorship? No",
            "Cover letter (paste it if the form asks for one; ...):\nDear team",
            "Not applied (2026-12-07): other", "Also posted at: https://example.com/job",
            "Adzuna link: https://www.adzuna.ie/details/1"]
    text, kind = description(body)
    assert kind == "full" and text == JD
    assert not fit.no_sponsorship(text)
    assert fit.no_sponsorship("Authorized to work in Ireland without sponsorship? No")


def test_a_pasted_description_after_the_pack_still_counts():
    body = ["Description source: /add (full)", JD, "Apply pack (2026-12-07): x",
            "Description source: /jd paste (full)", JD + " Newer."]
    assert description(body)[0].endswith("Newer.")
