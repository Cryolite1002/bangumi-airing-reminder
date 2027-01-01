import pytest
import requests

from bangumi_reminder.config import ServerChanConfig
from bangumi_reminder.notifications import (
    NotificationError,
    ServerChanNotifier,
    build_serverchan_notifier,
)


class FakeResponse:
    def __init__(self, status_code=200, payload=None, json_error=False):
        self.status_code = status_code
        self._payload = payload
        self._json_error = json_error

    def json(self):
        if self._json_error:
            raise ValueError("not json")
        return self._payload


class FakeSession:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []
        self.closed = False

    def post(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome

    def close(self):
        self.closed = True


def test_send_posts_form_to_serverchan_and_checks_code_zero():
    session = FakeSession(FakeResponse(200, {"code": 0, "message": "success"}))
    notifier = ServerChanNotifier(
        "SCT_TEST_KEY",
        api_base_url="https://sctapi.example.test/",
        timeout_seconds=9,
        channel="wechat",
        session=session,
    )
    notifier.send("标题", "## 正文\n\n- 测试")
    call = session.calls[0]
    assert call["url"] == "https://sctapi.example.test/SCT_TEST_KEY.send"
    assert call["data"] == {"title": "标题", "desp": "## 正文\n\n- 测试", "channel": "wechat"}
    assert call["timeout"] == 9


def test_send_raises_on_nonzero_code_and_http_error_without_leaking_key():
    session = FakeSession(FakeResponse(200, {"code": 40001, "message": "bad key"}))
    notifier = ServerChanNotifier("TOP_SECRET_KEY", session=session)
    with pytest.raises(NotificationError) as info:
        notifier.send("标题", "正文")
    assert "code=40001" in str(info.value)
    assert "TOP_SECRET_KEY" not in str(info.value)

    session = FakeSession(FakeResponse(502, {}))
    notifier = ServerChanNotifier("TOP_SECRET_KEY", session=session)
    with pytest.raises(NotificationError, match="HTTP 502") as info:
        notifier.send("标题", "正文")
    assert "TOP_SECRET_KEY" not in str(info.value)


def test_send_network_error_is_sanitized_and_no_retry_inside_notifier():
    session = FakeSession(requests.exceptions.ConnectTimeout("url with TOP_SECRET_KEY"))
    notifier = ServerChanNotifier("TOP_SECRET_KEY", session=session)
    with pytest.raises(NotificationError) as info:
        notifier.send("标题", "正文")
    assert len(session.calls) == 1
    assert "ConnectTimeout" in str(info.value)
    assert "TOP_SECRET_KEY" not in str(info.value)


def test_send_invalid_json_and_title_newline_are_rejected():
    session = FakeSession(FakeResponse(200, {}, json_error=True))
    notifier = ServerChanNotifier("key", session=session)
    with pytest.raises(NotificationError, match="合法 JSON"):
        notifier.send("标题", "正文")
    with pytest.raises(NotificationError, match="换行"):
        notifier.send("坏\n标题", "正文")
    assert len(session.calls) == 1


def test_build_notifier_requires_enabled_and_nonempty_environment_key():
    config = ServerChanConfig(
        enabled=True,
        key_env="MY_SCT_KEY",
        api_base_url="https://sctapi.example.test",
        timeout_seconds=5,
        channel="",
    )
    assert build_serverchan_notifier(config, {}) is None
    assert build_serverchan_notifier(config, {"MY_SCT_KEY": "   "}) is None
    disabled = ServerChanConfig(
        enabled=False,
        key_env="MY_SCT_KEY",
        api_base_url="https://sctapi.example.test",
        timeout_seconds=5,
        channel="",
    )
    assert build_serverchan_notifier(disabled, {"MY_SCT_KEY": "sct"}) is None
    notifier = build_serverchan_notifier(config, {"MY_SCT_KEY": " sct-example "})
    assert isinstance(notifier, ServerChanNotifier)
    assert notifier.send_key == "sct-example"
    notifier.close()
