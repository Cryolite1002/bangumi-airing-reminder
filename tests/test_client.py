import pytest
import requests

from bangumi_reminder.client import (
    BangumiClient,
    BangumiHTTPError,
    BangumiNetworkError,
    BangumiResponseError,
)
from bangumi_reminder.config import HttpConfig


def make_config(**overrides):
    values = {
        "base_url": "https://api.example.test",
        "timeout_seconds": 12,
        "max_retries": 3,
        "backoff_seconds": 0.5,
        "user_agent": "unit-test/1.0",
        "trust_env_proxy": False,
    }
    values.update(overrides)
    return HttpConfig(**values)


class FakeResponse:
    def __init__(self, status_code, payload=None, headers=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.text = text

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FakeSession:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []
        self.trust_env = True

    def get(self, url, *, headers, timeout):
        self.calls.append({"url": url, "headers": headers, "timeout": timeout})
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def test_fetch_calendar_sets_headers_and_retries_transient_errors():
    session = FakeSession(
        [
            FakeResponse(429, headers={"Retry-After": "3"}),
            requests.exceptions.Timeout("slow"),
            FakeResponse(503),
            FakeResponse(200, [{"id": 1}]),
        ]
    )
    sleeps = []
    client = BangumiClient(make_config(), session=session, sleep=sleeps.append)
    assert client.session.trust_env is False

    assert client.fetch_calendar() == [{"id": 1}]
    assert len(session.calls) == 4
    assert session.calls[0]["url"] == "https://api.example.test/calendar"
    assert session.calls[0]["headers"]["User-Agent"] == "unit-test/1.0"
    assert session.calls[0]["timeout"] == 12
    # 第一次遵守 Retry-After；第二次网络错误指数退避；第三次 503 退避。
    assert sleeps == [3.0, 1.0, 2.0]


def test_fetch_calendar_does_not_retry_404():
    session = FakeSession([FakeResponse(404, text="not found")])
    sleeps = []
    client = BangumiClient(make_config(), session=session, sleep=sleeps.append)
    with pytest.raises(BangumiHTTPError) as info:
        client.fetch_calendar()
    assert info.value.status_code == 404
    assert len(session.calls) == 1
    assert sleeps == []


def test_fetch_calendar_gives_up_after_configured_retries():
    session = FakeSession([requests.exceptions.ConnectionError("closed")] * 2)
    sleeps = []
    client = BangumiClient(
        make_config(max_retries=1), session=session, sleep=sleeps.append
    )
    with pytest.raises(BangumiNetworkError):
        client.fetch_calendar()
    assert len(session.calls) == 2
    assert sleeps == [0.5]


def test_invalid_json_and_wrong_top_level_are_response_errors():
    bad_json = FakeResponse(200, ValueError("bad json"))
    client = BangumiClient(make_config(), session=FakeSession([bad_json]))
    with pytest.raises(BangumiResponseError):
        client.fetch_calendar()

    wrong_shape = FakeResponse(200, {"not": "a list"})
    client = BangumiClient(make_config(), session=FakeSession([wrong_shape]))
    with pytest.raises(BangumiResponseError):
        client.fetch_calendar()


def test_fetch_subject_returns_mapping_and_rejects_wrong_shape():
    session = FakeSession([FakeResponse(200, {"id": 101, "name": "Alpha"})])
    client = BangumiClient(make_config(), session=session)
    assert client.fetch_subject(101) == {"id": 101, "name": "Alpha"}
    assert session.calls[0]["url"] == "https://api.example.test/v0/subjects/101"

    bad = BangumiClient(make_config(), session=FakeSession([FakeResponse(200, [])]))
    with pytest.raises(BangumiResponseError):
        bad.fetch_subject(101)
    with pytest.raises(ValueError):
        bad.fetch_subject(0)


def test_fetch_episodes_paginates_and_stops_at_total():
    session = FakeSession(
        [
            FakeResponse(200, {"total": 3, "limit": 2, "offset": 0, "data": [{"id": 1}, {"id": 2}]}),
            FakeResponse(200, {"total": 3, "limit": 2, "offset": 2, "data": [{"id": 3}]}),
        ]
    )
    client = BangumiClient(make_config(), session=session)
    episodes = client.fetch_episodes(101, page_size=2)
    assert [x["id"] for x in episodes] == [1, 2, 3]
    assert len(session.calls) == 2
    assert "subject_id=101&type=0&limit=2&offset=0" in session.calls[0]["url"]
    assert "subject_id=101&type=0&limit=2&offset=2" in session.calls[1]["url"]


def test_fetch_episodes_continues_when_total_missing_and_handles_bad_payload():
    session = FakeSession(
        [
            FakeResponse(200, {"data": [{"id": 1}, {"id": 2}]}),
            FakeResponse(200, {"data": []}),
        ]
    )
    client = BangumiClient(make_config(), session=session)
    assert [x["id"] for x in client.fetch_episodes(101, page_size=2)] == [1, 2]
    assert len(session.calls) == 2

    bad = BangumiClient(make_config(), session=FakeSession([FakeResponse(200, {"data": "oops"})]))
    with pytest.raises(BangumiResponseError):
        bad.fetch_episodes(101)
