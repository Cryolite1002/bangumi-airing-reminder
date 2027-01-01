import json
import shutil
from pathlib import Path

from bangumi_reminder import cli
from bangumi_reminder.config import load_config
from bangumi_reminder.progress_store import ProgressStore
from bangumi_reminder.publish import ImagePublishError

FIXTURE = Path(__file__).parent / "fixtures" / "calendar_sample.json"


class ContextClient:
    def __init__(self, client):
        self.client = client

    def __enter__(self):
        return self.client

    def __exit__(self, *exc):
        return False


class FakeProgressClient:
    def __init__(self):
        self.episodes = [
            {"id": 1, "type": 0, "sort": 1, "airdate": "2020-01-01", "name_cn": "第一话"},
            {"id": 2, "type": 0, "sort": 2, "airdate": "2020-01-02", "name_cn": "第二话"},
        ]

    def fetch_subject(self, sid):
        return {
            "id": sid,
            "name": "Alpha",
            "name_cn": "示例阿尔法",
            "eps": 12,
            "summary": "这是一段用于测试的真实结构化简介，验证更新通知图在 Actions 发布流程中生成并带图推送。",
            "rating": {"score": 8.6},
            "images": {},
        }

    def fetch_episodes(self, sid):
        return self.episodes


class FakeHotClient:
    def __init__(self):
        self.calendar = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def fetch_calendar(self):
        return self.calendar

    def fetch_subject(self, sid):
        return {
            "id": sid,
            "name": f"Original {sid}",
            "name_cn": f"示例动画{sid}",
            "eps": 12,
            "tags": [{"name": "奇幻"}, {"name": "冒险"}],
            "images": {},
        }


class FakeNotifier:
    def __init__(self):
        self.calls = []
        self.closed = False

    def send(self, title, desp):
        self.calls.append((title, desp))

    def close(self):
        self.closed = True


class FakePublisher:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.publish_calls = []
        self.commit_calls = []
        self.fail_publish = False

    def publish_images(self, paths, message):
        if self.fail_publish:
            raise ImagePublishError("simulated push failure")
        resolved = [Path(p).resolve() for p in paths]
        self.publish_calls.append((resolved, message))
        return {
            p: f"https://raw.githubusercontent.com/testowner/testrepo/sha{len(self.publish_calls)}/{p.relative_to(self.root).as_posix()}"
            for p in resolved
        }

    def commit_and_push(self, paths, message):
        resolved = [Path(p).resolve() for p in paths]
        self.commit_calls.append((resolved, message))
        return f"state-sha-{len(self.commit_calls)}"


class FakeCoverLoader:
    def __init__(self, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def fetch(self, url):
        return None


def write_progress_config(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
http:
  user_agent: "publish-test/1.0"
hot:
  top_n: 3
  db_path: data/test.db
  latest_json_path: data/latest_hot.json
render:
  update_output_path: output/update_notification.png
  detail_request_interval_seconds: 0
progress:
  tracked_subjects: [101]
  request_interval_seconds: 0
state:
  progress_state_path: state/progress.json
notify:
  monthly:
    enabled: false
  serverchan:
    key_env: "SCT_TEST_KEY"
""".strip(),
        encoding="utf-8",
    )
    return path


def test_actions_publish_flow_renders_uploads_sends_with_image_then_persists_notified(tmp_path, monkeypatch, capsys):
    config_path = write_progress_config(tmp_path)
    config = load_config(config_path)
    client = FakeProgressClient()
    notifier = FakeNotifier()
    publisher = FakePublisher(tmp_path)
    waited = []
    monkeypatch.setattr(cli, "BangumiClient", lambda http: ContextClient(client))
    monkeypatch.setattr(cli, "build_serverchan_notifier", lambda notify: notifier)
    monkeypatch.setattr(cli, "GitRawPublisher", lambda root: publisher)
    monkeypatch.setattr(cli, "CoverLoader", FakeCoverLoader)
    monkeypatch.setattr(cli, "wait_for_public_url", lambda url, **kw: waited.append(url) or True)

    # 第一次：全新机器；建基线、导出状态并提交，但没有更新图/推送。
    first = cli.main(["--config", str(config_path), "--only", "progress", "--publish-images"])
    first_out = capsys.readouterr().out
    assert first == 0
    assert notifier.calls == []
    assert publisher.publish_calls == []
    assert len(publisher.commit_calls) == 1
    state_path = config.state.progress_state_path
    assert state_path.is_file()
    assert publisher.commit_calls[0][0] == [state_path.resolve()]
    first_state = json.loads(state_path.read_text(encoding="utf-8"))
    assert [e["handled_at"] is not None for e in first_state["progress_episodes"]] == [True, True]
    assert all(e["notified_at"] is None for e in first_state["progress_episodes"])
    assert "状态文件：已导出 1 部作品、2 个章节" in first_out

    # 模拟 GitHub Actions 第二天：data/ 全部丢失，只剩仓库里提交的 state/progress.json。
    shutil.rmtree(tmp_path / "data")
    assert not config.hot.db_path.exists()
    client.episodes.append(
        {"id": 3, "type": 0, "sort": 3, "airdate": "2020-01-03", "name_cn": "第三话"}
    )
    notifier2 = FakeNotifier()
    publisher2 = FakePublisher(tmp_path)
    monkeypatch.setattr(cli, "build_serverchan_notifier", lambda notify: notifier2)
    monkeypatch.setattr(cli, "GitRawPublisher", lambda root: publisher2)

    second = cli.main(["--config", str(config_path), "--only", "progress", "--publish-images"])
    out = capsys.readouterr().out
    assert second == 0
    assert "状态恢复：从" in out and "导入 1 部作品、2 个已播章节" in out
    assert len(publisher2.publish_calls) == 1
    published_paths, _ = publisher2.publish_calls[0]
    assert published_paths == [config.render.update_output_path.resolve()]
    assert config.render.update_output_path.is_file()
    image_url = (
        "https://raw.githubusercontent.com/testowner/testrepo/sha1/output/update_notification.png"
    )
    assert waited[-1] == image_url
    assert len(notifier2.calls) == 1
    title, desp = notifier2.calls[0]
    assert title == "追番更新｜示例阿尔法 更新至第 3 话"
    assert f"![追番更新通知图]({image_url})" in desp
    assert "### 示例阿尔法" in desp
    assert f"公开图片：{image_url}" in out and "Server酱带图推送成功" in out
    # 成功推送之后才导出"已通知"状态并提交回仓库。
    assert len(publisher2.commit_calls) == 1
    assert publisher2.commit_calls[0][0] == [state_path.resolve()]
    second_state = json.loads(state_path.read_text(encoding="utf-8"))
    ep3 = next(e for e in second_state["progress_episodes"] if e["episode_id"] == 3)
    assert ep3["handled_at"] is not None and ep3["notified_at"] is not None
    with ProgressStore(config.hot.db_path) as store:
        assert store.get_handled_episode_ids(101) == {1, 2, 3}

    # 第三次同一天无新集：不重复发消息，但仍提交最后检查时间（状态变化）。
    third_publisher = FakePublisher(tmp_path)
    monkeypatch.setattr(cli, "GitRawPublisher", lambda root: third_publisher)
    third = cli.main(["--config", str(config_path), "--only", "progress", "--publish-images"])
    capsys.readouterr()
    assert third == 0
    assert len(notifier2.calls) == 1
    assert third_publisher.publish_calls == []


def test_publish_failure_does_not_send_or_mark_handled_then_next_run_retries(tmp_path, monkeypatch, capsys):
    config_path = write_progress_config(tmp_path)
    config = load_config(config_path)
    client = FakeProgressClient()
    notifier = FakeNotifier()
    publisher = FakePublisher(tmp_path)
    monkeypatch.setattr(cli, "BangumiClient", lambda http: ContextClient(client))
    monkeypatch.setattr(cli, "build_serverchan_notifier", lambda notify: notifier)
    monkeypatch.setattr(cli, "GitRawPublisher", lambda root: publisher)
    monkeypatch.setattr(cli, "CoverLoader", FakeCoverLoader)
    monkeypatch.setattr(cli, "wait_for_public_url", lambda url, **kw: True)
    cli.main(["--config", str(config_path), "--only", "progress", "--publish-images"])
    capsys.readouterr()
    client.episodes.append(
        {"id": 3, "type": 0, "sort": 3, "airdate": "2020-01-03", "name_cn": "第三话"}
    )
    publisher.fail_publish = True
    code = cli.main(["--config", str(config_path), "--only", "progress", "--publish-images"])
    out = capsys.readouterr().out
    assert code == 1
    assert notifier.calls == []
    assert "图片发布错误" not in out  # 错误写 stderr
    state = json.loads(config.state.progress_state_path.read_text(encoding="utf-8"))
    ep3 = next(e for e in state["progress_episodes"] if e["episode_id"] == 3)
    assert ep3["handled_at"] is None and ep3["notified_at"] is None

    publisher.fail_publish = False
    retry = cli.main(["--config", str(config_path), "--only", "progress", "--publish-images"])
    capsys.readouterr()
    assert retry == 0
    assert len(notifier.calls) == 1
    assert "![追番更新通知图](" in notifier.calls[0][1]


def test_hot_monthly_publish_sends_markdown_image_when_cadence_due(tmp_path, monkeypatch, capsys):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        f"""
http:
  user_agent: "publish-test/1.0"
hot:
  top_n: 3
  db_path: data/hot.db
  latest_json_path: data/hot.json
render:
  monthly_output_path: output/monthly_top10.png
  update_output_path: output/update_notification.png
  detail_request_interval_seconds: 0
progress:
  tracked_subjects: []
notify:
  monthly:
    enabled: true
    cadence: daily
  serverchan:
    key_env: "SCT_TEST_KEY"
""".strip(),
        encoding="utf-8",
    )
    config = load_config(config_path)
    notifier = FakeNotifier()
    publisher = FakePublisher(tmp_path)
    waited = []
    monkeypatch.setattr(cli, "BangumiClient", lambda http: ContextClient(FakeHotClient()))
    monkeypatch.setattr(cli, "build_serverchan_notifier", lambda notify: notifier)
    monkeypatch.setattr(cli, "GitRawPublisher", lambda root: publisher)
    monkeypatch.setattr(cli, "CoverLoader", FakeCoverLoader)
    monkeypatch.setattr(cli, "wait_for_public_url", lambda url, **kw: waited.append(url) or True)
    code = cli.main(["--config", str(config_path), "--only", "hot", "--publish-images"])
    captured = capsys.readouterr()
    out = captured.out
    assert code == 0, f"stdout:\n{out}\nstderr:\n{captured.err}"
    assert config.render.monthly_output_path.is_file()
    assert len(publisher.publish_calls) == 1
    assert publisher.publish_calls[0][0] == [config.render.monthly_output_path.resolve()]
    url = "https://raw.githubusercontent.com/testowner/testrepo/sha1/output/monthly_top10.png"
    assert waited == [url]
    assert len(notifier.calls) == 1
    title, desp = notifier.calls[0]
    assert title.startswith("本月热门 Top10｜")
    assert f"![本月热门 Top10]({url})" in desp
    assert "月卡推送：sent" in out
    assert "封面占位：3 张" in out
