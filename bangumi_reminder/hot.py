"""把 /calendar 原始响应清洗成标准化对象，按“当前在看人数”排行并组装输出。"""
from __future__ import annotations

import math
from datetime import timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .models import RankedSubject, SubjectSnapshot

try:
    SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
except ZoneInfoNotFoundError:  # Windows 没有安装 tzdata 时的兜底；上海无夏令时。
    SHANGHAI_TZ = timezone(timedelta(hours=8), "Asia/Shanghai")

HOT_METRIC = "collection.doing"
HOT_LABEL = "本月在播热度榜"
HOT_DESCRIPTION = "自定义榜：按 Bangumi 当前在看人数（collection.doing）排序，非官方榜单"
SOURCE_URL = "https://api.bgm.tv/calendar"


class NormalizationError(ValueError):
    """响应结构无法按预期解析。"""


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _int_or(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _optional_positive_int(value: Any) -> int | None:
    result = _int_or(value, 0)
    return result if result > 0 else None


def _optional_score(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(result) or result <= 0:
        return None
    return result


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _cover_url(images: Any) -> str:
    data = _mapping(images)
    # common 适合列表/卡片预览；按可用性回退到其他尺寸。
    for key in ("common", "medium", "small", "large", "grid"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _image_url(images: Any, key: str) -> str:
    value = _mapping(images).get(key)
    return value.strip() if isinstance(value, str) else ""


def normalize_calendar(calendar: list[dict[str, Any]]) -> list[SubjectSnapshot]:
    """过滤非动画、去重并转换字段类型。

    重复的 subject_id 按首次出现保留。缺少可选字段时给安全默认值，
    但完全缺少 id 或 type 的条目会被忽略。
    """
    if not isinstance(calendar, list):
        raise NormalizationError("calendar 顶层必须是列表")

    by_id: dict[int, SubjectSnapshot] = {}

    for day in calendar:
        if not isinstance(day, dict):
            continue
        items = day.get("items")
        if not isinstance(items, list):
            continue
        for raw in items:
            if not isinstance(raw, dict):
                continue
            if _int_or(raw.get("type"), -1) != 2:
                continue

            subject_id = _int_or(raw.get("id"), 0)
            if subject_id <= 0 or subject_id in by_id:
                continue

            rating = _mapping(raw.get("rating"))
            collection = _mapping(raw.get("collection"))
            images = _mapping(raw.get("images"))
            weekday = _optional_positive_int(raw.get("air_weekday"))

            by_id[subject_id] = SubjectSnapshot(
                subject_id=subject_id,
                name=_text(raw.get("name")),
                name_cn=_text(raw.get("name_cn")),
                score=_optional_score(rating.get("score")),
                rating_total=max(0, _int_or(rating.get("total"), 0)),
                rating_rank=_optional_positive_int(rating.get("rank")),
                doing=max(0, _int_or(collection.get("doing"), 0)),
                collect=max(0, _int_or(collection.get("collect"), 0)),
                wish=max(0, _int_or(collection.get("wish"), 0)),
                air_date=_text(raw.get("air_date")),
                air_weekday=weekday if weekday is not None and 1 <= weekday <= 7 else None,
                total_episodes=_optional_positive_int(raw.get("eps") or raw.get("eps_count")),
                cover_url=_cover_url(images),
                cover_medium_url=_image_url(images, "medium"),
            )

    return list(by_id.values())


def hot_sort_key(subject: SubjectSnapshot) -> tuple[int, int, float, int]:
    """在看人数优先；同分依次按评分人数、评分、ID 保证结果确定。"""
    return (
        -subject.doing,
        -subject.rating_total,
        -(subject.score if subject.score is not None else -1.0),
        subject.subject_id,
    )


def rank_subjects(subjects: list[SubjectSnapshot]) -> list[RankedSubject]:
    ordered = sorted(subjects, key=hot_sort_key)
    return [RankedSubject(rank=index, subject=subject) for index, subject in enumerate(ordered, start=1)]


def ranked_to_dict(item: RankedSubject) -> dict[str, Any]:
    subject = item.subject
    return {
        "rank": item.rank,
        "subject_id": subject.subject_id,
        "name": subject.name,
        "name_cn": subject.name_cn,
        "display_title": item.display_title,
        "score": subject.score,
        "rating_total": subject.rating_total,
        "rating_rank": subject.rating_rank,
        "doing": subject.doing,
        "collect": subject.collect,
        "wish": subject.wish,
        "air_date": subject.air_date,
        "air_weekday": subject.air_weekday,
        "total_episodes": subject.total_episodes,
        "cover_url": subject.cover_url,
        "cover_medium_url": subject.cover_medium_url,
    }


def build_latest_payload(
    *,
    snapshot_date: str,
    fetched_at: str,
    ranked_all: list[RankedSubject],
    top_n: int,
) -> dict[str, Any]:
    """生成渲染层唯一需要读取的 JSON 接口。"""
    top = ranked_all[:top_n]
    return {
        "schema_version": 1,
        "snapshot_date": snapshot_date,
        "fetched_at": fetched_at,
        "ranking_label": HOT_LABEL,
        "metric": HOT_METRIC,
        "metric_description": HOT_DESCRIPTION,
        "source": {"name": "Bangumi /calendar", "url": SOURCE_URL},
        "candidate_count": len(ranked_all),
        "top_n": top_n,
        "item_count": len(top),
        "items": [ranked_to_dict(item) for item in top],
    }
