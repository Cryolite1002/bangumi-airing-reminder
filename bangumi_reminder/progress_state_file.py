"""追番进度状态的 JSON 快照：用于 GitHub Actions 跨机器持久化。"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from .hot import SHANGHAI_TZ
from .progress_store import ProgressStore

SCHEMA_VERSION = 1

STATE_COLUMNS = [
    "subject_id",
    "title",
    "total_episodes",
    "aired_count",
    "latest_aired_episode_id",
    "latest_aired_sort",
    "latest_aired_airdate",
    "next_air_date",
    "next_episode_sort",
    "initialized_at",
    "last_checked_at",
    "last_notified_at",
]

EPISODE_COLUMNS = [
    "subject_id",
    "episode_id",
    "sort",
    "title",
    "airdate",
    "first_seen_at",
    "last_seen_at",
    "handled_at",
    "notified_at",
]


class ProgressStateFileError(ValueError):
    """状态文件无法解析或结构不符合当前版本。"""


def export_progress_state(
    store: ProgressStore,
    output_path: str | Path,
    *,
    exported_at: datetime | None = None,
) -> dict[str, Any]:
    timestamp = exported_at or datetime.now(SHANGHAI_TZ)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=SHANGHAI_TZ)
    state_rows = [
        dict(row)
        for row in store.connection.execute(
            f"SELECT {', '.join(STATE_COLUMNS)} FROM progress_state ORDER BY subject_id"
        ).fetchall()
    ]
    episode_rows = [
        dict(row)
        for row in store.connection.execute(
            f"SELECT {', '.join(EPISODE_COLUMNS)} FROM progress_episodes "
            "ORDER BY subject_id, episode_id"
        ).fetchall()
    ]
    payload = {
        "schema_version": SCHEMA_VERSION,
        "exported_at": timestamp.isoformat(timespec="seconds"),
        "progress_state": state_rows,
        "progress_episodes": episode_rows,
    }
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(path.name + ".tmp")
    temp_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    os.replace(temp_path, path)
    return payload


def _validated_rows(payload: dict[str, Any], key: str, columns: list[str]) -> list[dict[str, Any]]:
    raw_rows = payload.get(key)
    if not isinstance(raw_rows, list):
        raise ProgressStateFileError(f"状态文件字段 {key} 必须是数组")
    result: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_rows):
        if not isinstance(raw, dict):
            raise ProgressStateFileError(f"{key}[{index}] 必须是对象")
        missing = [column for column in columns if column not in raw]
        if missing:
            raise ProgressStateFileError(f"{key}[{index}] 缺少字段: {', '.join(missing)}")
        result.append({column: raw[column] for column in columns})
    return result


def import_progress_state(
    store: ProgressStore,
    input_path: str | Path,
) -> tuple[int, int]:
    """把状态文件 upsert 进 SQLite；返回 (状态条数, 章节条数)。

    文件不存在返回 (0, 0)，让首次运行建立全新基线；文件存在但损坏会抛错，
    而不是静默当成首次运行导致错误通知。
    """
    path = Path(input_path)
    if not path.exists():
        return 0, 0
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ProgressStateFileError(f"无法读取追番状态文件 {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ProgressStateFileError("追番状态文件顶层必须是对象")
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise ProgressStateFileError(
            f"不支持的追番状态文件版本: {payload.get('schema_version')!r}"
        )
    state_rows = _validated_rows(payload, "progress_state", STATE_COLUMNS)
    episode_rows = _validated_rows(payload, "progress_episodes", EPISODE_COLUMNS)

    state_sql = (
        f"INSERT OR REPLACE INTO progress_state ({', '.join(STATE_COLUMNS)}) "
        f"VALUES ({', '.join('?' for _ in STATE_COLUMNS)})"
    )
    episode_sql = (
        f"INSERT OR REPLACE INTO progress_episodes ({', '.join(EPISODE_COLUMNS)}) "
        f"VALUES ({', '.join('?' for _ in EPISODE_COLUMNS)})"
    )
    with store.connection:
        store.connection.executemany(
            state_sql,
            [tuple(row[column] for column in STATE_COLUMNS) for row in state_rows],
        )
        store.connection.executemany(
            episode_sql,
            [tuple(row[column] for column in EPISODE_COLUMNS) for row in episode_rows],
        )
    return len(state_rows), len(episode_rows)
