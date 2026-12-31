"""FETCH-51 (31 Dec, prod): "Adzuna: Poland 0 of about 0 read", twice, in a run marked OK. Every
request had failed, no log or report said why, and the search of before was sent in a new form."""

import logging

import pytest
from test_fetch49_adzuna_limit import Api

from jobengine import http
from jobengine.settings import load_settings
from jobengine.sweep.models import SweepSummary
from jobengine.sweep.sources import adzuna

KEY = "k3y-of-adzuna-123"
S = load_settings("local", {"ADZUNA_APP_ID": "app-77", "ADZUNA_APP_KEY": KEY})
# Exactly what was sent on 31 Dec 12:11, when it gave 600 results.
BEFORE = {"app_id": "app-77", "app_key": KEY, "results_per_page": 50, "max_days_old": 3,
          "what_or": "devops sre kubernetes platform cloud infrastructure devsecops",
          "content-type": "application/json"}


class Refusing(Api):
    """Adzuna that refuses the new searches (sorted) with `new`, the old request with `old`."""

    def __init__(self, new=None, old=None, jobs=300):
        super().__init__({"any": jobs})
        self.new, self.old = new, old

    def __call__(self, url, params):
        status = self.new if "sort_by" in params else self.old
        if status is not None:
            cc, page = url.split("/jobs/")[1].split("/search/")
            self.calls.append((cc, "refused", int(page), dict(params)))
            code = status or None
            raise http.HttpError(f"GET {url} failed: HTTP {code} key {KEY} is wrong", code)
        return super().__call__(url, params)


def texts(result):
    summary = SweepSummary(adzuna_line=result.read_line, not_checked=list(result.problems))
    return summary.short_text() + summary.friendly_text()


@pytest.mark.parametrize("status", [400, 401, 403, 410, 500, 0])  # 0: no answer at all
def test_a_refused_new_search_falls_back_to_the_very_request_of_before(status, caplog):
    api = Refusing(new=status)
    with caplog.at_level(logging.WARNING):
        result = adzuna.fetch(S, get=api)
    nl = [p for c, _k, _n, p in api.calls if c == "nl"]
    assert nl[0] == BEFORE and "sort_by" not in nl[0]
    # one call is lost, the other 11 bring jobs: 5 pages for Poland, 6 for the Netherlands
    assert len(api.calls) == 12 and len(result.postings) == 250 + 300
    why = f"HTTP {status}" if status else "no answer"
    assert f"the new searches were refused ({why})" in result.read_line
    assert result.read_line.split(";")[1].strip() in texts(result)
    assert result.problems == [] and why in caplog.text


@pytest.mark.parametrize("status", [400, 410, 500])
def test_when_the_old_request_fails_too_it_is_said(status, caplog):
    api = Refusing(new=status, old=status)
    with caplog.at_level(logging.WARNING):
        result = adzuna.fetch(S, get=api)
    assert len(api.calls) == 2  # the new one, the old one; the Netherlands is not asked
    assert result.problems == [
        f"Adzuna gave no answer (HTTP {status}): no Adzuna jobs in this run"]
    text = texts(result)
    assert "For you" in text and f"- {result.problems[0]}" in text
    assert "0 of about 0" not in text and "Netherlands not asked" in result.read_line
    assert f"HTTP {status}" in caplog.text


def test_the_limit_is_named_and_uses_no_more_calls(caplog):
    api = Refusing(new=429)
    with caplog.at_level(logging.WARNING):
        result = adzuna.fetch(S, get=api)
    assert len(api.calls) == 1  # no fallback: it would only use one more call
    assert result.problems == [
        "Adzuna's limit of calls is used up (HTTP 429): no Adzuna jobs in this run"]
    assert "limit of calls is used up" in caplog.text


def test_the_key_is_never_shown(caplog):
    with caplog.at_level(logging.DEBUG):
        result = adzuna.fetch(S, get=Refusing(new=400, old=410))
    shown = caplog.text + texts(result) + " ".join(result.notes)
    assert KEY not in shown and "app-77" not in shown and "(hidden)" in shown


def test_jobs_that_were_read_before_a_refusal_are_kept(caplog):
    class Later(Api):
        def __call__(self, url, params):
            if len(self.calls) == 7:
                self.calls.append(("x", "x", 0, {}))
                raise http.HttpError("GET failed: HTTP 429", 429)
            return super().__call__(url, params)

    api = Later({"title:devops": 50, "title:cloud": 50, "any": 50})
    with caplog.at_level(logging.WARNING):
        result = adzuna.fetch(S, get=api)
    assert len(result.postings) > 100 and result.problems == []
    assert "stopped early (HTTP 429)" in caplog.text


def test_without_the_list_of_searches_it_is_the_very_request_of_before():
    """Deleting sweep.adzuna.searches was not enough: the sorting stayed."""
    s = S.model_copy(update={"sweep": {**S.sweep, "adzuna": {
        k: v for k, v in S.sweep["adzuna"].items() if k != "searches"}}})
    api = Api({"any": 1000})
    adzuna.fetch(s, get=api)
    assert len(api.calls) == 12
    assert [p for c, _k, _n, p in api.calls if c == "nl"] == [BEFORE] * 6
