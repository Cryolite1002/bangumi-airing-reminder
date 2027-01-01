from pathlib import Path

import pytest

from bangumi_reminder.config import ConfigError, load_config


def write_config(tmp_path, text):
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_config_defaults_and_relative_paths_resolve_against_config_dir(tmp_path):
    path = write_config(
        tmp_path,
        """
http:
  user_agent: "test-agent/1.0"
hot:
  top_n: 5
  db_path: output/hot.db
  latest_json_path: output/latest.json
""".strip(),
    )
    config = load_config(path)
    assert config.http.base_url == "https://api.bgm.tv"
    assert config.http.timeout_seconds == 20.0
    assert config.http.max_retries == 3
    assert config.http.trust_env_proxy is True
    assert config.hot.top_n == 5
    assert config.hot.db_path == (tmp_path / "output" / "hot.db").resolve()
    assert config.hot.latest_json_path == (tmp_path / "output" / "latest.json").resolve()
    assert config.render.monthly_output_path == (tmp_path / "output" / "monthly_top10.png").resolve()
    assert config.render.update_output_path == (tmp_path / "output" / "update_notification.png").resolve()
    assert config.render.image_timeout_seconds == 12.0
    assert config.render.detail_request_interval_seconds == 0.25
    assert config.render.bold_font_path is None
    assert config.render.regular_font_path is None
    assert config.monthly_notify.enabled is True
    assert config.monthly_notify.cadence == "weekly"
    assert config.state.progress_state_path == (tmp_path / "state" / "progress.json").resolve()


@pytest.mark.parametrize(
    ("snippet", "message"),
    [
        ('http: {user_agent: ""}', "user_agent"),
        ('http: {user_agent: ok}\nhot: {top_n: 0}', "top_n"),
        ('http: {user_agent: ok, timeout_seconds: 0}', "timeout_seconds"),
        ('http: {user_agent: ok, base_url: "ftp://x"}', "base_url"),
    ],
)
def test_config_rejects_invalid_values(tmp_path, snippet, message):
    path = write_config(tmp_path, snippet)
    with pytest.raises(ConfigError, match=message):
        load_config(path)


def test_missing_config_file_is_config_error(tmp_path):
    with pytest.raises(ConfigError, match="无法读取"):
        load_config(tmp_path / "missing.yaml")


def test_progress_and_notify_defaults_and_tracked_subject_deduplication(tmp_path):
    path = write_config(
        tmp_path,
        """
http:
  user_agent: "test-agent/1.0"
progress:
  tracked_subjects: [101, 202, 101]
notify:
  serverchan:
    key_env: MY_KEY_ENV
    channel: wechat
""".strip(),
    )
    config = load_config(path)
    assert config.progress.tracked_subjects == (101, 202)
    assert config.progress.request_interval_seconds == 1.0
    assert config.notify.enabled is True
    assert config.notify.key_env == "MY_KEY_ENV"
    assert config.notify.api_base_url == "https://sctapi.ftqq.com"
    assert config.notify.timeout_seconds == 15.0
    assert config.notify.channel == "wechat"


@pytest.mark.parametrize("bad_value", ["-1", "true", '"101"', "[101, -2]", '["101"]', "{}"])
def test_config_rejects_invalid_tracked_subjects(tmp_path, bad_value):
    path = write_config(
        tmp_path,
        f'http: {{user_agent: ok}}\nprogress: {{tracked_subjects: {bad_value}}}',
    )
    with pytest.raises(ConfigError, match="tracked_subjects"):
        load_config(path)


@pytest.mark.parametrize(
    ("snippet", "message"),
    [
        ("http: {user_agent: ok}\nnotify: {serverchan: {enabled: 1}}", "enabled"),
        ("http: {user_agent: ok}\nnotify: {serverchan: {key_env: ''}}", "key_env"),
        ("http: {user_agent: ok}\nnotify: {serverchan: {api_base_url: ftp://x}}", "api_base_url"),
        ("http: {user_agent: ok}\nprogress: {request_interval_seconds: -1}", "request_interval_seconds"),
    ],
)
def test_config_rejects_invalid_progress_and_notify_values(tmp_path, snippet, message):
    with pytest.raises(ConfigError, match=message):
        load_config(write_config(tmp_path, snippet))


def test_render_paths_resolve_relative_to_config_and_validate_number(tmp_path):
    path = write_config(
        tmp_path,
        """
http: {user_agent: ok}
render:
  monthly_output_path: pictures/hot.png
  image_timeout_seconds: 0
""".strip(),
    )
    with pytest.raises(ConfigError, match="image_timeout_seconds"):
        load_config(path)
    path.write_text(
        """
http: {user_agent: ok}
render:
  monthly_output_path: pictures/hot.png
  bold_font_path: fonts/bold.ttf
""".strip(),
        encoding="utf-8",
    )
    config = load_config(path)
    assert config.render.monthly_output_path == (tmp_path / "pictures" / "hot.png").resolve()
    assert config.render.update_output_path == (tmp_path / "output" / "update_notification.png").resolve()
    assert config.render.bold_font_path == (tmp_path / "fonts" / "bold.ttf").resolve()
    assert config.render.regular_font_path is None


def test_monthly_notify_and_state_path_can_be_configured(tmp_path):
    path = write_config(
        tmp_path,
        """
http: {user_agent: ok}
state:
  progress_state_path: custom/progress.json
notify:
  monthly:
    enabled: false
    cadence: month_first
""".strip(),
    )
    config = load_config(path)
    assert config.monthly_notify.enabled is False
    assert config.monthly_notify.cadence == "month_first"
    assert config.state.progress_state_path == (tmp_path / "custom" / "progress.json").resolve()
    bad = write_config(tmp_path, 'http: {user_agent: ok}\nnotify: {monthly: {cadence: hourly}}')
    with pytest.raises(ConfigError, match="cadence"):
        load_config(bad)
