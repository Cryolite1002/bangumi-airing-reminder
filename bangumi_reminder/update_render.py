"""任务二渲染层：追番更新通知图（单部 750×1000，多部同宽纵向长图）。"""
from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .models import ProgressEvent
from .monthly_render import (
    COLOR_ACCENT,
    COLOR_ACCENT_DARK,
    COLOR_AMBER,
    COLOR_COVER_BORDER,
    COLOR_GRADIENT_BOTTOM,
    COLOR_GRADIENT_TOP,
    COLOR_MUTED,
    COLOR_NAVY,
    COLOR_SHADOW,
    COLOR_WHITE,
    WEEKDAY_LABELS,
    RenderError,
    _draw_text_left,
    _draw_text_right,
    _load_font,
    _placeholder_cover,
    _rounded_cover,
    _text_width,
    _vertical_gradient,
    draw_centered_text,
    resolve_font_paths,
    wrap_title,
)
from .progress import format_episode_number

UPDATE_CANVAS_WIDTH = 750
UPDATE_SINGLE_HEIGHT = 1000
UPDATE_CARD_WIDTH = 670
UPDATE_CARD_HEIGHT = 660
UPDATE_COVER_WIDTH = 180
UPDATE_COVER_HEIGHT = 250
UPDATE_COVER_RADIUS = 20
UPDATE_CARD_GAP = 24
UPDATE_HEADER_TOP = 164
UPDATE_FOOTER_SPACE = 96

COLOR_NEW_BADGE = (255, 95, 109)
COLOR_DIVIDER = (228, 236, 249)
COLOR_SUMMARY = (73, 88, 113)
COLOR_PROGRESS_PANEL = (244, 248, 255)
COLOR_PROGRESS_TRACK = (224, 233, 249)

UPDATE_TITLE = "追番更新提醒"
UPDATE_FOOTER = "数据来源：Bangumi API  ·  更新以实际放送为准"


@dataclass(frozen=True, slots=True)
class UpdateCardItem:
    subject_id: int
    title: str
    episode_number: float | None
    airdate: str | None
    score: float | None
    summary: str
    cover_url: str
    new_episode_count: int
    aired_count: int
    total_episodes: int | None


@dataclass(frozen=True, slots=True)
class UpdateRenderResult:
    output_path: Path
    item_count: int
    placeholder_subject_ids: tuple[int, ...]
    canvas_width: int
    canvas_height: int
    card_height: int


def truncate_summary(text: str, limit: int = 60) -> str:
    """把 API summary 压成单行，超过 limit 字则截断并加省略号。"""
    normalized = " ".join((text or "").split())
    if len(normalized) <= limit:
        return normalized
    return normalized[:limit].rstrip() + "…"


def format_airdate(value: str | None) -> str:
    if not value:
        return "日期未定"
    try:
        day = date.fromisoformat(value[:10])
    except ValueError:
        return value
    return f"{value[:10]} · {WEEKDAY_LABELS.get(day.isoweekday(), '')}".rstrip(" ·")


def build_update_card_items(events: Sequence[ProgressEvent]) -> list[UpdateCardItem]:
    """把一次运行的待通知事件转换成渲染层使用的卡片数据。"""
    result: list[UpdateCardItem] = []
    for event in events:
        if not event.new_episodes:
            raise RenderError("更新事件没有新章节，无法渲染通知卡片")
        latest_new = event.new_episodes[-1]
        subject = event.progress.subject
        result.append(
            UpdateCardItem(
                subject_id=subject.subject_id,
                title=subject.display_title,
                episode_number=latest_new.sort,
                airdate=latest_new.airdate,
                score=subject.score,
                summary=subject.summary,
                cover_url=subject.cover_url,
                new_episode_count=len(event.new_episodes),
                aired_count=event.progress.aired_count,
                total_episodes=event.progress.total_episodes,
            )
        )
    return result


def _draw_update_card(
    canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    item: UpdateCardItem,
    *,
    card_x: int,
    card_y: int,
    fonts: dict[str, ImageFont.FreeTypeFont],
    cover_loader: Callable[[str], Image.Image | None] | None,
    placeholder_ids: list[int],
) -> None:
    card_width = UPDATE_CARD_WIDTH
    card_height = UPDATE_CARD_HEIGHT
    card_right = card_x + card_width

    draw.rounded_rectangle(
        (card_x, card_y, card_x + card_width - 1, card_y + card_height - 1),
        radius=30,
        fill=COLOR_WHITE,
    )

    # 右上角 NEW 标签：圆角矩形 + 白字；文字用 textbbox 居中。
    badge_text = "NEW"
    badge_width = _text_width(draw, badge_text, fonts["new"]) + 28
    badge_height = 34
    badge_x = card_right - 32 - badge_width
    badge_y = card_y + 28
    draw.rounded_rectangle(
        (badge_x, badge_y, badge_x + badge_width, badge_y + badge_height),
        radius=badge_height // 2,
        fill=COLOR_NEW_BADGE,
    )
    draw_centered_text(
        draw,
        (badge_x, badge_y, badge_x + badge_width, badge_y + badge_height),
        badge_text,
        fonts["new"],
        COLOR_WHITE,
    )

    # 大封面：180×250，圆角裁剪；失败/缺失时仍保留纯色首字占位块。
    cover_x = card_x + 34
    cover_y = card_y + 52
    loaded: Image.Image | None = None
    if cover_loader is not None and item.cover_url:
        try:
            loaded = cover_loader(item.cover_url)
        except Exception:
            loaded = None
    if loaded is None:
        cover = _placeholder_cover(
            item.title,
            item.subject_id,
            fonts["initial"],
            size=(UPDATE_COVER_WIDTH, UPDATE_COVER_HEIGHT),
            radius=UPDATE_COVER_RADIUS,
        )
        placeholder_ids.append(item.subject_id)
    else:
        try:
            cover = _rounded_cover(
                loaded,
                (UPDATE_COVER_WIDTH, UPDATE_COVER_HEIGHT),
                radius=UPDATE_COVER_RADIUS,
            )
        except Exception:
            cover = _placeholder_cover(
                item.title,
                item.subject_id,
                fonts["initial"],
                size=(UPDATE_COVER_WIDTH, UPDATE_COVER_HEIGHT),
                radius=UPDATE_COVER_RADIUS,
            )
            placeholder_ids.append(item.subject_id)
    canvas.alpha_composite(cover, (cover_x, cover_y))
    draw.rounded_rectangle(
        (
            cover_x,
            cover_y,
            cover_x + UPDATE_COVER_WIDTH - 1,
            cover_y + UPDATE_COVER_HEIGHT - 1,
        ),
        radius=UPDATE_COVER_RADIUS,
        outline=COLOR_COVER_BORDER,
        width=1,
    )

    # 右侧信息：粗体 32px 番名、强调色新集数、评分、放送时间。
    right_x = cover_x + UPDATE_COVER_WIDTH + 28
    right_edge = card_right - 32
    right_width = right_edge - right_x + 1

    title_y = card_y + 88
    title_lines = wrap_title(draw, item.title, fonts["name"], right_width, max_lines=2)
    for line_index, line in enumerate(title_lines):
        _draw_text_left(draw, right_x, title_y + line_index * 44, line, fonts["name"], COLOR_NAVY)

    info_y = title_y + len(title_lines) * 44 + 10
    episode_number = format_episode_number(item.episode_number)
    episode_text = f"第 {episode_number} 话" if episode_number else "新一话"
    _draw_text_left(draw, right_x, info_y, episode_text, fonts["episode"], COLOR_ACCENT)
    if item.new_episode_count > 1:
        episode_width = _text_width(draw, episode_text, fonts["episode"])
        _draw_text_left(
            draw,
            right_x + episode_width + 10,
            info_y + 19,
            f"本次 +{item.new_episode_count} 集",
            fonts["extra"],
            COLOR_ACCENT_DARK,
        )

    score_text = f"★ {item.score:.1f}" if item.score is not None else "暂无评分"
    _draw_text_right(draw, right_edge, info_y + 14, score_text, fonts["score"], COLOR_AMBER)

    time_y = info_y + 62
    time_label = "放送时间"
    _draw_text_left(draw, right_x, time_y, time_label, fonts["label"], COLOR_MUTED)
    label_width = _text_width(draw, time_label, fonts["label"])
    _draw_text_left(
        draw,
        right_x + label_width + 12,
        time_y - 1,
        format_airdate(item.airdate),
        fonts["meta"],
        COLOR_NAVY,
    )

    # 细分隔线 + API summary（截断 60 字，最多三行）。
    divider_y = card_y + 330
    draw.line((card_x + 34, divider_y, card_right - 34, divider_y), fill=COLOR_DIVIDER, width=1)
    summary = truncate_summary(item.summary, 60)
    if summary:
        summary_y = card_y + 348
        summary_lines = wrap_title(
            draw,
            summary,
            fonts["summary"],
            UPDATE_CARD_WIDTH - 34 - 16 - 34,
            max_lines=3,
        )
        # 左侧强调色短竖线作为引文样式。
        line_height = 34
        bar_x = card_x + 34
        draw.rounded_rectangle(
            (
                bar_x,
                summary_y + 2,
                bar_x + 4,
                summary_y + len(summary_lines) * line_height - 7,
            ),
            radius=2,
            fill=COLOR_ACCENT,
        )
        for line_index, line in enumerate(summary_lines):
            _draw_text_left(
                draw,
                bar_x + 16,
                summary_y + line_index * line_height,
                line,
                fonts["summary"],
                COLOR_SUMMARY,
            )

    # 底部放送进度面板：已播集数 / 总集数 + 进度条。
    panel_x = card_x + 34
    panel_right = card_right - 34
    panel_y = card_y + card_height - 120
    panel_bottom = card_y + card_height - 28
    draw.rounded_rectangle(
        (panel_x, panel_y, panel_right, panel_bottom),
        radius=18,
        fill=COLOR_PROGRESS_PANEL,
    )
    inner_left = panel_x + 18
    inner_right = panel_right - 18
    label_y = panel_y + 17
    _draw_text_left(draw, inner_left, label_y, "放送进度", fonts["progress_label"], COLOR_MUTED)
    progress_text = f"已播出 {item.aired_count} 话"
    if item.total_episodes is not None:
        progress_text += f" / 全 {item.total_episodes} 话"
    else:
        progress_text += " / 总集数未知"
    _draw_text_right(draw, inner_right, label_y, progress_text, fonts["progress_value"], COLOR_NAVY)

    bar_top = panel_y + 53
    bar_bottom = bar_top + 9
    bar_right = inner_right
    draw.rounded_rectangle(
        (inner_left, bar_top, bar_right, bar_bottom),
        radius=5,
        fill=COLOR_PROGRESS_TRACK,
    )
    if item.total_episodes is not None and item.total_episodes > 0 and item.aired_count > 0:
        fraction = min(1.0, item.aired_count / item.total_episodes)
        bar_width = bar_right - inner_left + 1
        fill_width = max(10, int(round((bar_width - 1) * fraction)) + 1)
        fill_right = min(bar_right, inner_left + fill_width - 1)
        draw.rounded_rectangle(
            (inner_left, bar_top, fill_right, bar_bottom),
            radius=5,
            fill=COLOR_ACCENT,
        )


def render_update_notification(
    items: Sequence[UpdateCardItem],
    output_path: str | Path,
    *,
    checked_at: str = "",
    bold_font_path: str | Path | None = None,
    regular_font_path: str | Path | None = None,
    cover_loader: Callable[[str], Image.Image | None] | None = None,
) -> UpdateRenderResult:
    """渲染更新通知图。

    - 单部更新：750×1000，卡片水平、垂直居中；
    - 多部更新：同一张图内纵向排列，宽度仍为 750，高度按数量增长，
      保持 180×250 封面与 32px 番名不缩小。
    """
    chosen = list(items)
    if not chosen:
        raise RenderError("没有可渲染的追番更新")

    bold_file, regular_file = resolve_font_paths(bold_font_path, regular_font_path)
    fonts = {
        "overline": _load_font(bold_file, 14),
        "title": _load_font(bold_file, 44),
        "subtitle": _load_font(regular_file, 18),
        "footer": _load_font(regular_file, 15),
        "new": _load_font(bold_file, 16),
        "name": _load_font(bold_file, 32),
        "episode": _load_font(bold_file, 42),
        "extra": _load_font(bold_file, 18),
        "score": _load_font(bold_file, 24),
        "label": _load_font(regular_file, 18),
        "meta": _load_font(bold_file, 20),
        "summary": _load_font(regular_file, 22),
        "progress_label": _load_font(regular_file, 18),
        "progress_value": _load_font(bold_file, 18),
        "initial": _load_font(bold_file, 68),
    }

    width = UPDATE_CANVAS_WIDTH
    count = len(chosen)
    if count == 1:
        height = UPDATE_SINGLE_HEIGHT
        first_card_y = (height - UPDATE_CARD_HEIGHT) // 2
    else:
        height = (
            UPDATE_HEADER_TOP
            + count * UPDATE_CARD_HEIGHT
            + (count - 1) * UPDATE_CARD_GAP
            + UPDATE_FOOTER_SPACE
        )
        first_card_y = UPDATE_HEADER_TOP
    card_x = (width - UPDATE_CARD_WIDTH) // 2

    canvas = _vertical_gradient((width, height), COLOR_GRADIENT_TOP, COLOR_GRADIENT_BOTTOM)
    draw = ImageDraw.Draw(canvas)

    draw_centered_text(draw, (0, 22, width, 45), "BANGUMI  ·  AIRING UPDATE", fonts["overline"], COLOR_ACCENT)
    draw_centered_text(draw, (0, 46, width, 108), UPDATE_TITLE, fonts["title"], COLOR_NAVY)
    subtitle_parts = []
    if checked_at:
        subtitle_parts.append(checked_at[:10])
    subtitle_parts.append(f"共 {count} 部作品有新集")
    draw_centered_text(draw, (0, 109, width, 139), "  ·  ".join(subtitle_parts), fonts["subtitle"], COLOR_MUTED)

    placements = [
        (card_x, first_card_y + index * (UPDATE_CARD_HEIGHT + UPDATE_CARD_GAP))
        for index in range(count)
    ]
    shadow_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow_layer)
    for x, y in placements:
        shadow_draw.rounded_rectangle(
            (x, y + 4, x + UPDATE_CARD_WIDTH - 1, y + UPDATE_CARD_HEIGHT + 4),
            radius=30,
            fill=(*COLOR_SHADOW, 32),
        )
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(8))
    canvas = Image.alpha_composite(canvas, shadow_layer)
    draw = ImageDraw.Draw(canvas)

    placeholder_ids: list[int] = []
    for item, (x, y) in zip(chosen, placements):
        _draw_update_card(
            canvas,
            draw,
            item,
            card_x=x,
            card_y=y,
            fonts=fonts,
            cover_loader=cover_loader,
            placeholder_ids=placeholder_ids,
        )

    draw_centered_text(
        draw,
        (0, height - 76, width, height - 46),
        UPDATE_FOOTER,
        fonts["footer"],
        COLOR_MUTED,
    )

    final = canvas.convert("RGB")
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(path.name + ".tmp")
    try:
        final.save(temp_path, format="PNG", optimize=True)
        os.replace(temp_path, path)
    finally:
        try:
            if temp_path.exists():
                temp_path.unlink()
        except OSError:
            pass

    return UpdateRenderResult(
        output_path=path,
        item_count=count,
        placeholder_subject_ids=tuple(placeholder_ids),
        canvas_width=width,
        canvas_height=height,
        card_height=UPDATE_CARD_HEIGHT,
    )
