"""把生成的图片提交/推送到 GitHub，并得到可被 Server酱/微信访问的 jsDelivr CDN URL。"""
from __future__ import annotations

import os
import re
import subprocess
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests


class ImagePublishError(RuntimeError):
    """Git 提交/推送失败，或无法确定公开图片 URL。"""


class GitRawPublisher:
    """提交并推送图片，再生成 jsDelivr 的 GitHub 内容 CDN 地址。

    类名保留以兼容已有调用；默认不再使用 raw.githubusercontent.com，
    因为该域名在部分国内网络和微信/Server酱 图片抓取环境中不可达。
    """

    CDN_URL_TEMPLATE = "https://cdn.jsdelivr.net/gh/{slug}@{sha}/{path}"

    def __init__(
        self,
        repo_root: str | Path,
        *,
        repository: str | None = None,
        branch: str = "main",
        remote: str = "origin",
        git_executable: str = "git",
    ) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.repository = repository
        self.branch = branch
        self.remote = remote
        self.git_executable = git_executable

    def _run(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        try:
            result = subprocess.run(
                [self.git_executable, *args],
                cwd=self.repo_root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
        except OSError as exc:
            raise ImagePublishError(f"无法运行 git: {exc}") from exc
        return result

    def _must(self, args: list[str], action: str) -> subprocess.CompletedProcess[str]:
        result = self._run(args)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()[:500]
            raise ImagePublishError(f"{action}失败（exit {result.returncode}）: {detail}")
        return result

    def _relative(self, path: str | Path) -> str:
        resolved = Path(path).resolve()
        try:
            relative = resolved.relative_to(self.repo_root)
        except ValueError as exc:
            raise ImagePublishError(f"待提交文件不在仓库目录内: {resolved}") from exc
        return relative.as_posix()

    def repository_slug(self) -> str:
        if self.repository:
            return self.repository.strip("/")
        env_slug = (os.environ.get("GITHUB_REPOSITORY") or "").strip().strip("/")
        if env_slug:
            return env_slug
        remote_url = self._must(
            ["remote", "get-url", self.remote], "读取 git 远程地址"
        ).stdout.strip()
        match = re.search(r"github\.com[:/]+(.+?)(?:\.git)?/?$", remote_url)
        if not match:
            raise ImagePublishError(
                f"无法从远程地址确定 GitHub owner/repo: {remote_url!r}"
            )
        return match.group(1)

    def commit_and_push(self, paths: Sequence[str | Path], message: str) -> str:
        if not paths:
            raise ImagePublishError("没有要提交的文件")
        relative_paths: list[str] = []
        for path in paths:
            resolved = Path(path).resolve()
            if not resolved.is_file():
                raise ImagePublishError(f"待提交文件不存在: {resolved}")
            relative_paths.append(self._relative(resolved))

        self._must(["add", "--", *relative_paths], "git add")
        diff = self._run(["diff", "--cached", "--quiet", "--", *relative_paths])
        if diff.returncode not in (0, 1):
            raise ImagePublishError(f"检查暂存差异失败: {(diff.stderr or diff.stdout)[:300]}")
        if diff.returncode == 1:
            self._must(
                ["commit", "-m", message, "--", *relative_paths],
                "git commit",
            )
        self._must(
            ["push", self.remote, f"HEAD:{self.branch}"],
            "git push",
        )
        return self._must(["rev-parse", "HEAD"], "读取提交 SHA").stdout.strip()

    def publish_images(
        self,
        paths: Sequence[str | Path],
        message: str,
    ) -> dict[Path, str]:
        sha = self.commit_and_push(paths, message)
        slug = self.repository_slug()
        urls: dict[Path, str] = {}
        for path in paths:
            resolved = Path(path).resolve()
            encoded_path = quote(self._relative(resolved), safe="/")
            urls[resolved] = self.CDN_URL_TEMPLATE.format(
                slug=slug, sha=sha, path=encoded_path
            )
        return urls


def wait_for_public_url(
    url: str,
    *,
    timeout_seconds: float = 30,
    session: Any | None = None,
    sleep=time.sleep,
    user_agent: str = "bangumi-airing-reminder/0.1",
) -> bool:
    """轮询公开 URL，确认 Server酱 收到消息前图片已经可访问。"""
    owner = session is None
    client = session if session is not None else requests.Session()
    deadline = time.monotonic() + timeout_seconds
    try:
        while True:
            try:
                response = client.get(
                    url,
                    headers={"User-Agent": user_agent, "Accept": "image/*"},
                    timeout=min(10.0, max(timeout_seconds, 1.0)),
                    stream=True,
                )
                try:
                    content_type = str(
                        (getattr(response, "headers", None) or {}).get("content-type", "")
                    ).lower()
                    if int(response.status_code) == 200 and content_type.startswith("image/"):
                        return True
                finally:
                    if hasattr(response, "close"):
                        response.close()
            except requests.RequestException:
                pass
            if time.monotonic() >= deadline:
                return False
            sleep(1.0)
    finally:
        if owner and hasattr(client, "close"):
            client.close()
