"""一条完整的 MVP 流水线：抓取 → 清洗 → 排序 → SQLite → latest_hot.json。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from .config import AppConfig
from .hot import (
    SHANGHAI_TZ,
    NormalizationError,
    build_latest_payload,
    normalize_calendar,
    rank_subjects,
)
from .models import RankedSubject
from .storage import HotStorage, write_latest_json


class CalendarSource(Protocol):
    def fetch_calendar(self) -> list[dict]: ...


@dataclass(frozen=True, slots=True)
class RunResult:
    snapshot_date: str
    fetched_at: str
    candidate_count: int
    top: list[RankedSubject]
    persisted: bool
    db_path: Path
    latest_json_path: Path


def run_once(
    config: AppConfig,
    client: CalendarSource,
    *,
    now: datetime | None = None,
    persist: bool = True,
) -> RunResult:
    """执行一轮；persist=False 时只抓取、排序并返回结果（dry-run）。"""
    raw_calendar = client.fetch_calendar()
    subjects = normalize_calendar(raw_calendar)
    if not subjects:
        raise NormalizationError("响应结构有效，但没有找到 type=2 且带有效 id 的动画条目")

    ranked_all = rank_subjects(subjects)
    current_time = now if now is not None else datetime.now(SHANGHAI_TZ)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=SHANGHAI_TZ)
    else:
        current_time = current_time.astimezone(SHANGHAI_TZ)

    snapshot_date = current_time.date().isoformat()
    fetched_at = current_time.isoformat(timespec="seconds")
    top_n = config.hot.top_n
    top = ranked_all[:top_n]

    if persist:
        payload = build_latest_payload(
            snapshot_date=snapshot_date,
            fetched_at=fetched_at,
            ranked_all=ranked_all,
            top_n=top_n,
        )
        with HotStorage(config.hot.db_path) as storage:
            saved = storage.save_snapshot(snapshot_date, fetched_at, ranked_all)
            if saved != len(ranked_all):
                raise RuntimeError(f"SQLite 写入数量异常：期望 {len(ranked_all)}，实际 {saved}")
        write_latest_json(payload, config.hot.latest_json_path)

    return RunResult(
        snapshot_date=snapshot_date,
        fetched_at=fetched_at,
        candidate_count=len(ranked_all),
        top=top,
        persisted=persist,
        db_path=config.hot.db_path,
        latest_json_path=config.hot.latest_json_path,
    )
