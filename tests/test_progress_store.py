import sqlite3
from datetime import date

import pytest

from bangumi_reminder.models import Episode, ProgressEvent, SubjectInfo
from bangumi_reminder.progress import build_aired_progress, normalize_episodes
from bangumi_reminder.progress_store import ProgressStore

RAW_EPISODES = [
    {"id": 1, "type": 0, "sort": 1, "airdate": "2026-12-20", "name_cn": "第一话"},
    {"id": 2, "type": 0, "sort": 2, "airdate": "2026-12-27", "name_cn": "第二话"},
]


def progress_with(raw_episodes, *, eps=12):
    info = SubjectInfo(101, "Alpha", "示例阿尔法", eps)
    return build_aired_progress(info, normalize_episodes(raw_episodes), date(2026, 12, 31))


def test_baseline_marks_airings_handled_without_marking_notified(tmp_path):
    with ProgressStore(tmp_path / "db.sqlite") as store:
        assert store.get_progress_state(101) is None
        progress = progress_with(RAW_EPISODES)
        store.save_baseline(progress, "2026-12-31T09:00:00+08:00")

        state = store.get_progress_state(101)
        assert state["aired_count"] == 2
        assert state["latest_aired_episode_id"] == 2
        assert state["latest_aired_sort"] == 2.0
        assert state["last_notified_at"] is None
        assert state["initialized_at"] == "2026-12-31T09:00:00+08:00"
        assert store.get_handled_episode_ids(101) == {1, 2}

        rows = store.connection.execute(
            "SELECT episode_id, first_seen_at, handled_at, notified_at "
            "FROM progress_episodes ORDER BY episode_id"
        ).fetchall()
        assert [row["handled_at"] for row in rows] == [
            "2026-12-31T09:00:00+08:00",
            "2026-12-31T09:00:00+08:00",
        ]
        assert [row["notified_at"] for row in rows] == [None, None]


def test_new_episode_stays_pending_until_mark_notified(tmp_path):
    later_raw = RAW_EPISODES + [
        {"id": 3, "type": 0, "sort": 3, "airdate": "2026-12-31", "name_cn": "第三话"}
    ]
    with ProgressStore(tmp_path / "db.sqlite") as store:
        store.save_baseline(progress_with(RAW_EPISODES), "2026-12-31T09:00:00+08:00")
        new_progress = progress_with(later_raw)
        store.save_progress_snapshot(new_progress, "2026-12-31T10:00:00+08:00")

        # 数据库里已经有第 3 集，但它还没被通知，所以不算 handled。
        assert store.get_progress_state(101)["aired_count"] == 3
        assert store.get_handled_episode_ids(101) == {1, 2}
        row = store.connection.execute(
            "SELECT handled_at, notified_at FROM progress_episodes WHERE episode_id=3"
        ).fetchone()
        assert row["handled_at"] is None and row["notified_at"] is None

        event = ProgressEvent(progress=new_progress, new_episodes=(new_progress.aired[-1],))
        store.mark_notified([event], "2026-12-31T10:01:00+08:00")
        assert store.get_handled_episode_ids(101) == {1, 2, 3}
        rows = store.connection.execute(
            "SELECT episode_id, first_seen_at, handled_at, notified_at "
            "FROM progress_episodes ORDER BY episode_id"
        ).fetchall()
        assert rows[0]["notified_at"] is None  # 基线不代表真的发过通知
        assert rows[2]["notified_at"] == "2026-12-31T10:01:00+08:00"
        assert rows[2]["first_seen_at"] == "2026-12-31T10:00:00+08:00"
        assert store.get_progress_state(101)["last_notified_at"] == "2026-12-31T10:01:00+08:00"


def test_readonly_store_reads_existing_state_without_writing(tmp_path):
    db = tmp_path / "db.sqlite"
    with ProgressStore(db) as store:
        store.save_baseline(progress_with(RAW_EPISODES), "t0")
    with ProgressStore(db, readonly=True) as store:
        assert store.get_progress_state(101)["aired_count"] == 2
        assert store.get_handled_episode_ids(101) == {1, 2}
        with pytest.raises(sqlite3.OperationalError):
            store.save_progress_snapshot(progress_with(RAW_EPISODES), "t1")
    with pytest.raises(FileNotFoundError):
        ProgressStore(tmp_path / "missing.sqlite", readonly=True)


def test_missing_progress_tables_in_readonly_hot_only_db_are_treated_as_empty(tmp_path):
    db = tmp_path / "hot.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE daily_hot (x INTEGER)")
    con.commit()
    con.close()
    with ProgressStore(db, readonly=True) as store:
        assert store.get_progress_state(101) is None
        assert store.get_handled_episode_ids(101) == set()
