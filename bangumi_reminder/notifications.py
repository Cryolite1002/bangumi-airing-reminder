"""Server酱 Turbo 文本推送。SendKey 只从环境变量读取，不写入配置或数据库。"""
from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

import requests

from .config import ServerChanConfig


class NotificationError(RuntimeError):
    """Server酱 请求失败或返回 code != 0。"""


class ServerChanNotifier:
    def __init__(
        self,
        send_key: str,
        *,
        api_base_url: str = "https://sctapi.ftqq.com",
        timeout_seconds: float = 15,
        channel: str = "",
        session: Any | None = None,
    ) -> None:
        self.send_key = send_key.strip()
        self.api_base_url = api_base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.channel = channel.strip()
        self._owns_session = session is None
        self.session = session if session is not None else requests.Session()

    def close(self) -> None:
        if self._owns_session and hasattr(self.session, "close"):
            self.session.close()

    def send(self, title: str, desp: str) -> None:
        """成功返回 None；任何失败抛 NotificationError，由调用方保留待发送状态。"""
        if not self.send_key:
            raise NotificationError("Server酱 SendKey 为空")
        if not isinstance(title, str) or not title.strip():
            raise NotificationError("Server酱标题不能为空")
        if "\n" in title or "\r" in title:
            raise NotificationError("Server酱标题不能包含换行符")

        url = f"{self.api_base_url}/{self.send_key}.send"
        payload: dict[str, str] = {"title": title[:60], "desp": desp[:32000]}
        if self.channel:
            payload["channel"] = self.channel
        try:
            response = self.session.post(url, data=payload, timeout=self.timeout_seconds)
        except requests.RequestException as exc:
            # 不把原始异常/URL拼进错误：URL 路径中包含 SendKey。
            raise NotificationError(
                f"Server酱网络请求失败：{type(exc).__name__}"
            ) from None

        if int(response.status_code) != 200:
            raise NotificationError(f"Server酱返回 HTTP {response.status_code}")
        try:
            result = response.json()
        except ValueError:
            raise NotificationError("Server酱返回的不是合法 JSON") from None
        if not isinstance(result, dict):
            raise NotificationError("Server酱返回结构异常")
        try:
            code = int(result.get("code", -1))
        except (TypeError, ValueError):
            code = -1
        if code != 0:
            message = str(result.get("message") or result.get("msg") or "未知错误")[:200]
            raise NotificationError(f"Server酱返回 code={code}: {message}")


def build_serverchan_notifier(
    config: ServerChanConfig,
    environ: Mapping[str, str] | None = None,
) -> ServerChanNotifier | None:
    """启用且环境变量中存在非空 Key 时返回通知器，否则返回 None。"""
    if not config.enabled:
        return None
    env = os.environ if environ is None else environ
    send_key = (env.get(config.key_env) or "").strip()
    if not send_key:
        return None
    return ServerChanNotifier(
        send_key,
        api_base_url=config.api_base_url,
        timeout_seconds=config.timeout_seconds,
        channel=config.channel,
    )
