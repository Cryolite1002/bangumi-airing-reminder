import json
import sqlite3
from pathlib import Path

import pytest

from bangumi_reminder.hot import normalize_calendar, rank_subjects
from bangumi_reminder.models import RankedSubject
from bangumi_reminder.storage import HotStorage, write_latest_json

FIXTURE = Path(__file__).parent / "fixtures" / "calendar_sample.json"


def ranked_fixture():
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return rank_subjects(normalize_calendar(raw))


def test_save_snapshot_query_top_count_and_history(tmp_path):
    db = tmp_path / "data" / "bangumi.db"
    ranked = ranked_fixture()

    with HotStorage(db) as storage:
        assert storage.save_snapshot("2026-12-30", "2026-12-30T09:00:00+08:00", ranked) == 6
        assert storage.save_snapshot("2026-12-31", "2026-12-31T09:00:00+08:00", ranked) == 6

        assert storage.count_for_date("2026-12-31") == 6
        top3 = storage.get_top("2026-12-31", limit=3)
        assert [x["subject_id"] for x in top3] == [101, 104, 107]
        assert [x["hot_rank"] for x in top3] == [1, 2, 3]
        assert top3[0]["doing"] == 12000
        assert top3[0]["name_cn"] == "示例阿尔法"

        history = storage.get_subject_history(101)
        assert [x["snapshot_date"] for x in history] == ["2026-12-30", "2026-12-31"]
        assert storage.list_snapshot_dates() == ["2026-12-30", "2026-12-31"]
        assert storage.get_top("missing-date") == []


def test_same_day_rerun_replaces_only_that_days_snapshot(tmp_path):
    db = tmp_path / "bangumi.db"
    ranked = ranked_fixture()

    with HotStorage(db) as storage:
        storage.save_snapshot("2026-12-31", "first", ranked)
        storage.save_snapshot("2026-12-30", "other-day", ranked)

        # 同一天更新为只有前两条，旧的第 3~6 名必须被清掉。
        assert storage.save_snapshot("2026-12-31", "second", ranked[:2]) == 2
        assert storage.count_for_date("2026-12-31") == 2
        assert [x["subject_id"] for x in storage.get_top("2026-12-31")] == [101, 104]
        assert storage.get_top("2026-12-31")[0]["fetched_at"] == "second"
        assert storage.count_for_date("2026-12-30") == 6


def test_failed_snapshot_write_rolls_back_delete(tmp_path):
    db = tmp_path / "bangumi.db"
    ranked = ranked_fixture()
    bad = [RankedSubject(rank=1, subject=ranked[0].subject), RankedSubject(rank=1, subject=ranked[1].subject)]

    with HotStorage(db) as storage:
        storage.save_snapshot("2026-12-31", "good", ranked)
        with pytest.raises(sqlite3.IntegrityError):
            storage.save_snapshot("2026-12-31", "bad", bad)
        assert storage.count_for_date("2026-12-31") == 6
        assert storage.get_top("2026-12-31")[0]["fetched_at"] == "good"


def test_write_latest_json_utf8_and_replaces_existing(tmp_path):
    path = tmp_path / "nested" / "latest_hot.json"
    write_latest_json({"title": "示例", "items": []}, path)
    write_latest_json({"title": "更新后", "items": [1]}, path)
    assert json.loads(path.read_text(encoding="utf-8")) == {"title": "更新后", "items": [1]}
    assert not path.with_name(path.name + ".tmp").exists()
