"""追番进度：解析作品/章节、计算已播与下一集、生成 Server酱 文本通知。"""
from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import date
from typing import Any

from .models import AiredProgress, Episode, ProgressEvent, SubjectInfo


class ProgressDataError(ValueError):
    """作品或章节数据无法按预期解析。"""


def _int_or(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _positive_int_or_none(value: Any) -> int | None:
    result = _int_or(value, 0)
    return result if result > 0 else None


def _text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _sort_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(result) or result < 0:
        return None
    return result


def _optional_score(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) and result > 0 else None


def _parse_date(value: Any) -> str | None:
    if not isinstance(value, str) or len(value.strip()) < 10:
        return None
    try:
        return date.fromisoformat(value.strip()[:10]).isoformat()
    except ValueError:
        return None


def normalize_subject(subject_id: int, raw: dict[str, Any]) -> SubjectInfo:
    if not isinstance(raw, dict):
        raise ProgressDataError(f"条目 {subject_id} 的详情不是 JSON 对象")
    actual_id = _positive_int_or_none(raw.get("id"))
    if actual_id is not None and actual_id != subject_id:
        raise ProgressDataError(f"请求条目 {subject_id}，但响应 id={actual_id}")
    rating = raw.get("rating") if isinstance(raw.get("rating"), dict) else {}
    images = raw.get("images") if isinstance(raw.get("images"), dict) else {}
    medium = images.get("medium") if isinstance(images.get("medium"), str) else ""
    return SubjectInfo(
        subject_id=subject_id,
        name=_text(raw.get("name")),
        name_cn=_text(raw.get("name_cn")),
        eps=_positive_int_or_none(raw.get("eps")),
        summary=_text(raw.get("summary")),
        score=_optional_score(rating.get("score")),
        cover_url=medium.strip(),
    )


def normalize_episodes(raw_episodes: list[Any]) -> list[Episode]:
    """只保留 type=0 的本篇章节，忽略重复 episode_id 与无效日期。"""
    if not isinstance(raw_episodes, list):
        raise ProgressDataError("章节列表必须是数组")
    result: list[Episode] = []
    seen: set[int] = set()
    for raw in raw_episodes:
        if not isinstance(raw, dict):
            continue
        if _int_or(raw.get("type"), 0) != 0:
            continue
        episode_id = _positive_int_or_none(raw.get("id"))
        if episode_id is None or episode_id in seen:
            continue
        seen.add(episode_id)
        result.append(
            Episode(
                episode_id=episode_id,
                sort=_sort_number(raw.get("sort")),
                name=_text(raw.get("name")),
                name_cn=_text(raw.get("name_cn")),
                airdate=_parse_date(raw.get("airdate")),
            )
        )
    return result


def build_aired_progress(
    subject: SubjectInfo,
    episodes: list[Episode],
    today: date,
) -> AiredProgress:
    """以 Asia/Shanghai 的检查日为准划分已播与未播章节。"""
    today_text = today.isoformat()
    elapsed = [ep for ep in episodes if ep.airdate is not None and ep.airdate <= today_text]
    future = [ep for ep in episodes if ep.airdate is not None and ep.airdate > today_text]

    def elapsed_key(ep: Episode) -> tuple[str, float, int]:
        return (
            ep.airdate or "",
            ep.sort if ep.sort is not None else -1.0,
            ep.episode_id,
        )

    def future_key(ep: Episode) -> tuple[str, float, int]:
        return (
            ep.airdate or "9999-12-31",
            ep.sort if ep.sort is not None else float("inf"),
            ep.episode_id,
        )

    aired = tuple(sorted(elapsed, key=elapsed_key))
    next_episode = min(future, key=future_key) if future else None
    return AiredProgress(
        subject=subject,
        episodes=tuple(episodes),
        aired=aired,
        next_episode=next_episode,
    )


def format_episode_number(sort: float | None) -> str:
    if sort is None:
        return ""
    if float(sort).is_integer():
        return str(int(sort))
    return f"{sort:g}"


def format_episode_label(episode: Episode) -> str:
    number = format_episode_number(episode.sort)
    prefix = f"第 {number} 话" if number else "新一话"
    title = episode.display_title
    return f"{prefix}「{title}」" if title else prefix


def _markdown_link_text(value: str) -> str:
    return value.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def build_notification_message(
    events: tuple[ProgressEvent, ...] | list[ProgressEvent],
    checked_at: str,
    image_urls: Sequence[str] | None = None,
) -> tuple[str, str]:
    """把一次运行发现的全部新集聚合成一条 Server酱标题 + Markdown 正文。"""
    if not events:
        raise ValueError("没有可通知的事件")

    total_new = sum(len(event.new_episodes) for event in events)
    if len(events) == 1:
        event = events[0]
        title = event.progress.subject.display_title
        if len(event.new_episodes) == 1:
            number = format_episode_number(event.new_episodes[0].sort)
            suffix = f" 更新至第 {number} 话" if number else " 有新一话播出"
        else:
            suffix = f" 新增 {len(event.new_episodes)} 集"
        title = f"追番更新｜{title}{suffix}"
    else:
        title = f"追番更新｜{len(events)} 部动画、共 {total_new} 集更新"

    lines = ["## 追番更新提醒", ""]
    for image_url in image_urls or ():
        if isinstance(image_url, str) and image_url.strip():
            lines.extend([f"![追番更新通知图]({image_url.strip()})", ""])
    lines.extend([f"检查时间：{checked_at}", ""])
    for event in events:
        progress = event.progress
        subject = progress.subject
        lines.extend([f"### {subject.display_title}", ""])
        for episode in event.new_episodes:
            label = _markdown_link_text(format_episode_label(episode))
            date_suffix = f"（{episode.airdate}）" if episode.airdate else ""
            lines.append(
                f"- **新播出**：[{label}](https://bgm.tv/ep/{episode.episode_id}){date_suffix}"
            )

        progress_text = f"已播出 {progress.aired_count} 话"
        if progress.total_episodes is not None:
            progress_text += f" / 全 {progress.total_episodes} 话"
        else:
            progress_text += " / 总集数未知"
        lines.append(f"- **当前进度**：{progress_text}")

        next_episode = progress.next_episode
        if next_episode is None:
            lines.append("- **下一话**：暂无已排期的章节")
        else:
            date_text = next_episode.airdate or "日期未定"
            lines.append(
                f"- **下一话**：{format_episode_label(next_episode)}，{date_text}"
            )
        lines.extend(
            [
                f"- **条目链接**：https://bgm.tv/subject/{subject.subject_id}",
                "",
            ]
        )
    lines.extend(["---", "由 bangumi-airing-reminder 自动发送。"])
    return title[:60], "\n".join(lines)[:32000]
