from datetime import datetime

from bangumi_reminder.client import BangumiNetworkError
from bangumi_reminder.config import (
    AppConfig,
    HotConfig,
    HttpConfig,
    ProgressConfig,
    RenderConfig,
    ServerChanConfig,
)
from bangumi_reminder.hot import SHANGHAI_TZ
from bangumi_reminder.notifications import NotificationError
from bangumi_reminder.progress_pipeline import run_progress_once
from bangumi_reminder.progress_store import ProgressStore

NOW = datetime(2026, 12, 31, 9, 0, tzinfo=SHANGHAI_TZ)


def make_config(tmp_path, tracked=(101,), interval=0.0):
    return AppConfig(
        http=HttpConfig(
            base_url="https://api.example.test",
            timeout_seconds=10,
            max_retries=0,
            backoff_seconds=0,
            user_agent="unit-test/1.0",
            trust_env_proxy=False,
        ),
        hot=HotConfig(
            top_n=3,
            db_path=tmp_path / "data" / "bangumi.db",
            latest_json_path=tmp_path / "data" / "latest_hot.json",
        ),
        render=RenderConfig(
            monthly_output_path=tmp_path / "output" / "monthly_top10.png",
            update_output_path=tmp_path / "output" / "update_notification.png",
            image_timeout_seconds=5,
            detail_request_interval_seconds=0,
            bold_font_path=None,
            regular_font_path=None,
        ),
        progress=ProgressConfig(tracked_subjects=tuple(tracked), request_interval_seconds=interval),
        notify=ServerChanConfig(
            enabled=True,
            key_env="UNIT_TEST_SCT_KEY",
            api_base_url="https://sctapi.example.test",
            timeout_seconds=5,
            channel="",
        ),
        source_path=tmp_path / "config.yaml",
    )


def subject(sid, name_cn, eps=12):
    return {"id": sid, "name": f"Original {sid}", "name_cn": name_cn, "eps": eps}


def ep(eid, sort, airdate="", title=""):
    return {
        "id": eid,
        "type": 0,
        "sort": sort,
        "airdate": airdate,
        "name": f"Episode {eid}",
        "name_cn": title,
    }


class FakeProgressClient:
    def __init__(self):
        self.subjects = {}
        self.episodes = {}
        self.fail_ids = set()
        self.calls = []

    def add(self, sid, title, episodes, eps=12):
        self.subjects[sid] = subject(sid, title, eps)
        self.episodes[sid] = list(episodes)

    def fetch_subject(self, subject_id):
        self.calls.append(("subject", subject_id))
        if subject_id in self.fail_ids:
            raise BangumiNetworkError("simulated network down")
        return self.subjects[subject_id]

    def fetch_episodes(self, subject_id):
        self.calls.append(("episodes", subject_id))
        if subject_id in self.fail_ids:
            raise BangumiNetworkError("simulated network down")
        return self.episodes[subject_id]


class FakeNotifier:
    def __init__(self, fail=False):
        self.fail = fail
        self.calls = []

    def send(self, title, desp):
        self.calls.append((title, desp))
        if self.fail:
            raise NotificationError("simulated SendKey failure")


def default_client():
    client = FakeProgressClient()
    client.add(
        101,
        "示例阿尔法",
        [ep(1, 1, "2026-12-20", "第一话"), ep(2, 2, "2026-12-27", "第二话"), ep(3, 3, "2027-01-03", "第三话")],
    )
    return client


def handle_ids(tmp_path, sid=101):
    with ProgressStore(tmp_path / "data" / "bangumi.db") as store:
        return store.get_handled_episode_ids(sid)


def test_first_run_baselines_and_does_not_notify_existing_episodes(tmp_path):
    client = default_client()
    notifier = FakeNotifier()
    result = run_progress_once(make_config(tmp_path), client, notifier=notifier, now=NOW)
    assert result.baseline_subject_ids == (101,)
    assert result.events == ()
    assert result.notification_status == "not_needed"
    assert notifier.calls == []
    assert handle_ids(tmp_path) == {1, 2}
    with ProgressStore(tmp_path / "data" / "bangumi.db") as store:
        state = store.get_progress_state(101)
        assert state["aired_count"] == 2
        assert state["latest_aired_sort"] == 2.0
        assert state["last_notified_at"] is None


def test_new_aired_episode_sends_once_and_is_deduplicated(tmp_path):
    client = default_client()
    config = make_config(tmp_path)
    notifier = FakeNotifier()
    run_progress_once(config, client, notifier=notifier, now=NOW)

    # 第三话原本 2027-01-03 播出；时间仍是 12-31，但模拟数据源把它更新为今天已播。
    client.episodes[101][2]["airdate"] = "2026-12-31"
    result = run_progress_once(config, client, notifier=notifier, now=NOW)
    assert result.notification_status == "sent"
    assert len(result.events) == 1
    assert [x.episode_id for x in result.events[0].new_episodes] == [3]
    assert len(notifier.calls) == 1
    title, desp = notifier.calls[0]
    assert title == "追番更新｜示例阿尔法 更新至第 3 话"
    assert "https://bgm.tv/ep/3" in desp
    assert handle_ids(tmp_path) == {1, 2, 3}
    with ProgressStore(tmp_path / "data" / "bangumi.db") as store:
        assert store.get_progress_state(101)["last_notified_at"] == "2026-12-31T09:00:00+08:00"
        row = store.connection.execute(
            "SELECT notified_at FROM progress_episodes WHERE episode_id=3"
        ).fetchone()
        assert row["notified_at"] == "2026-12-31T09:00:00+08:00"
        baseline_row = store.connection.execute(
            "SELECT notified_at FROM progress_episodes WHERE episode_id=1"
        ).fetchone()
        assert baseline_row["notified_at"] is None

    # 同样的数据再次检查：没有新集，不再调用 Server酱。
    again = run_progress_once(config, client, notifier=notifier, now=NOW)
    assert again.notification_status == "not_needed"
    assert again.events == ()
    assert len(notifier.calls) == 1


def test_missing_key_keeps_event_pending_until_next_run_with_notifier(tmp_path):
    client = default_client()
    config = make_config(tmp_path)
    run_progress_once(config, client, notifier=None, now=NOW)
    client.episodes[101][2]["airdate"] = "2026-12-31"

    pending = run_progress_once(config, client, notifier=None, now=NOW)
    assert pending.notification_status == "disabled"
    assert "UNIT_TEST_SCT_KEY" in pending.notification_detail
    assert handle_ids(tmp_path) == {1, 2}  # 没发成功，不标 handled
    with ProgressStore(tmp_path / "data" / "bangumi.db") as store:
        row = store.connection.execute(
            "SELECT handled_at, notified_at FROM progress_episodes WHERE episode_id=3"
        ).fetchone()
        assert row["handled_at"] is None and row["notified_at"] is None

    # 下一次配置了 Key：上轮未发送的同一集被补发，成功后标记。
    notifier = FakeNotifier()
    sent = run_progress_once(config, client, notifier=notifier, now=NOW)
    assert sent.notification_status == "sent"
    assert [x.episode_id for x in sent.events[0].new_episodes] == [3]
    assert len(notifier.calls) == 1
    assert handle_ids(tmp_path) == {1, 2, 3}


def test_failed_push_retries_next_run_without_duplicate_after_success(tmp_path):
    client = default_client()
    config = make_config(tmp_path)
    run_progress_once(config, client, now=NOW)
    client.episodes[101][2]["airdate"] = "2026-12-31"

    failed_notifier = FakeNotifier(fail=True)
    failed = run_progress_once(config, client, notifier=failed_notifier, now=NOW)
    assert failed.notification_status == "failed"
    assert "simulated SendKey failure" in failed.notification_detail
    assert handle_ids(tmp_path) == {1, 2}

    ok_notifier = FakeNotifier()
    sent = run_progress_once(config, client, notifier=ok_notifier, now=NOW)
    assert sent.notification_status == "sent"
    assert len(ok_notifier.calls) == 1
    assert handle_ids(tmp_path) == {1, 2, 3}
    run_progress_once(config, client, notifier=ok_notifier, now=NOW)
    assert len(ok_notifier.calls) == 1


def test_multiple_subjects_are_aggregated_into_one_api_call(tmp_path):
    client = FakeProgressClient()
    client.add(101, "示例阿尔法", [ep(1, 1, "2026-12-20")])
    client.add(202, "示例贝塔", [ep(11, 1, "2026-12-27")])
    config = make_config(tmp_path, tracked=(101, 202))
    run_progress_once(config, client, now=NOW)

    client.episodes[101].extend([ep(2, 2, "2026-12-30"), ep(3, 3, "2026-12-31")])
    client.episodes[202].append(ep(12, 2, "2026-12-31"))
    notifier = FakeNotifier()
    result = run_progress_once(config, client, notifier=notifier, now=NOW)
    assert result.notification_status == "sent"
    assert len(result.events) == 2
    assert len(notifier.calls) == 1
    title, desp = notifier.calls[0]
    assert title == "追番更新｜2 部动画、共 3 集更新"
    assert "示例阿尔法" in desp and "示例贝塔" in desp
    assert handle_ids(tmp_path, 101) == {1, 2, 3}
    assert handle_ids(tmp_path, 202) == {11, 12}


def test_one_subject_failure_does_not_block_other_subject_notification(tmp_path):
    client = FakeProgressClient()
    client.add(101, "示例阿尔法", [ep(1, 1, "2026-12-20")])
    client.add(202, "示例贝塔", [ep(11, 1, "2026-12-20")])
    config = make_config(tmp_path, tracked=(101, 202))
    run_progress_once(config, client, now=NOW)

    client.episodes[101].append(ep(2, 2, "2026-12-31"))
    client.fail_ids.add(202)
    notifier = FakeNotifier()
    result = run_progress_once(config, client, notifier=notifier, now=NOW)
    assert result.notification_status == "sent"
    assert [sid for sid, _ in result.failures] == [202]
    assert len(notifier.calls) == 1
    assert handle_ids(tmp_path, 101) == {1, 2}
    assert handle_ids(tmp_path, 202) == {11}  # 失败作品保留原有状态


def test_dry_run_reads_existing_baseline_and_reports_event_without_writes_or_send(tmp_path):
    client = default_client()
    config = make_config(tmp_path)
    run_progress_once(config, client, now=NOW)
    client.episodes[101][2]["airdate"] = "2026-12-31"
    notifier = FakeNotifier()

    result = run_progress_once(config, client, notifier=notifier, persist=False, now=NOW)
    assert result.notification_status == "dry_run"
    assert len(result.events) == 1
    assert [x.episode_id for x in result.events[0].new_episodes] == [3]
    assert notifier.calls == []
    assert handle_ids(tmp_path) == {1, 2}
    with ProgressStore(tmp_path / "data" / "bangumi.db") as store:
        assert store.connection.execute("SELECT COUNT(*) FROM progress_episodes").fetchone()[0] == 2


def test_empty_watchlist_skips_all_requests(tmp_path):
    client = FakeProgressClient()
    result = run_progress_once(make_config(tmp_path, tracked=()), client, now=NOW)
    assert result.tracked_count == 0
    assert result.notification_status == "not_needed"
    assert client.calls == []
    assert not (tmp_path / "data" / "bangumi.db").exists()
