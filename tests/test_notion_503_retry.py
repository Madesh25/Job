"""F26-06 (7 Dec, Full test 1 B-07): "Reading the file failed: PATCH .../pages/... failed:
HTTP 503 Public API service is temporarily unavailable" at the first try, no retry. Notion's
503 service_unavailable means the request was not done, so a write is tried again too."""

import httpx
import pytest

from jobengine import http
from jobengine.settings import load_settings

S = load_settings("dev", {})
PAGE = "https://api.notion.com/v1/pages/0123456789abcdef0123456789abcdef"
UNAVAILABLE = {"object": "error", "status": 503, "code": "service_unavailable",
               "message": "Public API service is temporarily unavailable"}


@pytest.fixture
def notion(monkeypatch):
    calls, answers, waits = [], [], []

    def handler(request):
        calls.append(request.method)
        return answers.pop(0) if answers else httpx.Response(200, json={"object": "page"})

    monkeypatch.setattr(http, "_sleep", waits.append)
    http.set_transport(httpx.MockTransport(handler))
    yield calls, answers, waits
    http.set_transport(None)


def test_a_write_is_tried_again_after_notions_503(notion):
    calls, answers, waits = notion
    answers.append(httpx.Response(503, json=UNAVAILABLE))
    assert http.request_json("PATCH", PAGE, json={"properties": {}}, s=S) == {"object": "page"}
    assert calls == ["PATCH", "PATCH"] and waits == [2.0]


def test_three_503s_give_up_with_the_reason(notion):
    calls, answers, _waits = notion
    answers.extend(httpx.Response(503, json=UNAVAILABLE) for _ in range(3))
    with pytest.raises(http.HttpError, match="HTTP 503"):
        http.request_json("PATCH", PAGE, json={"properties": {}}, s=S)
    assert len(calls) == 3


def test_a_502_on_a_write_is_not_repeated(notion):
    """It may come after the write was done: repeating could append a block twice."""
    calls, answers, _waits = notion
    answers.append(httpx.Response(502, text="Bad Gateway"))
    with pytest.raises(http.HttpError, match="HTTP 502"):
        http.request_json("PATCH", PAGE, json={"properties": {}}, s=S)
    assert calls == ["PATCH"]


def test_another_sites_503_on_a_write_is_not_repeated(notion):
    calls, answers, _waits = notion
    answers.append(httpx.Response(503, json=UNAVAILABLE))
    with pytest.raises(http.HttpError, match="HTTP 503"):
        http.request_json("POST", "https://api.hunter.io/v2/leads", json={}, s=S)
    assert calls == ["POST"]
