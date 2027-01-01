from datetime import datetime

from bangumi_reminder import cli
from bangumi_reminder.config import load_config
from bangumi_reminder.hot import SHANGHAI_TZ
from bangumi_reminder.progress_pipeline import run_progress_once
from bangumi_reminder.progress_store import ProgressStore

NOW = datetime(2026, 12, 31, 9, 0, tzinfo=SHANGHAI_TZ)


class CliProgressClient:
    def __init__(self):
        self.episodes = [
            {"id": 1, "type": 0, "sort": 1, "airdate": "2026-12-20", "name_cn": "第一话"},
            {"id": 2, "type": 0, "sort": 2, "airdate": "2027-01-03", "name_cn": "第二话"},
        ]

    def fetch_subject(self, subject_id):
        return {"id": subject_id, "name": "Alpha", "name_cn": "示例阿尔法", "eps": 12}

    def fetch_episodes(self, subject_id):
        return self.episodes


class ClientContext:
    def __init__(self, client):
        self.client = client

    def __enter__(self):
        return self.client

    def __exit__(self, *exc):
        return False


class DummyNotifier:
    def __init__(self):
        self.calls = []
        self.closed = False

    def send(self, title, desp):
        self.calls.append((title, desp))

    def close(self):
        self.closed = True


def write_cli_config(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
http:
  user_agent: "cli-progress-test/1.0"
hot:
  top_n: 3
  db_path: data/test.db
  latest_json_path: data/latest_hot.json
progress:
  tracked_subjects: [101]
  request_interval_seconds: 0
notify:
  serverchan:
    enabled: true
    key_env: "MY_SCT_KEY"
""".strip(),
        encoding="utf-8",
    )
    return path


def test_cli_progress_sends_and_prints_result(tmp_path, monkeypatch, capsys):
    config_path = write_cli_config(tmp_path)
    config = load_config(config_path)
    client = CliProgressClient()
    run_progress_once(config, client, now=NOW)  # 首次基线：已播第 1 话
    client.episodes[1]["airdate"] = "2026-12-31"  # 第 2 话变成已播

    notifier = DummyNotifier()
    monkeypatch.setattr(cli, "BangumiClient", lambda http: ClientContext(client))
    monkeypatch.setattr(cli, "build_serverchan_notifier", lambda notify: notifier)

    code = cli.main(["--config", str(config_path), "--only", "progress"])
    out = capsys.readouterr().out
    assert code == 0
    assert len(notifier.calls) == 1
    assert notifier.closed is True
    assert "===== 追番更新进度 =====" in out
    assert "[已提醒] 示例阿尔法（#101）" in out
    assert "本次新增 1 集：第 2 话「第二话」" in out
    assert "Server酱推送成功" in out
    assert "更新通知图：已生成" in out
    update_png = tmp_path / "output" / "update_notification.png"
    assert update_png.is_file()
    assert "更新图封面占位：1 张 (101,)" in out
    with ProgressStore(config.hot.db_path) as store:
        assert store.get_handled_episode_ids(101) == {1, 2}


def test_cli_progress_without_notifier_reports_pending_and_nonzero(tmp_path, monkeypatch, capsys):
    config_path = write_cli_config(tmp_path)
    config = load_config(config_path)
    client = CliProgressClient()
    run_progress_once(config, client, now=NOW)
    client.episodes[1]["airdate"] = "2026-12-31"

    monkeypatch.setattr(cli, "BangumiClient", lambda http: ClientContext(client))
    monkeypatch.setattr(cli, "build_serverchan_notifier", lambda notify: None)
    code = cli.main(["--config", str(config_path), "--only", "progress"])
    out = capsys.readouterr().out
    assert code == 1
    assert "[发现新集] 示例阿尔法（#101）" in out
    assert "通知结果：发现 1 部作品共 1 集新播出，但 Server酱未启用" in out
    assert "MY_SCT_KEY" in out
    # 即使文字通知未发送成功，待补发的更新也会渲染成通知图。
    assert "更新通知图：已生成" in out
    assert (tmp_path / "output" / "update_notification.png").is_file()
    with ProgressStore(config.hot.db_path) as store:
        assert store.get_handled_episode_ids(101) == {1}


def test_cli_progress_skips_when_watchlist_empty(tmp_path, monkeypatch, capsys):
    path = tmp_path / "config.yaml"
    path.write_text(
        'http: {user_agent: "test/1.0"}\nprogress: {tracked_subjects: []}',
        encoding="utf-8",
    )
    monkeypatch.setattr(cli, "BangumiClient", lambda http: (_ for _ in ()).throw(AssertionError("no network expected")))
    code = cli.main(["--config", str(path), "--only", "progress"])
    out = capsys.readouterr().out
    assert code == 0
    assert "progress.tracked_subjects 为空，已跳过" in out
