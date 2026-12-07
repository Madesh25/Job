"""F27-04 (7 Dec, Full test 2 D-10): after /jd <link> and /done with nothing pasted, the paste
stayed open; the answer to a Rebuild tap then went into it ("Got it (35 characters so far)").
/end said "Nothing is running" and only another /jd cleared it."""

from datetime import datetime

from test_telegram_bot import desk, talk, tap  # noqa: F401  (desk is a fixture)

from jobengine.resume.builder import order_changes
from jobengine.resume.models import Plan, PlanRow

T0 = datetime(2026, 10, 1, 9, 0)


def test_done_with_nothing_closes_the_paste(desk):  # noqa: F811
    fake = talk(desk, "/jd https://jobs.example.com/unknown\nCompany: Acme\nRole: SRE", "/done")
    assert "the /jd paste is closed" in fake.sent[-1][1]
    assert desk.captures.get() is None


def test_end_closes_an_open_paste(desk):  # noqa: F811
    talk(desk, "/jd https://jobs.example.com/unknown\nCompany: Acme\nRole: SRE")
    fake = talk(desk, "/end")
    assert fake.sent[-1][1].endswith("Closed the /jd paste (nothing was pasted). /jd <link> "
                                     "starts again.")
    assert desk.captures.get() is None


def test_a_rebuild_asked_after_the_paste_started_gets_the_answer(desk):  # noqa: F811
    desk.now = lambda: T0
    talk(desk, tap(1, "ap:pl-clean"))
    talk(desk, "/jd https://jobs.example.com/unknown\nCompany: Acme\nRole: SRE")
    desk.now = lambda: datetime(2026, 10, 1, 9, 5)
    talk(desk, tap(1, "rq:00000001000040008000000000000001"))
    fake = talk(desk, "drop Oracle")
    assert any("(version 2)" in t for _, t in fake.sent)
    assert not any("characters so far" in t for _, t in fake.sent)


def test_the_caption_names_what_moved():
    also = [PlanRow(label="Also", items=["Bash"])]
    old = Plan(skills_main=[PlanRow(label="Containers", items=["Docker", "Kubernetes"])],
               skills_also=also)
    new = Plan(skills_main=[PlanRow(label="Containers", items=["Kubernetes", "Docker"])],
               skills_also=also)
    assert order_changes(old, new) == ["Kubernetes first in Containers"]
    assert order_changes(None, new) == []
    assert order_changes(new, new) == []
