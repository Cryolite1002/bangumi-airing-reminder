"""读取并校验 config.yaml。"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


class ConfigError(ValueError):
    """配置文件内容不合法。"""


@dataclass(frozen=True, slots=True)
class HttpConfig:
    base_url: str
    timeout_seconds: float
    max_retries: int
    backoff_seconds: float
    user_agent: str
    trust_env_proxy: bool


@dataclass(frozen=True, slots=True)
class HotConfig:
    top_n: int
    db_path: Path
    latest_json_path: Path


@dataclass(frozen=True, slots=True)
class RenderConfig:
    monthly_output_path: Path
    update_output_path: Path
    image_timeout_seconds: float
    detail_request_interval_seconds: float
    bold_font_path: Path | None
    regular_font_path: Path | None


@dataclass(frozen=True, slots=True)
class ProgressConfig:
    tracked_subjects: tuple[int, ...]
    request_interval_seconds: float


@dataclass(frozen=True, slots=True)
class ServerChanConfig:
    enabled: bool
    key_env: str
    api_base_url: str
    timeout_seconds: float
    channel: str


@dataclass(frozen=True, slots=True)
class MonthlyNotifyConfig:
    enabled: bool
    cadence: str


@dataclass(frozen=True, slots=True)
class StateConfig:
    progress_state_path: Path


@dataclass(frozen=True, slots=True)
class AppConfig:
    http: HttpConfig
    hot: HotConfig
    render: RenderConfig
    progress: ProgressConfig
    notify: ServerChanConfig
    source_path: Path
    monthly_notify: MonthlyNotifyConfig = field(
        default_factory=lambda: MonthlyNotifyConfig(enabled=False, cadence="weekly")
    )
    state: StateConfig = field(
        default_factory=lambda: StateConfig(progress_state_path=Path("state/progress.json"))
    )


def _mapping(value: Any, name: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{name} 必须是一个 YAML 映射块")
    return value


def _positive_float(value: Any, name: str, *, allow_zero: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{name} 必须是数字")
    result = float(value)
    if allow_zero:
        if result < 0:
            raise ConfigError(f"{name} 不能小于 0")
    elif result <= 0:
        raise ConfigError(f"{name} 必须大于 0")
    return result


def _non_negative_int(value: Any, name: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{name} 必须是整数")
    if value < minimum:
        raise ConfigError(f"{name} 不能小于 {minimum}")
    return value


def _resolve_output_path(project_dir: Path, value: Any, name: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{name} 必须是非空路径字符串")
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = project_dir / path
    return path.resolve()


def _optional_font_path(project_dir: Path, value: Any, name: str) -> Path | None:
    if value is None or value == "":
        return None
    return _resolve_output_path(project_dir, value, name)


def _subject_ids(value: Any) -> tuple[int, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ConfigError("progress.tracked_subjects 必须是列表，例如 [12345, 67890]")
    result: list[int] = []
    for index, item in enumerate(value):
        if isinstance(item, bool) or not isinstance(item, int) or item <= 0:
            raise ConfigError(
                f"progress.tracked_subjects[{index}] 必须是正整数 subject_id，实际为 {item!r}"
            )
        if item not in result:
            result.append(item)
    return tuple(result)


def load_config(path: str | Path) -> AppConfig:
    config_path = Path(path).expanduser().resolve()
    try:
        raw_text = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"无法读取配置文件 {config_path}: {exc}") from exc

    try:
        raw = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"配置文件不是合法 YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError("配置文件顶层必须是一个 YAML 映射块")

    project_dir = config_path.parent
    http_raw = _mapping(raw.get("http"), "http")
    hot_raw = _mapping(raw.get("hot"), "hot")
    render_raw = _mapping(raw.get("render"), "render")
    progress_raw = _mapping(raw.get("progress"), "progress")
    notify_raw = _mapping(raw.get("notify"), "notify")
    serverchan_raw = _mapping(notify_raw.get("serverchan"), "notify.serverchan")
    monthly_raw = _mapping(notify_raw.get("monthly"), "notify.monthly")
    state_raw = _mapping(raw.get("state"), "state")

    base_url = str(http_raw.get("base_url", "https://api.bgm.tv")).strip().rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        raise ConfigError("http.base_url 必须以 http:// 或 https:// 开头")

    user_agent = str(http_raw.get("user_agent", "")).strip()
    if not user_agent:
        raise ConfigError("http.user_agent 不能为空，请填写能识别项目或用途的描述")

    trust_env_proxy = http_raw.get("trust_env_proxy", True)
    if not isinstance(trust_env_proxy, bool):
        raise ConfigError("http.trust_env_proxy 必须是 true 或 false")

    http = HttpConfig(
        base_url=base_url,
        timeout_seconds=_positive_float(http_raw.get("timeout_seconds", 20), "http.timeout_seconds"),
        max_retries=_non_negative_int(http_raw.get("max_retries", 3), "http.max_retries"),
        backoff_seconds=_positive_float(
            http_raw.get("backoff_seconds", 1.5), "http.backoff_seconds", allow_zero=True
        ),
        user_agent=user_agent,
        trust_env_proxy=trust_env_proxy,
    )
    hot = HotConfig(
        top_n=_non_negative_int(hot_raw.get("top_n", 10), "hot.top_n", minimum=1),
        db_path=_resolve_output_path(project_dir, hot_raw.get("db_path", "data/bangumi.db"), "hot.db_path"),
        latest_json_path=_resolve_output_path(
            project_dir,
            hot_raw.get("latest_json_path", "data/latest_hot.json"),
            "hot.latest_json_path",
        ),
    )
    render = RenderConfig(
        monthly_output_path=_resolve_output_path(
            project_dir,
            render_raw.get("monthly_output_path", "output/monthly_top10.png"),
            "render.monthly_output_path",
        ),
        update_output_path=_resolve_output_path(
            project_dir,
            render_raw.get("update_output_path", "output/update_notification.png"),
            "render.update_output_path",
        ),
        image_timeout_seconds=_positive_float(
            render_raw.get("image_timeout_seconds", 12),
            "render.image_timeout_seconds",
        ),
        detail_request_interval_seconds=_positive_float(
            render_raw.get("detail_request_interval_seconds", 0.25),
            "render.detail_request_interval_seconds",
            allow_zero=True,
        ),
        bold_font_path=_optional_font_path(
            project_dir, render_raw.get("bold_font_path"), "render.bold_font_path"
        ),
        regular_font_path=_optional_font_path(
            project_dir, render_raw.get("regular_font_path"), "render.regular_font_path"
        ),
    )
    progress = ProgressConfig(
        tracked_subjects=_subject_ids(progress_raw.get("tracked_subjects", [])),
        request_interval_seconds=_positive_float(
            progress_raw.get("request_interval_seconds", 1.0),
            "progress.request_interval_seconds",
            allow_zero=True,
        ),
    )

    enabled = serverchan_raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError("notify.serverchan.enabled 必须是 true 或 false")
    key_env = str(serverchan_raw.get("key_env", "SERVERCHAN_SEND_KEY")).strip()
    if not key_env:
        raise ConfigError("notify.serverchan.key_env 不能为空")
    api_base_url = str(
        serverchan_raw.get("api_base_url", "https://sctapi.ftqq.com")
    ).strip().rstrip("/")
    if not api_base_url.startswith(("http://", "https://")):
        raise ConfigError("notify.serverchan.api_base_url 必须以 http:// 或 https:// 开头")
    channel = str(serverchan_raw.get("channel", "") or "").strip()
    notify = ServerChanConfig(
        enabled=enabled,
        key_env=key_env,
        api_base_url=api_base_url,
        timeout_seconds=_positive_float(
            serverchan_raw.get("timeout_seconds", 15),
            "notify.serverchan.timeout_seconds",
        ),
        channel=channel,
    )
    monthly_enabled = monthly_raw.get("enabled", True)
    if not isinstance(monthly_enabled, bool):
        raise ConfigError("notify.monthly.enabled 必须是 true 或 false")
    cadence = str(monthly_raw.get("cadence", "weekly")).strip().lower()
    if cadence not in {"daily", "weekly", "month_first", "never"}:
        raise ConfigError("notify.monthly.cadence 只能是 daily、weekly、month_first 或 never")
    monthly_notify = MonthlyNotifyConfig(enabled=monthly_enabled, cadence=cadence)
    state = StateConfig(
        progress_state_path=_resolve_output_path(
            project_dir,
            state_raw.get("progress_state_path", "state/progress.json"),
            "state.progress_state_path",
        )
    )
    return AppConfig(
        http=http,
        hot=hot,
        render=render,
        progress=progress,
        notify=notify,
        source_path=config_path,
        monthly_notify=monthly_notify,
        state=state,
    )
