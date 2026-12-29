import json

import httpx
import pytest

from jobengine import http
from jobengine.safety import SafetyError, assert_fetch_allowed
from jobengine.settings import load_settings

S = load_settings("dev", {})


@pytest.fixture
def transport():
    calls = []
    responses = []

    def handler(request):
        calls.append(request)
        if responses:
            return responses.pop(0)
        return httpx.Response(200, json={"ok": True})

    http.set_transport(httpx.MockTransport(handler))
    yield calls, responses
    http.set_transport(None)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.linkedin.com/jobs/view/123",
        "https://linkedin.com/jobs/view/123",
        "https://api.linkedin.com/v2/jobs",
    ],
)
def test_linkedin_is_always_refused(url, transport):
    calls, _ = transport
    with pytest.raises(SafetyError, match="linkedin"):
        http.get_json(url, s=S)
    permissive = S.model_copy(
        update={"allowed_hosts": S.allowed_hosts + ("www.linkedin.com", "linkedin.com",
                                                    "api.linkedin.com")}
    )
    with pytest.raises(SafetyError, match="linkedin"):
        http.get_json(url, s=permissive)
    assert calls == []


def test_host_not_on_allowlist_is_refused(transport):
    calls, _ = transport
    with pytest.raises(SafetyError, match="not on safety.allowed_hosts"):
        http.get_json("https://click.example.com/track?u=1", s=S)
    with pytest.raises(SafetyError, match="only https"):
        http.get_json("http://api.adzuna.com/v1/api/jobs/pl/search/1", s=S)
    assert calls == []


def test_assert_fetch_allowed_accepts_allowlisted_hosts():
    for host in S.allowed_hosts:
        assert_fetch_allowed(f"https://{host}/x", S)


def test_get_json_passes_params_and_headers(transport):
    calls, _ = transport
    data = http.get_json(
        "https://api.adzuna.com/v1/api/jobs/pl/search/1",
        params={"app_id": "id", "app_key": "secret"},
        headers={"Accept": "application/json"},
        s=S,
    )
    assert data == {"ok": True}
    assert calls[0].url.params["app_key"] == "secret"
    assert calls[0].headers["Accept"] == "application/json"


def test_errors_never_include_query_string(transport):
    _, responses = transport
    responses.append(httpx.Response(401, json={"message": "bad key"}))
    with pytest.raises(http.HttpError) as info:
        http.get_json(
            "https://api.adzuna.com/v1/api/jobs/pl/search/1",
            params={"app_key": "super-secret-key"},
            s=S,
        )
    message = str(info.value)
    assert "super-secret-key" not in message and "app_key" not in message
    assert message == (
        "GET https://api.adzuna.com/v1/api/jobs/pl/search/1 failed: HTTP 401 bad key"
    )
    assert info.value.status == 401


def test_429_is_retried_with_retry_after(transport, monkeypatch):
    calls, responses = transport
    waits = []
    monkeypatch.setattr(http, "_sleep", waits.append)
    responses.extend(
        [
            httpx.Response(429, headers={"Retry-After": "2"}),
            httpx.Response(429, headers={"Retry-After": "0.5"}),
            httpx.Response(200, json={"done": 1}),
        ]
    )
    assert http.post_json("https://api.notion.com/v1/pages", json={"a": 1}, s=S) == {"done": 1}
    assert waits == [2.0, 0.5]
    assert len(calls) == 3
    assert json.loads(calls[0].content) == {"a": 1}


def test_429_gives_up_after_max_retries(transport, monkeypatch):
    _, responses = transport
    monkeypatch.setattr(http, "_sleep", lambda _: None)
    responses.extend([httpx.Response(429)] * (http.MAX_429_RETRIES + 1))
    with pytest.raises(http.HttpError) as info:
        http.patch_json("https://api.notion.com/v1/pages/x", json={}, s=S)
    assert info.value.status == 429


def test_a_long_retry_after_is_not_waited_for(transport, monkeypatch):
    _, responses = transport
    waits = []
    monkeypatch.setattr(http, "_sleep", waits.append)
    responses.append(httpx.Response(429, headers={"Retry-After": "300"}))
    with pytest.raises(http.HttpError, match="asked to wait 300s") as info:
        http.get_json("https://www.amazon.jobs/en/search.json", s=S)
    assert info.value.status == 429 and waits == []


def failing(errors, then=None):
    """A transport that raises each error in turn, then answers `then` (or 200 {"ok": 1})."""
    calls = []

    def handler(request):
        calls.append(request.method)
        if errors:
            error = errors.pop(0)
            if isinstance(error, httpx.Response):
                return error
            raise error("boom", request=request)
        return then or httpx.Response(200, json={"ok": 1})

    http.set_transport(httpx.MockTransport(handler))
    return calls


@pytest.fixture
def waits(monkeypatch):
    seen = []
    monkeypatch.setattr(http, "_sleep", seen.append)
    yield seen
    http.set_transport(None)


def test_network_error_is_wrapped_after_the_retries(waits):
    calls = failing([httpx.ConnectError] * 3)
    with pytest.raises(http.HttpError, match="ConnectError"):
        http.get_json("https://api.lever.co/v0/postings/acme?mode=json", s=S)
    assert len(calls) == 3 and waits == [2.0, 5.0]


def test_a_connect_timeout_is_retried_for_every_method(waits):
    calls = failing([httpx.ConnectTimeout])
    assert http.post_json("https://api.notion.com/v1/pages", json={}, s=S) == {"ok": 1}
    assert calls == ["POST", "POST"] and waits == [2.0]


def test_read_timeout_and_gateway_errors_are_retried_for_get_only(waits):
    calls = failing([httpx.ReadTimeout, httpx.Response(503)])
    assert http.get_json("https://api.notion.com/v1/blocks/x/children", s=S) == {"ok": 1}
    assert len(calls) == 3 and waits == [2.0, 5.0]
    # A POST may already have been applied: never sent twice.
    calls = failing([httpx.ReadTimeout])
    with pytest.raises(http.HttpError, match="ReadTimeout"):
        http.post_json("https://api.notion.com/v1/pages", json={}, s=S)
    assert calls == ["POST"]
    calls = failing([httpx.Response(503)])
    with pytest.raises(http.HttpError) as info:
        http.patch_json("https://api.notion.com/v1/pages/x", json={}, s=S)
    assert info.value.status == 503 and calls == ["PATCH"]


def test_a_notion_query_post_is_retried_like_a_get(waits):
    """Phase 19 A-01 (3 Nov): one HTTP 502 on a Notion query lost a starter answer. A query
    or search only reads, so it is retried; a POST that writes still is not."""
    calls = failing([httpx.Response(502)])
    assert http.post_json("https://api.notion.com/v1/data_sources/abc/query", json={},
                          s=S) == {"ok": 1}
    assert calls == ["POST", "POST"] and waits == [2.0]
    calls = failing([httpx.Response(502)])
    with pytest.raises(http.HttpError):
        http.post_json("https://api.notion.com/v1/pages", json={}, s=S)
    assert calls == ["POST"]


def test_http_library_request_logs_are_silenced():
    """httpx logs full URLs (with the Adzuna key) at INFO; it must stay at WARNING."""
    import logging

    for name in ("httpx", "httpcore"):
        assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING


def test_query_string_never_reaches_logs(transport, caplog):
    import logging

    logging.getLogger().setLevel(logging.DEBUG)
    try:
        with caplog.at_level(logging.DEBUG):
            http.get_json(
                "https://api.adzuna.com/v1/api/jobs/pl/search/1",
                params={"app_key": "super-secret-key"}, s=S,
            )
    finally:
        logging.getLogger().setLevel(logging.WARNING)
    assert "super-secret-key" not in caplog.text


WORKDAY = "https://lseg.wd3.myworkdayjobs.com/wday/cxs/lseg/Careers/jobs"
WORKDAY_2 = "https://intel.wd1.myworkdayjobs.com/wday/cxs/intel/External/jobs"


def test_workday_sites_are_asked_one_at_a_time_with_a_gap(transport, monkeypatch):
    """17 Nov /fetch: about 30 Workday sites answered HTTP 429 within seconds: they count
    as one visitor. Requests to any Workday site go one at a time, SLOW_GAP apart."""
    import threading

    calls, _ = transport
    now = [100.0]
    waits = []
    monkeypatch.setattr(http, "_clock", lambda: now[0])
    monkeypatch.setattr(http, "_sleep", lambda w: (waits.append(w), now.__setitem__(0, now[0] + w)))
    monkeypatch.setattr(http, "SLOW_GAP", 0.5)
    http.post_json(WORKDAY, json={}, s=S)
    http.post_json(WORKDAY_2, json={}, s=S)  # another company, the same Workday
    assert waits == [0.5]
    http.get_json("https://boards-api.greenhouse.io/v1/boards/x/jobs", s=S)
    assert waits == [0.5]  # other sites are not held back

    busy, inside = [0], [0]
    lock = threading.Lock()
    real_attempts = http._attempts

    def counting(*args, **kwargs):
        with lock:
            inside[0] += 1
            busy[0] = max(busy[0], inside[0])
        try:
            return real_attempts(*args, **kwargs)
        finally:
            with lock:
                inside[0] -= 1

    monkeypatch.setattr(http, "_attempts", counting)
    monkeypatch.setattr(http, "SLOW_GAP", 0.0)
    workers = [threading.Thread(target=http.post_json, args=(WORKDAY,), kwargs={"json": {}, "s": S})
               for _ in range(6)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    assert busy[0] == 1


def test_a_workday_429_pauses_every_workday_site_once_then_leaves_workday(transport,
                                                                       monkeypatch):
    calls, responses = transport
    now = [100.0]
    waits = []
    monkeypatch.setattr(http, "_clock", lambda: now[0])
    monkeypatch.setattr(http, "_sleep", lambda w: (waits.append(w), now.__setitem__(0, now[0] + w)))
    responses.extend([httpx.Response(429), httpx.Response(200, json={"total": 0})])
    assert http.post_json(WORKDAY, json={}, s=S) == {"total": 0}  # one pause, then it answered
    assert waits == [http.SLOW_COOL]

    waits.clear()
    responses.extend([httpx.Response(429)] * 4)
    for url in (WORKDAY, WORKDAY_2):  # two sites still refused after their pause
        with pytest.raises(http.HttpError) as info:
            http.post_json(url, json={}, s=S)
        assert info.value.status == 429
    assert waits == [http.SLOW_COOL, http.SLOW_COOL]
    asked = len(calls)
    with pytest.raises(http.HttpError, match="not asked again"):
        http.post_json(WORKDAY, json={}, s=S)  # Workday is left alone for a while
    assert len(calls) == asked
    now[0] += http.SLOW_CLOSE + 1
    assert http.post_json(WORKDAY_2, json={}, s=S) == {"ok": True}  # and asked again later


def test_workday_job_pages_follow_the_workday_pause(transport, monkeypatch):
    """19 Nov /fetch: the job-link lookup asked McKesson's Workday site during the pause, and
    the closed-job check asked 31 Workday job pages after it, all refused.
    P4 / F25-11 (4 Dec, Cloud Run): one refusal left all 31 Workday sites for 6 hours. Now
    the site that refused waits alone; a second site refusing in a row stops all of Workday."""
    calls, responses = transport
    now = [100.0]
    monkeypatch.setattr(http, "_clock", lambda: now[0])
    monkeypatch.setattr(http, "_sleep", lambda w: now.__setitem__(0, now[0] + w))
    page = "https://mastercard.wd1.myworkdayjobs.com/CorporateCareers/job/Dublin/SRE_R-1"
    other = "https://ing.wd3.myworkdayjobs.com/ICSGBLCOR/job/Warszawa/X_REQ-1"
    responses.append(httpx.Response(429, headers={"content-type": "text/html"}))
    with pytest.raises(http.HttpError) as info:
        http.get_page(page, s=S)
    assert info.value.status == 429
    asked = len(calls)
    with pytest.raises(http.HttpError, match="not asked again"):
        http.get_page(page, s=S)  # the site that refused waits
    assert len(calls) == asked
    responses.append(httpx.Response(200, html="<p>ing job</p>"))
    assert http.get_page(other, s=S)[1] == "<p>ing job</p>"  # another Workday site goes on
    responses.append(httpx.Response(200, json={"total": 0}))
    assert http.post_json(WORKDAY, json={}, s=S) == {"total": 0}  # and the job boards

    # Two different sites refused in a row: all of Workday is left alone.
    responses.append(httpx.Response(429, headers={"content-type": "text/html"}))
    with pytest.raises(http.HttpError):
        http.get_page("https://pwc.wd3.myworkdayjobs.com/Global/job/Krakow/SRE_1", s=S)
    responses.append(httpx.Response(429, headers={"content-type": "text/html"}))
    with pytest.raises(http.HttpError):
        http.get_page(other, s=S)
    asked = len(calls)
    with pytest.raises(http.HttpError, match="not asked again"):
        http.post_json(WORKDAY, json={}, s=S)
    assert len(calls) == asked
    responses.append(httpx.Response(200, html="<p>job</p>"))
    assert http.get_page("https://jobs.lever.co/acme/1", s=S)[1] == "<p>job</p>"  # others go on
    now[0] += http.SLOW_CLOSE + 1
    responses.append(httpx.Response(200, html="<p>open</p>"))
    assert http.get_page(page, s=S)[1] == "<p>open</p>"


def test_the_workday_pause_outlasts_a_fetch():
    assert http.SLOW_CLOSE >= 3600  # a /fetch takes about 20 min, the closed-job check is last
