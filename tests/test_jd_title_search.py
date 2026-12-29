"""JD-02 (14 Dec, JD check): 28 of 38 new jobs waited for /jd. EY's "Junior Cloud
Engineer/DevOps" (Katowice) had been public on careers.ey.com since 11 Dec, yet its LinkedIn row
waited: EY's SuccessFactors feed was read with the DevOps words only, newest first and cut to 50
jobs worldwide, so the Polish job was not among them. The titles of the company's waiting jobs
are now searched in the feed too, as you would in the site's search box."""

from urllib.parse import parse_qs, urlsplit

from test_job_links import BOARDS, TEXT, deps, row

from jobengine.sweep import job_links

FEED_URL = "https://careers.ey.com/services/rss/job/?locale=en_US&keywords=(devops)"


def item(title, place, job_id):
    return (f"<item><title>{title} ({place})</title>"
            f"<link>https://careers.ey.com/ey/job/{job_id}/</link>"
            f"<description>&lt;p&gt;{TEXT}&lt;/p&gt;</description>"
            "<pubDate>Thu, 11 Dec 2026 08:00:00 GMT</pubDate></item>")


def feed(*items):
    return ('<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
            + "".join(items) + "</channel></rss>")


class EyFeed:
    """The newest DevOps jobs are elsewhere; a search for the job's own words finds it."""

    def __init__(self):
        self.asked = []

    def __call__(self, url):
        words = parse_qs(urlsplit(url).query).get("keywords", [""])[0]
        self.asked.append(words)
        if words == "(Junior Cloud Engineer DevOps)":
            return url, feed(item("Junior Cloud Engineer/DevOps", "Katowice, PL", 1557001))
        if words == "(Cloud Platform Engineer)":
            return url, feed(item("Cloud Platform Engineer", "Warsaw, PL", 1557002))
        return url, feed(item("DevOps Engineer", "Bengaluru, IN", 1500000))


def test_title_words_are_what_you_would_type():
    assert job_links.title_words("Junior Cloud Engineer/DevOps") == "Junior Cloud Engineer DevOps"
    assert job_links.title_words("DevOps Engineer (m/f/d) @ EY") == "DevOps Engineer m f d"
    assert job_links.title_words("") == ""


def test_waiting_jobs_are_found_by_their_own_titles_in_the_feed():
    rows = [row("EY", "Junior Cloud Engineer/DevOps", "Katowice", "Poland"),
            row("EY", "Cloud Platform Engineer", "Warsaw", "Poland")]
    d = deps(rows, careers={"ey": FEED_URL})
    ey = EyFeed()
    d.page = ey
    result = job_links.run(d, BOARDS)
    assert sorted(result.labels) == [
        "EY, Cloud Platform Engineer (company job board)",
        "EY, Junior Cloud Engineer/DevOps (company job board)"]
    assert d.repo.rows["p0"]["URL"] == "https://careers.ey.com/ey/job/1557001/"
    assert d.repo.rows["p1"]["URL"] == "https://careers.ey.com/ey/job/1557002/"
    # the usual DevOps words first, then both waiting titles of EY
    first = ey.asked[:10]
    assert first[0] == "(devops)"
    assert first[-2:] == ["(Junior Cloud Engineer DevOps)", "(Cloud Platform Engineer)"]


def test_without_the_title_search_the_job_is_missed():
    """The cause: the DevOps words alone never list the Katowice job."""
    ey = EyFeed()
    assert "Katowice" not in ey("https://careers.ey.com/services/rss/job/?keywords=(devops)")[1]
