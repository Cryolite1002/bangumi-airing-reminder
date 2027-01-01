"""Bangumi 公开只读 API 客户端：只请求 /calendar，不发送任何用户凭据。"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import requests

from .config import HttpConfig


class BangumiError(RuntimeError):
    """Bangumi 访问失败的基类。"""


class BangumiNetworkError(BangumiError):
    """连接、代理或超时等网络错误。"""


class BangumiHTTPError(BangumiError):
    """服务端返回了非 200 状态码。"""

    def __init__(self, status_code: int, url: str, body: str = "") -> None:
        self.status_code = status_code
        self.url = url
        self.body = body
        super().__init__(f"GET {url} 返回 HTTP {status_code}: {body[:200]!r}")


class BangumiResponseError(BangumiError):
    """响应不是合法 JSON 或结构不符合预期。"""


RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class BangumiClient:
    def __init__(
        self,
        config: HttpConfig,
        *,
        session: Any | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self._owns_session = session is None
        self.session = session if session is not None else requests.Session()
        # requests 默认会读取 HTTP(S)_PROXY / NO_PROXY 环境变量；配置允许关闭。
        self.session.trust_env = config.trust_env_proxy
        self._sleep = sleep

    def close(self) -> None:
        if self._owns_session and hasattr(self.session, "close"):
            self.session.close()

    def __enter__(self) -> "BangumiClient":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _retry_delay(self, attempt: int, response: Any | None) -> float:
        if response is not None:
            retry_after = (getattr(response, "headers", None) or {}).get("Retry-After")
            if retry_after is not None:
                try:
                    return min(max(float(retry_after), 0.0), 60.0)
                except (TypeError, ValueError):
                    pass
        return self.config.backoff_seconds * (2 ** attempt)

    def _get_json(self, path: str) -> Any:
        url = f"{self.config.base_url.rstrip('/')}/{path.lstrip('/')}"
        headers = {
            "User-Agent": self.config.user_agent,
            "Accept": "application/json",
        }
        attempts = self.config.max_retries + 1

        for attempt in range(attempts):
            response = None
            try:
                response = self.session.get(
                    url,
                    headers=headers,
                    timeout=self.config.timeout_seconds,
                )
            except requests.RequestException as exc:
                if attempt + 1 >= attempts:
                    raise BangumiNetworkError(
                        f"GET {url} 网络请求失败（已尝试 {attempts} 次）: {exc}"
                    ) from exc
                self._sleep(self._retry_delay(attempt, None))
                continue

            status = int(response.status_code)
            if status == 200:
                try:
                    return response.json()
                except ValueError as exc:
                    raise BangumiResponseError(f"GET {url} 返回的不是合法 JSON: {exc}") from exc

            if status in RETRYABLE_STATUS and attempt + 1 < attempts:
                self._sleep(self._retry_delay(attempt, response))
                continue

            body = getattr(response, "text", "") or ""
            raise BangumiHTTPError(status, url, body)

        # 正常流程不会走到这里：最后一轮要么返回，要么抛错。
        raise BangumiNetworkError(f"GET {url} 请求失败")

    def fetch_calendar(self) -> list[dict[str, Any]]:
        """返回 /calendar 的原始列表；这里只检查最外层结构。"""
        payload = self._get_json("/calendar")
        if not isinstance(payload, list):
            raise BangumiResponseError(
                f"/calendar 响应顶层应为列表，实际为 {type(payload).__name__}"
            )
        return payload

    def fetch_subject(self, subject_id: int) -> dict[str, Any]:
        """获取单个条目的公开详情（用于中文名、总集数等）。"""
        if isinstance(subject_id, bool) or not isinstance(subject_id, int) or subject_id <= 0:
            raise ValueError("subject_id 必须是正整数")
        payload = self._get_json(f"/v0/subjects/{subject_id}")
        if not isinstance(payload, dict):
            raise BangumiResponseError(
                f"/v0/subjects/{subject_id} 响应顶层应为对象，实际为 {type(payload).__name__}"
            )
        return payload

    def fetch_episodes(
        self,
        subject_id: int,
        *,
        episode_type: int = 0,
        page_size: int = 200,
        max_pages: int = 50,
    ) -> list[dict[str, Any]]:
        """分页获取某条目的章节；默认只取 type=0 的本篇。"""
        if isinstance(subject_id, bool) or not isinstance(subject_id, int) or subject_id <= 0:
            raise ValueError("subject_id 必须是正整数")
        if page_size <= 0 or page_size > 200:
            raise ValueError("page_size 必须在 1..200 之间")

        collected: list[dict[str, Any]] = []
        offset = 0
        for _ in range(max_pages):
            payload = self._get_json(
                f"/v0/episodes?subject_id={subject_id}&type={episode_type}"
                f"&limit={page_size}&offset={offset}"
            )
            if not isinstance(payload, dict):
                raise BangumiResponseError(
                    f"/v0/episodes 响应顶层应为对象，实际为 {type(payload).__name__}"
                )
            data = payload.get("data")
            if not isinstance(data, list):
                raise BangumiResponseError("/v0/episodes 响应缺少 data 列表")
            collected.extend(item for item in data if isinstance(item, dict))
            offset += len(data)

            total = payload.get("total")
            if not data:
                break
            if isinstance(total, int) and offset >= total:
                break
            if len(data) < page_size:
                break
        else:
            raise BangumiResponseError(
                f"条目 {subject_id} 的章节分页超过安全上限 {max_pages} 页"
            )
        return collected
