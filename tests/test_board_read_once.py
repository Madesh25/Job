"""JD-04 (14 Dec, seen testing JD-02): for two waiting EY jobs EY's feed was read twice in one
/fetch: from its careers page (cached by the board) and from the board learned after the first
match (cached by the company). Now each board is read once per lookup run."""

from test_jd_title_search import FEED_URL, EyFeed
from test_job_links import BOARDS, deps, row

from jobengine.sweep import job_links
from jobengine.sweep.sources import ats


def test_a_company_board_is_read_once_for_all_its_waiting_jobs():
    rows = [row("EY", "Junior Cloud Engineer/DevOps", "Katowice", "Poland"),
            row("EY", "Cloud Platform Engineer", "Warsaw", "Poland")]
    d = deps(rows, careers={"ey": FEED_URL})
    ey = EyFeed()
    d.page = ey
    result = job_links.run(d, BOARDS)
    assert len(result.labels) == 2  # both still found
    assert ey.asked.count("(devops)") == 1  # one read of the feed


def test_one_key_per_board():
    sf = ats.Board("successfactors", "https://careers.ey.com", site="en_US")
    wd = ats.Board("workday", "dell", host="dell.wd1.myworkdayjobs.com", site="External")
    assert job_links.board_key(sf) == "successfactors:https://careers.ey.com:"
    assert job_links.board_key(wd) == "workday:dell.wd1.myworkdayjobs.com:External"
