"""项目内部使用的数据结构，避免业务代码到处直接读取原始 API 字段。"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SubjectSnapshot:
    """某次抓取中，一部动画用于热度排行的标准化信息。"""

    subject_id: int
    name: str
    name_cn: str
    score: float | None
    rating_total: int
    rating_rank: int | None
    doing: int
    collect: int
    wish: int
    air_date: str
    air_weekday: int | None
    total_episodes: int | None
    cover_url: str
    cover_medium_url: str = ""


@dataclass(frozen=True, slots=True)
class RankedSubject:
    """标准化信息加上当天名次。"""

    rank: int
    subject: SubjectSnapshot

    @property
    def display_title(self) -> str:
        return self.subject.name_cn.strip() or self.subject.name.strip() or f"#{self.subject.subject_id}"


@dataclass(frozen=True, slots=True)
class Episode:
    """一话本篇章节（type=0）。airdate 为空表示尚未公布日期。"""

    episode_id: int
    sort: float | None
    name: str
    name_cn: str
    airdate: str | None

    @property
    def display_title(self) -> str:
        return self.name_cn.strip() or self.name.strip()


@dataclass(frozen=True, slots=True)
class SubjectInfo:
    """追番进度需要的条目基本信息。"""

    subject_id: int
    name: str
    name_cn: str
    eps: int | None
    summary: str = ""
    score: float | None = None
    cover_url: str = ""

    @property
    def display_title(self) -> str:
        return self.name_cn.strip() or self.name.strip() or f"#{self.subject_id}"


@dataclass(frozen=True, slots=True)
class AiredProgress:
    """某部动画在检查日截至当前的放送进度。"""

    subject: SubjectInfo
    episodes: tuple[Episode, ...]
    aired: tuple[Episode, ...]
    next_episode: Episode | None

    @property
    def aired_count(self) -> int:
        return len(self.aired)

    @property
    def latest_aired(self) -> Episode | None:
        return self.aired[-1] if self.aired else None

    @property
    def total_episodes(self) -> int | None:
        if self.subject.eps is not None and self.subject.eps > 0:
            return self.subject.eps
        return len(self.episodes) if self.episodes else None


@dataclass(frozen=True, slots=True)
class ProgressEvent:
    """尚未成功通知给用户的新增已播章节。"""

    progress: AiredProgress
    new_episodes: tuple[Episode, ...]
