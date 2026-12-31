"""FETCH-49 (31 Dec, prod): every run read exactly 600 Adzuna results in Adzuna's own order, 4 of
10 were the same job in another city, and nothing said that the limit was reached."""

import pytest

from jobengine import http
from jobengine.settings import load_settings
from jobengine.sweep.models import LossReport, SweepSummary
from jobengine.sweep.sources import adzuna

S = load_settings("local", {"ADZUNA_APP_ID": "id", "ADZUNA_APP_KEY": "key"})


class Api:
    """Adzuna with this many jobs per search word ("title:cloud", "any") in each country."""

    def __init__(self, counts, fail=None, number=True):
        self.counts, self.fail, self.number, self.calls = counts, fail or {}, number, []

    def __call__(self, url, params):
        cc, page = url.split("/jobs/")[1].split("/search/")
        key = f"title:{params['title_only']}" if "title_only" in params else "any"
        self.calls.append((cc, key, int(page), dict(params)))
        if key in self.fail:
            raise http.HttpError(f"HTTP {self.fail[key]}", status=self.fail[key])
        total, first = self.counts.get(key, 0), (int(page) - 1) * 50
        out = {"results": [{"id": f"{cc}-{key}-{n}", "title": "DevOps Engineer"}
                           for n in range(first, min(total, first + 50))]}
        return out | ({"count": total} if self.number else {})

    def asked(self, cc="pl"):
        return [(key, page) for c, key, page, _p in self.calls if c == cc]


FIRST = [("title:devops", 1), ("title:cloud", 1), ("title:platform", 1),
         ("title:infrastructure", 1), ("any", 1)]


def test_each_word_in_the_title_newest_first_within_the_same_calls():
    api = Api({"title:devops": 60, "title:cloud": 180, "title:platform": 20, "any": 90})
    result = adzuna.fetch(S, get=api)
    assert api.asked() == [*FIRST, ("title:cloud", 2)]  # the last call where most is unread
    assert len(api.calls) == 12
    sent = api.calls[1][3]
    assert sent == {"app_id": "id", "app_key": "key", "results_per_page": 50, "max_days_old": 3,
                    "title_only": "cloud", "sort_by": "date", "sort_dir": "down",
                    "content-type": "application/json"}
    assert "what_or" not in sent and "what_exclude" not in sent
    assert result.read_line == ("Adzuna: Poland 220 of about 350 read (limit of 6 calls), "
                                "Netherlands 220 of about 350 read (limit of 6 calls)")
    assert result.notes == ["adzuna pl: stopped at its limit of 6 calls",
                            "adzuna nl: stopped at its limit of 6 calls"]


def test_all_read_says_so_and_asks_no_more():
    api = Api({"title:devops": 30, "title:cloud": 50, "any": 10})
    result = adzuna.fetch(S, get=api)
    assert api.asked() == [*FIRST]  # 50 of 50: the number says that there is no page 2
    assert result.read_line == "Adzuna: Poland 90 of about 90 read, Netherlands 90 of about 90 read"
    assert result.notes == []


def test_a_job_in_two_searches_is_there_once():
    def get(url, params):
        return {"count": 1, "results": [{"id": "7", "title": "Cloud Platform Engineer"}]}

    assert len(adzuna.fetch(S, get=get).postings) == 2  # one for each country


def test_without_a_number_a_full_page_means_there_may_be_more():
    api = Api({"title:devops": 120}, number=False)
    adzuna.fetch(S, get=api)
    assert api.asked() == [*FIRST, ("title:devops", 2)]


def test_a_failed_search_leaves_the_others_and_a_refusal_ends_the_run():
    api = Api({"title:cloud": 10, "any": 5}, fail={"title:devops": 500})
    result = adzuna.fetch(S, get=api)
    assert api.asked() == FIRST and len(result.postings) == 30
    api = Api({"title:cloud": 10}, fail={"title:devops": 429})
    result = adzuna.fetch(S, get=api)
    assert api.asked() == [("title:devops", 1)] and len(result.notes) == 2


def test_when_the_title_searches_give_nothing_the_broad_search_of_before_runs():
    api = Api({"any": 200})
    adzuna.fetch(S, get=api)
    broad = [p["what_or"] for c, k, _n, p in api.calls if c == "nl" and k == "any"]
    assert broad[0] == "devops sre kubernetes devsecops reliability"
    # The rest of the calls go to the search in the text, then nothing is left for the old one
    assert api.asked("nl") == [*FIRST, ("any", 2)]
    api = Api({"any": 20})
    adzuna.fetch(S, get=api)
    assert api.calls[5][3]["what_or"].startswith("devops sre kubernetes platform cloud")


def test_without_searches_in_the_config_it_is_the_one_broad_search():
    s = S.model_copy(update={"sweep": {**S.sweep, "adzuna": {
        k: v for k, v in S.sweep["adzuna"].items() if k != "searches"}}})
    api = Api({"any": 1000})
    adzuna.fetch(s, get=api)
    assert api.asked("nl") == [("any", n) for n in range(1, 7)]


# ---------------------------------------------------------------- the report

LINE = "Adzuna: Poland 220 of about 350 read (limit of 6 calls), Netherlands 90 of about 90 read"


def test_the_limit_is_in_the_message_and_in_fetchreport():
    assert LINE in SweepSummary(adzuna_line=LINE).short_text()
    whole = "Adzuna: Poland 90 of about 90 read"
    assert whole not in SweepSummary(adzuna_line=whole).short_text()  # nothing was missed
    loss = LossReport(notes=[LINE])
    loss.add("adzuna", "too senior", "x")
    again = LossReport.from_state(loss.to_state("2026-12-31"))
    assert LINE in again.overview_text({}, "today")
    assert LINE in again.report_text({}, "today", "adzuna")
    assert LINE not in again.report_text({}, "today", "senior")


@pytest.mark.parametrize("old", [{}, {"by_source": {}, "dropped": []}])
def test_a_report_saved_before_has_no_notes(old):
    assert LossReport.from_state(old).notes == []
