"""追番进度流水线：关注列表 → 章节进度 → 新集检测 → Server酱 → 去重状态。"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from .client import BangumiError
from .config import AppConfig
from .hot import SHANGHAI_TZ
from .models import AiredProgress, ProgressEvent
from .notifications import NotificationError
from .progress import (
    ProgressDataError,
    build_aired_progress,
    build_notification_message,
    normalize_episodes,
    normalize_subject,
)
from .progress_store import ProgressStore


class ProgressSource(Protocol):
    def fetch_subject(self, subject_id: int) -> dict[str, Any]: ...

    def fetch_episodes(self, subject_id: int) -> list[dict[str, Any]]: ...


@dataclass(frozen=True, slots=True)
class ProgressRunResult:
    checked_at: str
    snapshot_date: str
    tracked_count: int
    subjects: tuple[AiredProgress, ...]
    baseline_subject_ids: tuple[int, ...]
    events: tuple[ProgressEvent, ...]
    failures: tuple[tuple[int, str], ...]
    notification_status: str
    notification_detail: str


def run_progress_once(
    config: AppConfig,
    client: ProgressSource,
    *,
    notifier: Any | None = None,
    now: datetime | None = None,
    persist: bool = True,
    sleep: Callable[[float], None] = time.sleep,
) -> ProgressRunResult:
    """检查配置中的 tracked_subjects；首次只建基线，后续仅通知新增已播章节。

    notification_status:
      - not_needed: 没有待通知的新集
      - sent: 本次已成功通知并标记已处理
      - disabled: 有新集，但通知器未启用/Key 缺失；保留待通知状态
      - failed: Server酱调用失败；保留待通知状态
      - dry_run: 只预览，不发送也不写库
    """
    current_time = now if now is not None else datetime.now(SHANGHAI_TZ)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=SHANGHAI_TZ)
    else:
        current_time = current_time.astimezone(SHANGHAI_TZ)
    checked_at = current_time.isoformat(timespec="seconds")
    snapshot_date = current_time.date().isoformat()
    today = current_time.date()
    tracked = config.progress.tracked_subjects
    interval = config.progress.request_interval_seconds

    if not tracked:
        return ProgressRunResult(
            checked_at=checked_at,
            snapshot_date=snapshot_date,
            tracked_count=0,
            subjects=(),
            baseline_subject_ids=(),
            events=(),
            failures=(),
            notification_status="not_needed",
            notification_detail="progress.tracked_subjects 为空，未执行追番进度检查",
        )

    store: ProgressStore | None = None
    if persist:
        store = ProgressStore(config.hot.db_path)
    elif config.hot.db_path.exists():
        # dry-run 只读已有状态：不创建文件、不创建表、不修改数据。
        try:
            store = ProgressStore(config.hot.db_path, readonly=True)
        except Exception:
            store = None

    subjects: list[AiredProgress] = []
    baseline_ids: list[int] = []
    events: list[ProgressEvent] = []
    failures: list[tuple[int, str]] = []
    status = "not_needed"
    detail = "没有新播出的章节，无需推送"

    try:
        for index, subject_id in enumerate(tracked):
            if index > 0 and interval > 0:
                sleep(interval)
            try:
                raw_subject = client.fetch_subject(subject_id)
                if interval > 0:
                    sleep(interval)
                raw_episodes = client.fetch_episodes(subject_id)
                info = normalize_subject(subject_id, raw_subject)
                episodes = normalize_episodes(raw_episodes)
                progress = build_aired_progress(info, episodes, today)
            except (BangumiError, ProgressDataError) as exc:
                failures.append((subject_id, str(exc)))
                continue

            subjects.append(progress)
            state = store.get_progress_state(subject_id) if store is not None else None
            if state is None:
                # 第一次见：所有当前已播集数都进入基线，不发历史更新。
                baseline_ids.append(subject_id)
                if persist and store is not None:
                    store.save_baseline(progress, checked_at)
                continue

            handled = (
                store.get_handled_episode_ids(subject_id) if store is not None else set()
            )
            new_episodes = tuple(
                episode for episode in progress.aired if episode.episode_id not in handled
            )
            if persist and store is not None:
                # 新章节先以 handled_at=NULL 落库；只有推送成功后才标记已通知。
                store.save_progress_snapshot(progress, checked_at)
            if new_episodes:
                events.append(ProgressEvent(progress=progress, new_episodes=new_episodes))

        event_count = sum(len(event.new_episodes) for event in events)
        if not events:
            status = "not_needed"
            detail = "没有新播出的章节，无需推送"
        elif not persist:
            status = "dry_run"
            detail = f"dry-run：发现 {len(events)} 部作品共 {event_count} 集待通知，但未发送、未写库"
        elif notifier is None:
            status = "disabled"
            detail = (
                f"发现 {len(events)} 部作品共 {event_count} 集新播出，但 Server酱未启用"
                f"（检查 notify.serverchan.enabled 和环境变量 {config.notify.key_env}）；"
                "已保留为待通知，配置后下次运行会补发"
            )
        else:
            title, desp = build_notification_message(events, checked_at)
            try:
                notifier.send(title, desp)
            except NotificationError as exc:
                status = "failed"
                detail = f"Server酱推送失败：{exc}；已保留待通知状态，下次运行会重试"
            else:
                status = "sent"
                detail = f"Server酱推送成功：{title}（{len(events)} 部作品，{event_count} 集新播出）"
                if store is not None:
                    store.mark_notified(events, checked_at)
    finally:
        if store is not None:
            store.close()

    return ProgressRunResult(
        checked_at=checked_at,
        snapshot_date=snapshot_date,
        tracked_count=len(tracked),
        subjects=tuple(subjects),
        baseline_subject_ids=tuple(baseline_ids),
        events=tuple(events),
        failures=tuple(failures),
        notification_status=status,
        notification_detail=detail,
    )
