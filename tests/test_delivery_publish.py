import subprocess
from pathlib import Path

import pytest
import requests

from bangumi_reminder.config import MonthlyNotifyConfig
from bangumi_reminder.delivery import build_monthly_notification, monthly_push_due
from bangumi_reminder.publish import (
    GitRawPublisher,
    ImagePublishError,
    wait_for_public_url,
)


def git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout.strip()


def test_monthly_push_cadence_and_markdown():
    assert monthly_push_due(MonthlyNotifyConfig(True, "daily"), "2027-01-01") is True
    assert monthly_push_due(MonthlyNotifyConfig(True, "weekly"), "2027-01-01") is False
    assert monthly_push_due(MonthlyNotifyConfig(True, "weekly"), "2027-01-04") is True
    assert monthly_push_due(MonthlyNotifyConfig(True, "month_first"), "2027-01-01") is True
    assert monthly_push_due(MonthlyNotifyConfig(True, "month_first"), "2027-01-02") is False
    assert monthly_push_due(MonthlyNotifyConfig(False, "daily"), "2027-01-01") is False
    assert monthly_push_due(MonthlyNotifyConfig(True, "never"), "2027-01-01") is False
    with pytest.raises(ValueError):
        monthly_push_due(MonthlyNotifyConfig(True, "hourly"), "2027-01-01")

    title, desp = build_monthly_notification(
        "2027-01-01", "https://cdn.jsdelivr.net/gh/u/r@abc/output/monthly_top10.png"
    )
    assert title == "本月热门 Top10｜2027-01-01"
    assert "![本月热门 Top10](https://cdn.jsdelivr.net/gh/u/r@abc/output/monthly_top10.png)" in desp
    assert "非官方排行" in desp
    assert len(title) <= 60 and len(desp) <= 32000


def test_git_raw_publisher_real_commit_push_and_raw_url(tmp_path):
    repo = tmp_path / "repo"
    bare = tmp_path / "remote.git"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Test User")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / "output").mkdir()
    (repo / "output" / "update_notification.png").write_bytes(b"first-image")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "initial")
    git(tmp_path, "init", "--bare", str(bare))
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-u", "origin", "main")
    first = git(repo, "rev-parse", "HEAD")
    (repo / "output" / "update_notification.png").write_bytes(b"updated-image")

    publisher = GitRawPublisher(repo, repository="owner/repo", branch="main")
    image = repo / "output" / "update_notification.png"
    urls = publisher.publish_images([image], "chore: update image")
    new_sha = git(repo, "rev-parse", "HEAD")
    assert new_sha != first
    assert urls[image.resolve()] == (
        f"https://cdn.jsdelivr.net/gh/owner/repo@{new_sha}/output/update_notification.png"
    )
    assert "chore: update image" in git(bare, "log", "-1", "--format=%s", "main")
    assert git(bare, "rev-parse", "main") == new_sha

    # 内容未变：不制造空提交，仍返回当前 HEAD（该提交已包含这张图）。
    assert publisher.commit_and_push([image], "no change") == new_sha
    assert git(repo, "rev-list", "--count", "HEAD") == "2"

    state = repo / "state" / "progress.json"
    state.parent.mkdir()
    state.write_text('{"ok": true}\n', encoding="utf-8")
    state_sha = publisher.commit_and_push([state], "chore: persist state")
    assert state_sha != new_sha
    assert git(bare, "rev-parse", "main") == state_sha
    assert git(bare, "show", "main:state/progress.json") == '{"ok": true}'

    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    with pytest.raises(ImagePublishError, match="不在仓库目录"):
        publisher.commit_and_push([outside], "bad")
    with pytest.raises(ImagePublishError, match="不存在"):
        publisher.commit_and_push([repo / "missing.png"], "bad")


class FakeHttpResponse:
    def __init__(self, status, content_type="image/png"):
        self.status_code = status
        self.headers = {"content-type": content_type}
        self.closed = False

    def close(self):
        self.closed = True


class FakeHttpSession:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def test_wait_for_public_url_retries_until_200_and_closes_responses():
    r1, r2 = FakeHttpResponse(404), FakeHttpResponse(200)
    session = FakeHttpSession([requests.exceptions.Timeout("x"), r1, r2])
    sleeps = []
    ok = wait_for_public_url(
        "https://raw.githubusercontent.com/u/r/sha/output/a.png",
        timeout_seconds=10,
        session=session,
        sleep=sleeps.append,
    )
    assert ok is True
    assert len(session.calls) == 3
    assert r1.closed and r2.closed
    assert sleeps == [1.0, 1.0]
    assert session.calls[0][1]["stream"] is True

    # 200 但不是图片（例如 CDN 返回的错误页）不算成功。
    html = FakeHttpResponse(200, content_type="text/html")
    assert wait_for_public_url(
        "https://cdn.example/img.png",
        timeout_seconds=0,
        session=FakeHttpSession([html]),
        sleep=lambda _: None,
    ) is False

    failing = FakeHttpSession([FakeHttpResponse(503)])
    assert wait_for_public_url("https://x", timeout_seconds=0, session=failing, sleep=lambda _: None) is False
    with pytest.raises(ImagePublishError):
        GitRawPublisher(".").commit_and_push([], "empty")
