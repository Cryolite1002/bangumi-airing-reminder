"""任务一渲染层：本月在播热门 Top10 竖版卡片（Pillow）。"""
from __future__ import annotations

import io
import math
import os
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps, UnidentifiedImageError

from .client import BangumiError
from .models import RankedSubject

CANVAS_WIDTH = 750
CANVAS_HEIGHT = 1200
COVER_WIDTH = 100
COVER_HEIGHT = 140
COVER_RADIUS = 12

TITLE_TEXT = "本月热门 Top10"

WEEKDAY_LABELS = {
    1: "周一",
    2: "周二",
    3: "周三",
    4: "周四",
    5: "周五",
    6: "周六",
    7: "周日",
}

# Bangumi 的 tags 是用户自由填写的，没有官方分类。这里用一份常见“题材/类型”词表，
# 按 API 返回顺序取第一个命中的词；日期、制作公司、原名别名、原作类型等元数据
# 不会进入词表。词表可按需要继续扩充。
THEME_TAGS = frozenset(
    {
        "校园", "喜剧", "搞笑", "日常", "恋爱", "恋爱喜剧", "青春",
        "奇幻", "魔法", "异世界", "转生", "重生", "穿越",
        "冒险", "热血", "战斗", "格斗", "机战", "机甲",
        "科幻", "赛博朋克", "蒸汽朋克", "末世", "废土", "生存",
        "悬疑", "推理", "侦探", "恐怖", "惊悚", "犯罪", "黑帮",
        "历史", "战争", "军事", "运动", "竞技", "体育",
        "音乐", "偶像", "乐队", "美食", "料理", "职场",
        "后宫", "逆后宫", "百合", "耽美", "纯爱", "治愈", "治愈系", "致郁",
        "超能力", "超自然", "妖怪", "鬼怪", "神魔", "神话", "吸血鬼",
        "忍者", "武士", "武侠", "仙侠", "修仙", "宫廷", "古风", "中国风", "中华风",
        "童话", "游戏", "网游", "电竞", "赌博", "投资", "金融",
        "艺术", "绘画", "演艺圈", "娱乐圈", "旅行", "公路", "露营", "钓鱼",
        "宠物", "动物", "足球", "篮球", "棒球", "网球", "乒乓球", "羽毛球",
        "排球", "游泳", "田径", "拳击", "摔跤", "麻将", "将棋", "围棋", "象棋",
        "卡牌", "特摄", "变身", "怪兽", "儿童", "亲子", "少儿",
    }
)

# 若没有更具体的题材，再退一步采用面向人群标签；仍然没有就用放送星期。
DEMOGRAPHIC_TAGS = frozenset({"少年向", "少女向", "青年向", "女性向", "男性向"})

COLOR_NAVY = (27, 39, 66)
COLOR_MUTED = (111, 124, 148)
COLOR_ACCENT = (91, 141, 239)       # #5b8def
COLOR_ACCENT_DARK = (59, 97, 190)
COLOR_ACCENT_SOFT = (233, 240, 255)
COLOR_AMBER = (238, 156, 30)
COLOR_WHITE = (255, 255, 255)
COLOR_SHADOW = (48, 72, 120)
COLOR_COVER_BORDER = (219, 228, 243)
COLOR_GRADIENT_TOP = (245, 248, 253)
COLOR_GRADIENT_BOTTOM = (231, 239, 251)

# 纯色封面占位块的颜色按名次轮换；首字用白色粗体，居中由 textbbox 反推。
PLACEHOLDER_COLORS = [
    (91, 141, 239),
    (255, 129, 115),
    (125, 108, 230),
    (45, 180, 162),
    (240, 161, 65),
    (77, 158, 216),
    (216, 112, 163),
    (98, 154, 100),
    (190, 130, 74),
    (96, 122, 177),
]


class RenderError(RuntimeError):
    """渲染参数或依赖不满足。"""


@dataclass(frozen=True, slots=True)
class MonthlyCardItem:
    rank: int
    subject_id: int
    title: str
    score: float | None
    tagline: str
    cover_url: str


@dataclass(frozen=True, slots=True)
class MonthlyCollection:
    items: tuple[MonthlyCardItem, ...]
    detail_fallback_ids: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class RenderResult:
    output_path: Path
    item_count: int
    placeholder_subject_ids: tuple[int, ...]
    columns: int
    rows: int
    card_height: int
    canvas_width: int
    canvas_height: int


def pick_theme_tag(detail: dict[str, Any]) -> str:
    """从详情 tags 中选第一个题材/类型标签，跳过日期、公司、别名等元数据。

    Bangumi 没有给 tag 分类；这里采用可维护的词表。若没有命中任何题材词，
    返回空字符串，由调用方回退到放送星期。
    """
    tags = detail.get("tags")
    if not isinstance(tags, list):
        return ""
    names: list[str] = []
    for tag in tags:
        if isinstance(tag, dict):
            name = tag.get("name")
            if isinstance(name, str) and name.strip():
                names.append(name.strip())
        elif isinstance(tag, str) and tag.strip():
            names.append(tag.strip())
    for name in names:
        if name in THEME_TAGS:
            return name
    for name in names:
        if name in DEMOGRAPHIC_TAGS:
            return name
    return ""


def _detail_medium_url(detail: dict[str, Any]) -> str:
    images = detail.get("images")
    if not isinstance(images, dict):
        return ""
    value = images.get("medium")
    return value.strip() if isinstance(value, str) else ""


def collect_monthly_cards(
    ranked_top: Sequence[RankedSubject],
    *,
    client: Any | None = None,
    interval: float = 0.25,
    sleep: Callable[[float], None] = time.sleep,
) -> MonthlyCollection:
    """为 Top N 补充题材类标签与 images.medium。

    /calendar 已经提供排名、评分、星期和 images.medium；这里额外调用官方条目详情
    获取 tags，再用题材词表选第一个题材/类型标签。单条详情失败不跳过卡片：
    标签回退到放送星期，封面回退到 /calendar 的 images.medium；若仍为空
    则在渲染阶段使用纯色占位块。
    """
    items: list[MonthlyCardItem] = []
    fallback_ids: list[int] = []
    for index, ranked in enumerate(ranked_top):
        subject = ranked.subject
        detail: dict[str, Any] = {}
        if client is not None:
            if index > 0 and interval > 0:
                sleep(interval)
            try:
                raw_detail = client.fetch_subject(subject.subject_id)
                if isinstance(raw_detail, dict):
                    detail = raw_detail
                else:
                    fallback_ids.append(subject.subject_id)
            except (BangumiError, ValueError, OSError, requests.RequestException):
                fallback_ids.append(subject.subject_id)

        tagline = pick_theme_tag(detail)
        if not tagline:
            tagline = WEEKDAY_LABELS.get(subject.air_weekday or 0, "新番")

        medium = _detail_medium_url(detail) or subject.cover_medium_url
        items.append(
            MonthlyCardItem(
                rank=ranked.rank,
                subject_id=subject.subject_id,
                title=ranked.display_title,
                score=subject.score,
                tagline=tagline,
                cover_url=medium,
            )
        )
    return MonthlyCollection(items=tuple(items), detail_fallback_ids=tuple(fallback_ids))


class CoverLoader:
    """带超时的封面下载器；任何下载/解码错误返回 None，由调用方画占位块。"""

    def __init__(
        self,
        *,
        timeout_seconds: float = 12,
        user_agent: str,
        trust_env_proxy: bool = True,
        session: Any | None = None,
        max_bytes: int = 12 * 1024 * 1024,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.user_agent = user_agent
        self.max_bytes = max_bytes
        self._owns_session = session is None
        self.session = session if session is not None else requests.Session()
        self.session.trust_env = trust_env_proxy

    def close(self) -> None:
        if self._owns_session and hasattr(self.session, "close"):
            self.session.close()

    def __enter__(self) -> "CoverLoader":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def fetch(self, url: str) -> Image.Image | None:
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            return None
        try:
            with self.session.get(
                url,
                headers={
                    "User-Agent": self.user_agent,
                    "Accept": "image/avif,image/webp,image/png,image/jpeg,image/*;q=0.8",
                    "Referer": "https://bgm.tv/",
                },
                timeout=self.timeout_seconds,
                stream=True,
            ) as response:
                if int(response.status_code) != 200:
                    return None
                content_length = response.headers.get("Content-Length")
                if content_length and int(content_length) > self.max_bytes:
                    return None
                buffer = bytearray()
                for chunk in response.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    buffer.extend(chunk)
                    if len(buffer) > self.max_bytes:
                        return None
                if not buffer:
                    return None
                with Image.open(io.BytesIO(buffer)) as opened:
                    opened.load()
                    return opened.convert("RGB").copy()
        except (requests.RequestException, UnidentifiedImageError, OSError, ValueError, TypeError):
            return None


def _vertical_gradient(size: tuple[int, int], top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    width, height = size
    strip = Image.new("RGB", (1, height))
    pixels = strip.load()
    for y in range(height):
        ratio = y / max(height - 1, 1)
        pixels[0, y] = tuple(int(top[i] + (bottom[i] - top[i]) * ratio) for i in range(3))
    return strip.resize((width, height), Image.Resampling.BILINEAR).convert("RGBA")


def _text_width(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont) -> int:
    box = draw.textbbox((0, 0), text, font=font)
    return int(box[2] - box[0])


def draw_centered_text(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: tuple[int, int, int] | tuple[int, int, int, int],
) -> None:
    """用 draw.textbbox 量实际墨迹宽高，在 box 内水平、垂直居中。"""
    left, top, right, bottom = box
    bbox = draw.textbbox((0, 0), text, font=font)
    width = bbox[2] - bbox[0]
    height = bbox[3] - bbox[1]
    x = left + (right - left - width) // 2 - bbox[0]
    y = top + (bottom - top - height) // 2 - bbox[1]
    draw.text((x, y), text, font=font, fill=fill)


def _draw_text_left(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: tuple[int, int, int],
) -> None:
    bbox = draw.textbbox((0, 0), text, font=font)
    draw.text((x - bbox[0], y - bbox[1]), text, font=font, fill=fill)


def _draw_text_right(
    draw: ImageDraw.ImageDraw,
    right: int,
    y: int,
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: tuple[int, int, int],
) -> None:
    bbox = draw.textbbox((0, 0), text, font=font)
    width = bbox[2] - bbox[0]
    draw.text((right - width - bbox[0], y - bbox[1]), text, font=font, fill=fill)


def ellipsize_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
) -> str:
    if _text_width(draw, text, font) <= max_width:
        return text
    suffix = "…"
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        candidate = text[:mid].rstrip() + suffix
        if _text_width(draw, candidate, font) <= max_width:
            low = mid
        else:
            high = mid - 1
    return (text[:low].rstrip() + suffix) if low > 0 else suffix


def wrap_title(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    max_lines: int = 2,
) -> list[str]:
    """按实际像素宽度折行；超过 max_lines 时最后一行加省略号。

    中文逐字可断；拉丁字母单词尽量整体换行，避免把 "MyGO" 拆成 "M" + "yGO"。
    单个拉丁 token 本身就超宽时仍退回逐字符切分。
    """
    normalized = " ".join(text.split())
    if not normalized:
        return ["#未知"]
    tokens: list[str] = []
    for token in re.findall(r"[A-Za-z0-9][A-Za-z0-9!?.,:;'’_\-/&]*|\s+|.", normalized):
        if not token.isspace() and _text_width(draw, token, font) > max_width:
            tokens.extend(token)
        else:
            tokens.append(token)

    lines: list[str] = []
    current = ""
    pending_space = False
    for token in tokens:
        if token.isspace():
            pending_space = bool(current)
            continue
        separator = " " if pending_space and current else ""
        candidate = current + separator + token
        if _text_width(draw, candidate, font) <= max_width:
            current = candidate
            pending_space = False
            continue
        if len(lines) + 1 >= max_lines:
            lines.append(ellipsize_text(draw, current + separator + token, font, max_width))
            return lines
        if current.strip():
            lines.append(current.rstrip())
        current = token.lstrip()
        pending_space = False
    if current or not lines:
        lines.append(current.rstrip())
    return lines[:max_lines]


def _rounded_cover(
    image: Image.Image,
    size: tuple[int, int] = (COVER_WIDTH, COVER_HEIGHT),
    *,
    radius: int = COVER_RADIUS,
) -> Image.Image:
    fitted = ImageOps.fit(image.convert("RGB"), size, method=Image.Resampling.LANCZOS, centering=(0.5, 0.5))
    rounded = fitted.convert("RGBA")
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=255)
    rounded.putalpha(mask)
    return rounded


def _placeholder_cover(
    title: str,
    rank: int,
    font: ImageFont.FreeTypeFont,
    size: tuple[int, int] = (COVER_WIDTH, COVER_HEIGHT),
    *,
    radius: int = COVER_RADIUS,
) -> Image.Image:
    color = PLACEHOLDER_COLORS[(max(rank, 1) - 1) % len(PLACEHOLDER_COLORS)]
    block = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(block)
    draw.rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=color)
    first_char = next((ch for ch in title.strip() if not ch.isspace()), "?")
    draw_centered_text(draw, (0, 0, size[0], size[1]), first_char, font, COLOR_WHITE)
    return block


def _candidate_font_paths() -> tuple[list[str], list[str]]:
    windows_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    bold = [
        str(windows_fonts / "msyhbd.ttc"),
        str(windows_fonts / "simhei.ttf"),
        str(windows_fonts / "NotoSansSC-VF.ttf"),
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/System/Library/Fonts/PingFang.ttc",
    ]
    regular = [
        str(windows_fonts / "msyh.ttc"),
        str(windows_fonts / "NotoSansSC-VF.ttf"),
        str(windows_fonts / "simhei.ttf"),
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/System/Library/Fonts/PingFang.ttc",
    ]
    return bold, regular


def resolve_font_paths(
    bold_path: str | Path | None = None,
    regular_path: str | Path | None = None,
) -> tuple[Path, Path]:
    """优先使用配置字体，否则自动查找常见中文字体。"""
    auto_bold, auto_regular = _candidate_font_paths()
    if bold_path not in (None, ""):
        bold = Path(bold_path)
        if not bold.is_file():
            raise RenderError(f"粗体字体文件不存在：{bold}")
    else:
        bold = next((Path(p) for p in auto_bold if Path(p).is_file()), None)

    if regular_path not in (None, ""):
        regular = Path(regular_path)
        if not regular.is_file():
            raise RenderError(f"常规字体文件不存在：{regular}")
    else:
        regular = next((Path(p) for p in auto_regular if Path(p).is_file()), None)

    if bold is None and regular is None:
        raise RenderError(
            "找不到可用中文字体；请在 config.yaml 的 render.bold_font_path/"
            "render.regular_font_path 指定字体，或安装 Noto Sans CJK"
        )
    return (bold or regular), (regular or bold)


def _load_font(path: Path, size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(str(path), size=size)
    except OSError as exc:
        raise RenderError(f"无法加载字体 {path}: {exc}") from exc


def render_monthly_top10(
    items: Sequence[MonthlyCardItem],
    output_path: str | Path,
    *,
    snapshot_date: str = "",
    bold_font_path: str | Path | None = None,
    regular_font_path: str | Path | None = None,
    cover_loader: Callable[[str], Image.Image | None] | None = None,
) -> RenderResult:
    """渲染 750×1200 的 Top10 卡片并保存 PNG。

    单列 10 行放不下 100×140 封面，因此采用规范允许的回退布局：两列 × 五行。
    每个卡片的高度由可用区域、行数、行间距用整数运算自适应。
    """
    chosen = list(items)[:10]
    if not chosen:
        raise RenderError("没有可渲染的热门条目")

    bold_file, regular_file = resolve_font_paths(bold_font_path, regular_font_path)
    font_overline = _load_font(bold_file, 14)
    font_title = _load_font(bold_file, 48)
    font_subtitle = _load_font(regular_file, 18)
    font_footer = _load_font(regular_file, 15)
    font_rank = _load_font(bold_file, 44)
    font_score = _load_font(bold_file, 22)
    font_name = _load_font(bold_file, 26)
    font_tag = _load_font(bold_file, 16)
    font_initial = _load_font(bold_file, 48)

    width, height = CANVAS_WIDTH, CANVAS_HEIGHT
    canvas = _vertical_gradient((width, height), COLOR_GRADIENT_TOP, COLOR_GRADIENT_BOTTOM)
    draw = ImageDraw.Draw(canvas)

    # 顶部标题：全部居中文字都用 textbbox 量宽后反推 x。
    draw_centered_text(draw, (0, 22, width, 45), "BANGUMI  ·  MONTHLY CHART", font_overline, COLOR_ACCENT)
    draw_centered_text(draw, (0, 46, width, 112), TITLE_TEXT, font_title, COLOR_NAVY)
    subtitle = "按当前在看人数排序"
    if snapshot_date:
        subtitle += f"  ·  数据截至 {snapshot_date}"
    draw_centered_text(draw, (0, 111, width, 141), subtitle, font_subtitle, COLOR_MUTED)

    margin_x = 24
    column_gap = 16
    row_gap = 12
    cards_top = 154
    cards_bottom = 1150
    rows = math.ceil(len(chosen) / 2)
    columns = 1 if rows == 1 and len(chosen) == 1 else 2
    card_width = (width - 2 * margin_x - (columns - 1) * column_gap) // columns
    card_height = (cards_bottom - cards_top - (rows - 1) * row_gap) // rows
    card_radius = 22

    # 柔和卡片阴影：统一画一张 alpha 层再高斯模糊。
    shadow_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow_layer)
    placements: list[tuple[int, int]] = []
    for index in range(len(chosen)):
        row, column = divmod(index, columns)
        x = margin_x + column * (card_width + column_gap)
        y = cards_top + row * (card_height + row_gap)
        placements.append((x, y))
        shadow_draw.rounded_rectangle(
            (x, y + 4, x + card_width - 1, y + card_height + 4),
            radius=card_radius,
            fill=(*COLOR_SHADOW, 32),
        )
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(8))
    canvas = Image.alpha_composite(canvas, shadow_layer)
    draw = ImageDraw.Draw(canvas)

    placeholder_ids: list[int] = []
    for index, (item, (card_x, card_y)) in enumerate(zip(chosen, placements)):
        draw.rounded_rectangle(
            (card_x, card_y, card_x + card_width - 1, card_y + card_height - 1),
            radius=card_radius,
            fill=COLOR_WHITE,
        )

        cover_x = card_x + 14
        cover_y = card_y + (card_height - COVER_HEIGHT) // 2
        loaded: Image.Image | None = None
        if cover_loader is not None and item.cover_url:
            try:
                loaded = cover_loader(item.cover_url)
            except Exception:
                loaded = None

        if loaded is None:
            cover = _placeholder_cover(item.title, item.rank, font_initial)
            placeholder_ids.append(item.subject_id)
        else:
            try:
                cover = _rounded_cover(loaded)
            except Exception:
                cover = _placeholder_cover(item.title, item.rank, font_initial)
                placeholder_ids.append(item.subject_id)

        canvas.alpha_composite(cover, (cover_x, cover_y))
        # 极浅描边让白底封面边界清晰。
        draw.rounded_rectangle(
            (cover_x, cover_y, cover_x + COVER_WIDTH - 1, cover_y + COVER_HEIGHT - 1),
            radius=COVER_RADIUS,
            outline=COLOR_COVER_BORDER,
            width=1,
        )

        right_x = cover_x + COVER_WIDTH + 13
        right_edge = card_x + card_width - 14
        right_width = right_edge - right_x + 1

        # 大号粗体排名。
        _draw_text_left(draw, right_x, card_y + 12, f"{item.rank:02d}", font_rank, COLOR_ACCENT)

        # 评分右对齐；用 textbbox 宽度确定起点。没有评分也保留卡片。
        score_text = f"★ {item.score:.1f}" if item.score is not None else "暂无评分"
        _draw_text_right(draw, right_edge, card_y + 24, score_text, font_score, COLOR_AMBER)

        # 粗体 26px 番名：最多两行，超出按实际像素宽度截断并加省略号。
        title_lines = wrap_title(draw, item.title, font_name, right_width, max_lines=2)
        for line_index, line in enumerate(title_lines):
            _draw_text_left(draw, right_x, card_y + 60 + line_index * 33, line, font_name, COLOR_NAVY)

        # 一句话标签：第一个 tag，缺失时回退到放送星期；放进浅蓝色圆角胶囊。
        tag_font = font_tag
        max_tag_text_width = right_width - 24
        tagline = ellipsize_text(draw, item.tagline or "新番", tag_font, max_tag_text_width)
        tag_box = draw.textbbox((0, 0), tagline, font=tag_font)
        tag_text_width = tag_box[2] - tag_box[0]
        pill_height = 30
        pill_width = max(52, int(tag_text_width) + 24)
        pill_x = right_x
        pill_y = card_y + card_height - 16 - pill_height
        draw.rounded_rectangle(
            (pill_x, pill_y, pill_x + pill_width, pill_y + pill_height),
            radius=15,
            fill=COLOR_ACCENT_SOFT,
        )
        draw_centered_text(
            draw,
            (pill_x, pill_y, pill_x + pill_width, pill_y + pill_height),
            tagline,
            tag_font,
            COLOR_ACCENT_DARK,
        )

    # 底部来源/口径声明；居中同样用 textbbox。
    footer = "数据来源：Bangumi API  ·  自定义在播热度榜，非官方排行"
    draw_centered_text(draw, (0, 1160, width, height - 14), footer, font_footer, COLOR_MUTED)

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

    return RenderResult(
        output_path=path,
        item_count=len(chosen),
        placeholder_subject_ids=tuple(placeholder_ids),
        columns=columns,
        rows=rows,
        card_height=card_height,
        canvas_width=width,
        canvas_height=height,
    )
