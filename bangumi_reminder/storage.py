"""持久化：SQLite 保存每日全量候选快照，JSON 保存供渲染使用的 Top N。"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from .models import RankedSubject

SCHEMA = """
CREATE TABLE IF NOT EXISTS daily_hot (
    snapshot_date TEXT NOT NULL,
    subject_id    INTEGER NOT NULL,
    hot_rank      INTEGER NOT NULL,
    name          TEXT NOT NULL,
    name_cn       TEXT NOT NULL,
    score         REAL,
    rating_total  INTEGER NOT NULL,
    rating_rank   INTEGER,
    doing         INTEGER NOT NULL,
    collect       INTEGER NOT NULL,
    wish          INTEGER NOT NULL,
    air_date      TEXT NOT NULL,
    air_weekday   INTEGER,
    total_episodes INTEGER,
    cover_url     TEXT NOT NULL,
    fetched_at    TEXT NOT NULL,
    PRIMARY KEY (snapshot_date, subject_id),
    UNIQUE (snapshot_date, hot_rank)
);

CREATE INDEX IF NOT EXISTS idx_daily_hot_subject_date
    ON daily_hot (subject_id, snapshot_date);
"""

INSERT_SQL = """
INSERT INTO daily_hot (
    snapshot_date, subject_id, hot_rank, name, name_cn,
    score, rating_total, rating_rank, doing, collect, wish,
    air_date, air_weekday, total_episodes, cover_url, fetched_at
) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
"""

COLUMNS = (
    "snapshot_date, subject_id, hot_rank, name, name_cn, "
    "score, rating_total, rating_rank, doing, collect, wish, "
    "air_date, air_weekday, total_episodes, cover_url, fetched_at"
)


class HotStorage:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(str(self.db_path))
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript(SCHEMA)
        self.connection.commit()

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> "HotStorage":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def save_snapshot(
        self,
        snapshot_date: str,
        fetched_at: str,
        ranked_all: list[RankedSubject],
    ) -> int:
        """完整替换某一天的快照，重复运行同一天不会产生重复或残留行。

        删除与批量插入位于同一事务；任何一条插入失败都会整体回滚。
        """
        rows = [
            (
                snapshot_date,
                item.subject.subject_id,
                item.rank,
                item.subject.name,
                item.subject.name_cn,
                item.subject.score,
                item.subject.rating_total,
                item.subject.rating_rank,
                item.subject.doing,
                item.subject.collect,
                item.subject.wish,
                item.subject.air_date,
                item.subject.air_weekday,
                item.subject.total_episodes,
                item.subject.cover_url,
                fetched_at,
            )
            for item in ranked_all
        ]
        with self.connection:
            self.connection.execute(
                "DELETE FROM daily_hot WHERE snapshot_date = ?", (snapshot_date,)
            )
            self.connection.executemany(INSERT_SQL, rows)
        return len(rows)

    def count_for_date(self, snapshot_date: str) -> int:
        row = self.connection.execute(
            "SELECT COUNT(*) FROM daily_hot WHERE snapshot_date = ?", (snapshot_date,)
        ).fetchone()
        return int(row[0])

    def get_top(self, snapshot_date: str, limit: int | None = None) -> list[dict[str, Any]]:
        sql = f"""
            SELECT {COLUMNS}
            FROM daily_hot
            WHERE snapshot_date = ?
            ORDER BY hot_rank ASC
        """
        params: list[Any] = [snapshot_date]
        if limit is not None:
            if limit <= 0:
                return []
            sql += " LIMIT ?"
            params.append(int(limit))
        return [dict(row) for row in self.connection.execute(sql, params).fetchall()]

    def get_subject_history(self, subject_id: int) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            f"""
            SELECT {COLUMNS}
            FROM daily_hot
            WHERE subject_id = ?
            ORDER BY snapshot_date ASC
            """,
            (int(subject_id),),
        ).fetchall()
        return [dict(row) for row in rows]

    def list_snapshot_dates(self) -> list[str]:
        rows = self.connection.execute(
            "SELECT DISTINCT snapshot_date FROM daily_hot ORDER BY snapshot_date ASC"
        ).fetchall()
        return [str(row[0]) for row in rows]


def write_latest_json(payload: dict[str, Any], output_path: str | Path) -> Path:
    """原子写入 JSON，避免进程中途结束时留下半个文件。"""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(path.name + ".tmp")
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    temp_path.write_text(text, encoding="utf-8", newline="\n")
    os.replace(temp_path, path)
    return path
