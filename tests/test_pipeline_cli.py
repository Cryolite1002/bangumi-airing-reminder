import json
from datetime import datetime
from pathlib import Path

import pytest

from bangumi_reminder.cli import main
from bangumi_reminder.config import (
    AppConfig,
    HotConfig,
    HttpConfig,
    ProgressConfig,
    RenderConfig,
    ServerChanConfig,
)
from bangumi_reminder.hot import SHANGHAI_TZ, NormalizationError
from bangumi_reminder.pipeline import run_once

FIXTURE = Path(__file__).parent / "fixtures" / "calendar_sample.json"


class FakeCalendarClient:
    def __init__(self, payload):
        self.payload = payload
        self.calls = 0

    def fetch_calendar(self):
        self.calls += 1
        return self.payload


def make_config(tmp_path, top_n=3):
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
            top_n=top_n,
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
        progress=ProgressConfig(tracked_subjects=(), request_interval_seconds=0),
        notify=ServerChanConfig(
            enabled=True,
            key_env="TEST_SERVERCHAN_KEY",
            api_base_url="https://sctapi.example.test",
            timeout_seconds=5,
            channel="",
        ),
        source_path=tmp_path / "config.yaml",
    )


def fixture_payload():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_run_once_persists_sqlite_and_renderer_json(tmp_path):
    config = make_config(tmp_path)
    client = FakeCalendarClient(fixture_payload())
    now = datetime(2026, 12, 31, 9, 0, 0, tzinfo=SHANGHAI_TZ)

    result = run_once(config, client, now=now, persist=True)
    assert result.snapshot_date == "2026-12-31"
    assert result.fetched_at == "2026-12-31T09:00:00+08:00"
    assert result.candidate_count == 6
    assert result.persisted is True
    assert [x.subject.subject_id for x in result.top] == [101, 104, 107]
    assert client.calls == 1

    assert config.hot.db_path.exists()
    payload = json.loads(config.hot.latest_json_path.read_text(encoding="utf-8"))
    assert payload["snapshot_date"] == "2026-12-31"
    assert payload["candidate_count"] == 6
    assert payload["top_n"] == 3
    assert payload["item_count"] == 3
    assert [x["rank"] for x in payload["items"]] == [1, 2, 3]
    assert payload["items"][0]["display_title"] == "示例阿尔法"

    # 再次运行同一快照：数据库仍只有 6 条，不会重复。
    run_once(config, client, now=now, persist=True)
    from bangumi_reminder.storage import HotStorage

    with HotStorage(config.hot.db_path) as storage:
        assert storage.count_for_date("2026-12-31") == 6
        assert [x["subject_id"] for x in storage.get_top("2026-12-31", 3)] == [101, 104, 107]


def test_dry_run_does_not_create_data_files(tmp_path):
    config = make_config(tmp_path)
    result = run_once(
        config,
        FakeCalendarClient(fixture_payload()),
        now=datetime(2026, 12, 31, 9, 0, tzinfo=SHANGHAI_TZ),
        persist=False,
    )
    assert result.persisted is False
    assert not config.hot.db_path.exists()
    assert not config.hot.latest_json_path.exists()


def test_empty_valid_shape_raises_normalization_error(tmp_path):
    with pytest.raises(NormalizationError):
        run_once(make_config(tmp_path), FakeCalendarClient([]), persist=False)


def test_cli_from_file_dry_run(tmp_path, capsys):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
http:
  user_agent: "cli-test/1.0"
hot:
  top_n: 3
  db_path: data/out.db
  latest_json_path: data/out.json
""".strip(),
        encoding="utf-8",
    )
    code = main(["--config", str(config_path), "--from-file", str(FIXTURE), "--dry-run"])
    out = capsys.readouterr().out
    assert code == 0
    assert "有效候选：6 部动画；展示前 3 名" in out
    assert "1. 示例阿尔法" in out
    assert "dry-run：未写入" in out
    assert not (tmp_path / "data").exists()
