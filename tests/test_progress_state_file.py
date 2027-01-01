import json
from datetime import date

import pytest

from bangumi_reminder.models import ProgressEvent, SubjectInfo
from bangumi_reminder.progress import build_aired_progress, normalize_episodes
from bangumi_reminder.progress_state_file import (
    ProgressStateFileError,
    export_progress_state,
    import_progress_state,
)
from bangumi_reminder.progress_store import ProgressStore


def progress(episodes, caption):
    raw = [
        {"id": i, "type": 0, "sort": i, "airdate": airdate, "name_cn": f"{caption}{i}"}
        for i, airdate in episodes
    ]
    info = SubjectInfo(101, "Alpha", "示例阿尔法", 12)
    return build_aired_progress(info, normalize_episodes(raw), date(2026, 12, 31))


def test_export_import_roundtrip_including_pending_and_notified(tmp_path):
    db1 = tmp_path / "one.sqlite"
    state_file = tmp_path / "state" / "progress.json"
    with ProgressStore(db1) as store:
        baseline = progress([(1, "2026-12-20"), (2, "2026-12-27")], "基线")
        store.save_baseline(baseline, "2026-12-31T09:00:00+08:00")
        later = progress(
            [(1, "2026-12-20"), (2, "2026-12-27"), (3, "2026-12-31"), (4, "2027-01-07")],
            "新集",
        )
        # 第4集在 12-31 尚未播出，所以当前已播只有 1,2,3；保存后 3 为待通知。
        store.save_progress_snapshot(later, "2026-12-31T10:00:00+08:00")
        event_ep = later.aired[-1]
        assert event_ep.episode_id == 3
        store.mark_notified([ProgressEvent(later, (event_ep,))], "2026-12-31T10:01:00+08:00")
        exported = export_progress_state(store, state_file)
        assert exported["schema_version"] == 1
        original_state = store.get_progress_state(101)
        original_handled = store.get_handled_episode_ids(101)

    raw = json.loads(state_file.read_text(encoding="utf-8"))
    assert raw["schema_version"] == 1
    assert raw["progress_state"][0]["subject_id"] == 101
    assert [r["episode_id"] for r in raw["progress_episodes"]] == [1, 2, 3]
    assert raw["progress_episodes"][2]["notified_at"] == "2026-12-31T10:01:00+08:00"

    db2 = tmp_path / "two.sqlite"
    with ProgressStore(db2) as fresh:
        assert import_progress_state(fresh, state_file) == (1, 3)
        restored = fresh.get_progress_state(101)
        assert restored["aired_count"] == original_state["aired_count"] == 3
        assert restored["latest_aired_episode_id"] == original_state["latest_aired_episode_id"] == 3
        assert restored["last_notified_at"] == original_state["last_notified_at"]
        assert fresh.get_handled_episode_ids(101) == original_handled == {1, 2, 3}
        rows = fresh.connection.execute(
            "SELECT episode_id, first_seen_at, last_seen_at, notified_at FROM progress_episodes ORDER BY episode_id"
        ).fetchall()
        assert rows[2]["first_seen_at"] == "2026-12-31T10:00:00+08:00"
        assert rows[0]["notified_at"] is None


def test_import_missing_returns_zero_and_does_not_modify(tmp_path):
    with ProgressStore(tmp_path / "db.sqlite") as store:
        assert import_progress_state(store, tmp_path / "missing.json") == (0, 0)
        assert store.get_progress_state(101) is None


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("not json", "无法读取"),
        ("[]", "顶层必须是对象"),
        ('{"schema_version": 2, "progress_state": [], "progress_episodes": []}', "版本"),
        ('{"schema_version": 1, "progress_state": {}, "progress_episodes": []}', "progress_state"),
        ('{"schema_version": 1, "progress_state": [{}], "progress_episodes": []}', "缺少字段"),
        ('{"schema_version": 1, "progress_state": [], "progress_episodes": ["bad"]}', "必须是对象"),
    ],
)
def test_import_corrupt_state_raises_instead_of_silently_resetting(tmp_path, content, message):
    path = tmp_path / "state.json"
    path.write_text(content, encoding="utf-8")
    with ProgressStore(tmp_path / "db.sqlite") as store:
        with pytest.raises(ProgressStateFileError, match=message):
            import_progress_state(store, path)
