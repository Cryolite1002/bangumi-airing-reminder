"""推送策略与带图 Markdown 文案（Server酱 只接受公网图片 URL）。"""
from __future__ import annotations

from datetime import date

from .config import MonthlyNotifyConfig


def monthly_push_due(config: MonthlyNotifyConfig, snapshot_date: str) -> bool:
    """按配置判断本月热门卡片今天是否应推送。"""
    if not config.enabled or config.cadence == "never":
        return False
    day = date.fromisoformat(snapshot_date[:10])
    if config.cadence == "daily":
        return True
    if config.cadence == "weekly":
        return day.isoweekday() == 1
    if config.cadence == "month_first":
        return day.day == 1
    raise ValueError(f"未知的月卡推送频率: {config.cadence}")


def build_monthly_notification(snapshot_date: str, image_url: str) -> tuple[str, str]:
    title = f"本月热门 Top10｜{snapshot_date}"[:60]
    desp = "\n".join(
        [
            "## 本月热门 Top10",
            "",
            f"![本月热门 Top10]({image_url})",
            "",
            f"数据截至：{snapshot_date}",
            "",
            "排序口径：Bangumi 当前在看人数（collection.doing），自定义在播热度榜，非官方排行。",
            "",
            f"[查看原图]({image_url})",
            "",
            "---",
            "由 bangumi-airing-reminder 自动发送。",
        ]
    )
    return title, desp[:32000]
