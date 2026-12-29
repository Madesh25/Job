"""PENDING-01 (14 Dec): one Next took 10 to 12 seconds. It read the whole waiting list, the jobs
without a description, the Config and (six times) the chosen country from Notion again."""

from datetime import timedelta

from test_review_one_at_a_time import is_card, make_desk

from jobengine.screen.desk import LIST_TTL_SECONDS


class Counter:
    """Counts what a tap reads from Notion."""

    def __init__(self, desk):
        self.calls = []
        for owner, names in ((desk.repo, ("query_rows", "get_values", "read_body")),
                             (desk.state, ("get",))):
            for name in names:
                setattr(owner, name, self.wrap(name, getattr(owner, name)))
        config = desk.deps.config
        object.__setattr__(desk.deps, "config", self.wrap("config", config))

    def wrap(self, name, real):
        def counted(*args, **kwargs):
            self.calls.append(name)
            return real(*args, **kwargs)
        return counted


def button(reply, prefix):
    return next(data for _, data in reply.buttons if data.startswith(prefix))


def job_of(reply):
    return button(reply, "ap:").split(":", 1)[1]


def walk(desk, card, taps):
    seen = [job_of(card)]
    for _ in range(taps):
        [card] = desk.tap(button(card, "nx:"))
        seen.append(job_of(card))
    return seen


def test_next_reads_only_the_job_it_shows():
    d = make_desk()
    [card] = d.tap("pc:Poland")
    count = Counter(d)
    [card] = d.tap(button(card, "nx:"))
    assert is_card(card)
    assert count.calls == ["get_values", "read_body"]


def test_next_goes_through_the_same_jobs_in_the_same_order():
    d = make_desk()
    [card] = d.tap("pc:Poland")
    expected = [r.page_id for r in d.ranked()]
    assert len(expected) > 3
    assert walk(d, card, len(expected)) == [*expected, expected[0]]


def test_a_job_handled_meanwhile_is_passed_over():
    d = make_desk()
    [card] = d.tap("pc:Poland")
    second, third = [r.page_id for r in d.ranked()][1:3]
    d.repo.rows[second]["Status"] = "Declined"  # in Notion, or with an older card
    [card] = d.tap(button(card, "nx:"))
    assert job_of(card) == third
    assert card.text.startswith("[2/6]")


def test_after_skip_the_job_does_not_come_back_with_next():
    d = make_desk()
    [card] = d.tap("pc:Poland")
    gone = job_of(card)
    card = d.tap(f"sk:{gone}")[-1]
    assert gone not in walk(d, card, 6)


def test_after_approve_next_on_the_old_card_shows_the_next_job():
    d = make_desk()
    [card] = d.tap("pc:Poland")
    ranked = [r.page_id for r in d.ranked()]
    d.tap(f"ap:{ranked[0]}")
    assert walk(d, card, 6)[1:].count(ranked[0]) == 0


def test_another_country_and_pending_read_the_list_again():
    d = make_desk()
    d.tap("pc:Poland")
    count = Counter(d)
    d.tap("pc:Netherlands")
    assert "query_rows" in count.calls
    count.calls.clear()
    d.pending_command("pl")
    assert "query_rows" in count.calls


def test_an_old_list_is_read_again():
    d = make_desk()
    [card] = d.tap("pc:Poland")
    start = d.now()
    d.now = lambda: start + timedelta(seconds=LIST_TTL_SECONDS + 60)
    count = Counter(d)
    [card] = d.tap(button(card, "nx:"))
    assert is_card(card) and "query_rows" in count.calls


def test_next_after_a_restart_still_works():
    d = make_desk()
    [card] = d.tap("pc:Poland")
    d._listed = None  # the bot was restarted: the list is gone, the country is kept
    d._choice = None
    expected = [r.page_id for r in d.ranked()]
    assert walk(d, card, 1)[1] == expected[1]


def test_the_choice_is_read_from_notion_once():
    d = make_desk()
    d._choice = None
    count = Counter(d)
    d.pending()
    # the choice, the jobs noted without a page, and who fills the forms (APPLY-25)
    assert count.calls.count("get") <= 3


def test_more_uses_the_list_too():
    d = make_desk()
    [card] = d.tap("pc:Poland")
    if not any(data.startswith("mo:") for _, data in card.buttons):
        return
    count = Counter(d)
    [full] = d.tap(button(card, "mo:"))
    assert "query_rows" not in count.calls
    assert job_of(full) == job_of(card)
