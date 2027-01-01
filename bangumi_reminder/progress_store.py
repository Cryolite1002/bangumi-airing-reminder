"""追番进度的 SQLite 状态：当前进度、已处理章节、通知去重。"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from .models import AiredProgress, ProgressEvent

SCHEMA = """
CREATE TABLE IF NOT EXISTS progress_state (
    subject_id                INTEGER PRIMARY KEY,
    title                     TEXT NOT NULL,
    total_episodes            INTEGER,
    aired_count               INTEGER NOT NULL,
    latest_aired_episode_id   INTEGER,
    latest_aired_sort         REAL,
    latest_aired_airdate      TEXT,
    next_air_date             TEXT,
    next_episode_sort         REAL,
    initialized_at            TEXT NOT NULL,
    last_checked_at           TEXT NOT NULL,
    last_notified_at          TEXT
);

CREATE TABLE IF NOT EXISTS progress_episodes (
    subject_id   INTEGER NOT NULL,
    episode_id   INTEGER NOT NULL,
    sort         REAL,
    title        TEXT NOT NULL,
    airdate      TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    handled_at   TEXT,
    notified_at  TEXT,
    PRIMARY KEY (subject_id, episode_id)
);

CREATE INDEX IF NOT EXISTS idx_progress_episodes_airdate
    ON progress_episodes (subject_id, airdate);
"""

STATE_COLUMNS = (
    "subject_id, title, total_episodes, aired_count, latest_aired_episode_id, "
    "latest_aired_sort, latest_aired_airdate, next_air_date, next_episode_sort, "
    "initialized_at, last_checked_at, last_notified_at"
)


class ProgressStore:
    def __init__(self, db_path: str | Path, *, readonly: bool = False) -> None:
        self.db_path = Path(db_path)
        self.readonly = readonly
        if readonly:
            if not self.db_path.exists():
                raise FileNotFoundError(self.db_path)
            uri = self.db_path.resolve().as_uri() + "?mode=ro"
            self.connection = sqlite3.connect(uri, uri=True)
            self.connection.row_factory = sqlite3.Row
            return

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(str(self.db_path))
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript(SCHEMA)
        self.connection.commit()

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> "ProgressStore":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _state_row(self, progress: AiredProgress, checked_at: str) -> tuple[Any, ...]:
        latest = progress.latest_aired
        next_episode = progress.next_episode
        return (
            progress.subject.subject_id,
            progress.subject.display_title,
            progress.total_episodes,
            progress.aired_count,
            latest.episode_id if latest else None,
            latest.sort if latest else None,
            latest.airdate if latest else None,
            next_episode.airdate if next_episode else None,
            next_episode.sort if next_episode else None,
            checked_at,
            checked_at,
            None,
        )

    def _write_state_and_episodes(self, progress: AiredProgress, checked_at: str) -> None:
        self.connection.execute(
            """
            INSERT INTO progress_state (
                subject_id, title, total_episodes, aired_count,
                latest_aired_episode_id, latest_aired_sort, latest_aired_airdate,
                next_air_date, next_episode_sort,
                initialized_at, last_checked_at, last_notified_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(subject_id) DO UPDATE SET
                title = excluded.title,
                total_episodes = excluded.total_episodes,
                aired_count = excluded.aired_count,
                latest_aired_episode_id = excluded.latest_aired_episode_id,
                latest_aired_sort = excluded.latest_aired_sort,
                latest_aired_airdate = excluded.latest_aired_airdate,
                next_air_date = excluded.next_air_date,
                next_episode_sort = excluded.next_episode_sort,
                last_checked_at = excluded.last_checked_at
            """,
            self._state_row(progress, checked_at),
        )
        episode_rows = [
            (
                progress.subject.subject_id,
                episode.episode_id,
                episode.sort,
                episode.display_title,
                episode.airdate or "",
                checked_at,
                checked_at,
            )
            for episode in progress.aired
        ]
        self.connection.executemany(
            """
            INSERT INTO progress_episodes (
                subject_id, episode_id, sort, title, airdate,
                first_seen_at, last_seen_at, handled_at, notified_at
            ) VALUES (?,?,?,?,?,?,?,NULL,NULL)
            ON CONFLICT(subject_id, episode_id) DO UPDATE SET
                sort = excluded.sort,
                title = excluded.title,
                airdate = excluded.airdate,
                last_seen_at = excluded.last_seen_at
            """,
            episode_rows,
        )

    def save_baseline(self, progress: AiredProgress, checked_at: str) -> None:
        """首次看到某作品：把当前所有已播章节标为已处理，但不记为已通知。"""
        with self.connection:
            self._write_state_and_episodes(progress, checked_at)
            self.connection.execute(
                """
                UPDATE progress_episodes
                SET handled_at = ?
                WHERE subject_id = ? AND handled_at IS NULL
                """,
                (checked_at, progress.subject.subject_id),
            )

    def save_progress_snapshot(self, progress: AiredProgress, checked_at: str) -> None:
        """已有作品：刷新进度快照。新出现的已播章节保持 handled_at=NULL 待通知。"""
        with self.connection:
            self._write_state_and_episodes(progress, checked_at)

    def get_progress_state(self, subject_id: int) -> dict[str, Any] | None:
        try:
            row = self.connection.execute(
                f"SELECT {STATE_COLUMNS} FROM progress_state WHERE subject_id = ?",
                (int(subject_id),),
            ).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return None
            raise
        return dict(row) if row is not None else None

    def get_handled_episode_ids(self, subject_id: int) -> set[int]:
        """回过基线或已经成功通知的章节 ID；handled_at 为空的是待处理新集。"""
        try:
            rows = self.connection.execute(
                """
                SELECT episode_id FROM progress_episodes
                WHERE subject_id = ? AND handled_at IS NOT NULL
                """,
                (int(subject_id),),
            ).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return set()
            raise
        return {int(row[0]) for row in rows}

    def mark_notified(self, events: list[ProgressEvent], notified_at: str) -> None:
        """仅在 Server酱 成功返回后调用：标记章节已处理并记录通知时间。"""
        with self.connection:
            for event in events:
                subject_id = event.progress.subject.subject_id
                for episode in event.new_episodes:
                    self.connection.execute(
                        """
                        UPDATE progress_episodes
                        SET handled_at = COALESCE(handled_at, ?),
                            notified_at = COALESCE(notified_at, ?)
                        WHERE subject_id = ? AND episode_id = ?
                        """,
                        (notified_at, notified_at, subject_id, episode.episode_id),
                    )
                self.connection.execute(
                    "UPDATE progress_state SET last_notified_at = ? WHERE subject_id = ?",
                    (notified_at, subject_id),
                )
