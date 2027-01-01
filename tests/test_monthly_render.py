import io
from pathlib import Path

import pytest
import requests
from PIL import Image, ImageDraw, ImageFont

from bangumi_reminder.client import BangumiNetworkError
from bangumi_reminder.models import RankedSubject, SubjectSnapshot
from bangumi_reminder.monthly_render import (
    CANVAS_HEIGHT,
    CANVAS_WIDTH,
    CoverLoader,
    MonthlyCardItem,
    _placeholder_cover,
    collect_monthly_cards,
    draw_centered_text,
    ellipsize_text,
    pick_theme_tag,
    render_monthly_top10,
    resolve_font_paths,
    wrap_title,
)


def fonts():
    bold, regular = resolve_font_paths()
    return bold, regular


def sample_subject(sid, title, weekday=4, medium=""):
    return SubjectSnapshot(
        subject_id=sid,
        name=f"Original {sid}",
        name_cn=title,
        score=8.6,
        rating_total=1200,
        rating_rank=300,
        doing=10000 - sid,
        collect=5000,
        wish=6000,
        air_date="2026-10-05",
        air_weekday=weekday,
        total_episodes=12,
        cover_url=f"https://example.invalid/{sid}-common.jpg",
        cover_medium_url=medium,
    )


def card_items():
    titles = [
        "这是一个非常非常非常非常非常长的日本动画标题应该被截断加省略号",
        "示例第二部",
        "示例第三部",
        "示例第四部",
        "示例第五部",
        "示例第六部",
        "示例第七部",
        "示例第八部",
        "示例第九部",
        "示例第十部",
    ]
    return [
        MonthlyCardItem(
            rank=i,
            subject_id=i,
            title=title,
            score=8.0 + i / 10,
            tagline="这是一个很长很长很长的标签名称用于测试省略号" if i == 1 else ["奇幻", "冒险", "日常"][i % 3],
            cover_url="" if i == 4 else f"https://example.invalid/{i}.jpg",
        )
        for i, title in enumerate(titles, 1)
    ]


def test_draw_centered_text_uses_real_bbox_and_is_pixel_centered():
    bold, _ = fonts()
    font = ImageFont.truetype(str(bold), 26)
    image = Image.new("RGB", (220, 90), "white")
    draw = ImageDraw.Draw(image)
    draw_centered_text(draw, (0, 0, 220, 90), "测试ABC", font, (0, 0, 0))
    diff = Image.new("RGB", image.size, "white")
    from PIL import ImageChops

    bbox = ImageChops.difference(image, diff).getbbox()
    assert bbox is not None
    left, top, right, bottom = bbox
    assert abs(left - (220 - right)) <= 2
    assert abs(top - (90 - bottom)) <= 2


def test_ellipsize_and_wrap_respect_measured_pixel_width():
    bold, _ = fonts()
    font = ImageFont.truetype(str(bold), 26)
    image = Image.new("RGB", (10, 10), "white")
    draw = ImageDraw.Draw(image)

    short = ellipsize_text(draw, "短标题", font, 190)
    assert short == "短标题"
    long = ellipsize_text(draw, "这是一个非常非常长的标题", font, 120)
    assert long.endswith("…")
    box = draw.textbbox((0, 0), long, font=font)
    assert box[2] - box[0] <= 120

    lines = wrap_title(draw, "这是一个非常非常非常非常长的标题需要截断处理", font, 120, max_lines=2)
    assert len(lines) == 2
    assert lines[-1].endswith("…")
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        assert bbox[2] - bbox[0] <= 120


def test_wrap_title_prefers_latin_word_boundaries():
    bold, _ = fonts()
    font = ImageFont.truetype(str(bold), 32)
    image = Image.new("RGB", (10, 10), "white")
    draw = ImageDraw.Draw(image)
    lines = wrap_title(
        draw,
        "BanG Dream! MyGO!!!!!! // Ave Mujica - The Die is Cast",
        font,
        230,
        max_lines=2,
    )
    assert len(lines) == 2
    assert lines[0] == "BanG Dream!"
    assert lines[-1].endswith("…")
    assert all(line.strip() != "M" for line in lines)
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        assert bbox[2] - bbox[0] <= 230


def test_placeholder_cover_is_solid_color_with_centered_initial():
    bold, _ = fonts()
    font = ImageFont.truetype(str(bold), 48)
    placeholder = _placeholder_cover("示例阿尔法", 1, font)
    assert placeholder.size == (100, 140)
    # 圆角外部透明；中间有白色首字像素；底色区域为纯色。
    assert placeholder.getpixel((0, 0))[3] == 0
    colors = placeholder.getcolors(maxcolors=100000)
    assert len(colors) > 2  # 底色、白字、抗锯齿边缘
    solid_pixels = [count for count, rgba in colors if rgba[:3] == (91, 141, 239) and rgba[3] == 255]
    assert solid_pixels and solid_pixels[0] > 500


def test_render_top10_layout_and_placeholders_for_missing_or_failed_covers(tmp_path):
    output = tmp_path / "output" / "monthly_top10.png"
    calls = []

    def loader(url):
        calls.append(url)
        if url.endswith("/2.jpg"):
            return None  # 下载失败语义
        if url.endswith("/3.jpg"):
            raise RuntimeError("decode exploded")
        return Image.new("RGB", (200, 300), (30 + len(calls) * 10, 100, 170))

    result = render_monthly_top10(
        card_items(),
        output,
        snapshot_date="2026-12-31",
        cover_loader=loader,
    )
    assert output.is_file()
    with Image.open(output) as image:
        assert image.size == (750, 1200)
        assert image.mode == "RGB"
        assert image.format == "PNG"

    assert result.canvas_width == CANVAS_WIDTH == 750
    assert result.canvas_height == CANVAS_HEIGHT == 1200
    assert result.columns == 2
    assert result.rows == 5
    assert result.card_height == 189
    assert result.item_count == 10
    # 下载失败、抛异常、URL 为空都必须保留卡片并记录占位。
    assert result.placeholder_subject_ids == (2, 3, 4)
    assert len(calls) == 9
    assert "https://example.invalid/4.jpg" not in calls


def test_render_rejects_empty_items_and_bad_explicit_font(tmp_path):
    from bangumi_reminder.monthly_render import RenderError

    with pytest.raises(RenderError, match="没有可渲染"):
        render_monthly_top10([], tmp_path / "x.png")
    with pytest.raises(RenderError, match="字体文件不存在"):
        render_monthly_top10(
            card_items()[:1],
            tmp_path / "x.png",
            bold_font_path=tmp_path / "missing.ttf",
        )


class DummyDetailClient:
    def __init__(self):
        self.calls = []

    def fetch_subject(self, sid):
        self.calls.append(sid)
        if sid == 104:
            raise BangumiNetworkError("detail unavailable")
        if sid == 106:
            return {"id": sid, "tags": [], "images": {}}
        return {
            "id": sid,
            "tags": [{"name": "奇幻", "count": 99}, {"name": "冒险", "count": 50}],
            "images": {"medium": f"https://img.example/{sid}-medium.jpg"},
            "summary": "不应影响任务一",
        }


def test_collect_monthly_cards_enriches_tag_and_medium_with_fallback():
    top = [
        RankedSubject(1, sample_subject(101, "示例一", weekday=1, medium="https://calendar/101-m.jpg")),
        RankedSubject(2, sample_subject(104, "示例二", weekday=4, medium="https://calendar/104-m.jpg")),
        RankedSubject(3, sample_subject(106, "示例三", weekday=6)),
    ]
    client = DummyDetailClient()
    sleeps = []
    collection = collect_monthly_cards(top, client=client, interval=0.25, sleep=sleeps.append)
    assert [x.subject_id for x in collection.items] == [101, 104, 106]
    assert collection.items[0].tagline == "奇幻"
    assert collection.items[0].cover_url == "https://img.example/101-medium.jpg"
    assert collection.items[1].tagline == "周四"
    assert collection.items[1].cover_url == "https://calendar/104-m.jpg"
    assert collection.items[2].tagline == "周六"
    assert collection.items[2].cover_url == ""
    assert collection.detail_fallback_ids == (104,)
    assert sleeps == [0.25, 0.25]


def test_pick_theme_tag_skips_dates_studios_aliases_and_source_metadata():
    # 使用 2026-12-31 实际从 Bangumi 取到的 tags 顺序作为回归样例。
    assert pick_theme_tag({"tags": [{"name": "校园"}, {"name": "喜剧"}, {"name": "漫画改"}]}) == "校园"
    assert pick_theme_tag(
        {"tags": [{"name": "ONEPIECE"}, {"name": "海贼王"}, {"name": "热血"}, {"name": "战斗"}]}
    ) == "热血"
    assert pick_theme_tag(
        {"tags": [{"name": "柯南"}, {"name": "-完结摇摇无指日……"}, {"name": "推理"}]}
    ) == "推理"
    assert pick_theme_tag(
        {"tags": [{"name": "漫画改"}, {"name": "2026年10月"}, {"name": "赌博"}, {"name": "投资"}]}
    ) == "赌博"
    assert pick_theme_tag(
        {"tags": [{"name": "2026年10月"}, {"name": "萝莉"}, {"name": "奇幻"}, {"name": "轻小说改"}]}
    ) == "奇幻"
    assert pick_theme_tag(
        {"tags": [{"name": "2026年10月"}, {"name": "卖肉"}, {"name": "恋爱"}, {"name": "喜剧"}]}
    ) == "恋爱"
    assert pick_theme_tag(
        {"tags": [{"name": "2026年10月"}, {"name": "P.A.WORKS"}, {"name": "异世界"}, {"name": "奇幻"}]}
    ) == "异世界"
    assert pick_theme_tag(
        {"tags": [{"name": "2026年10月"}, {"name": "J.C.STAFF"}, {"name": "战斗"}, {"name": "科幻"}]}
    ) == "战斗"
    assert pick_theme_tag({"tags": [{"name": "2026年10月"}, {"name": "推理"}, {"name": "悬疑"}]}) == "推理"
    assert pick_theme_tag(
        {"tags": [{"name": "TRIGGER"}, {"name": "科幻"}, {"name": "原创"}, {"name": "赛博朋克"}]}
    ) == "科幻"
    # 只有制作公司、别名、日期等元数据时，不硬拿元数据当题材；留给调用方回退星期。
    assert pick_theme_tag({"tags": [{"name": "TRIGGER"}, {"name": "2026年10月"}, {"name": "原创"}]}) == ""
    assert pick_theme_tag({"tags": [{"name": "少年向"}]}) == "少年向"


class FakeImageResponse:
    def __init__(self, status=200, body=b"", headers=None):
        self.status_code = status
        self.body = body
        self.headers = headers or {}
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True
        return False

    def iter_content(self, chunk_size):
        if isinstance(self.body, Exception):
            raise self.body
        for i in range(0, len(self.body), chunk_size):
            yield self.body[i : i + chunk_size]


class FakeImageSession:
    def __init__(self, response):
        self.response = response
        self.calls = []
        self.trust_env = True

    def get(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        if isinstance(self.response, Exception):
            raise self.response
        return self.response

    def close(self):
        pass


def test_cover_loader_uses_timeout_and_returns_none_on_failures():
    buffer = io.BytesIO()
    Image.new("RGB", (80, 112), "navy").save(buffer, format="PNG")
    session = FakeImageSession(FakeImageResponse(body=buffer.getvalue()))
    loader = CoverLoader(timeout_seconds=7, user_agent="ua-test", trust_env_proxy=False, session=session)
    image = loader.fetch("https://img.example/ok.png")
    assert isinstance(image, Image.Image) and image.size == (80, 112)
    call = session.calls[0]
    assert call["timeout"] == 7
    assert call["headers"]["User-Agent"] == "ua-test"
    assert session.trust_env is False

    assert CoverLoader(timeout_seconds=1, user_agent="x", session=FakeImageSession(requests.exceptions.Timeout("t"))).fetch("https://x") is None
    assert CoverLoader(timeout_seconds=1, user_agent="x", session=FakeImageSession(FakeImageResponse(status=404, body=b"no"))).fetch("https://x") is None
    assert CoverLoader(timeout_seconds=1, user_agent="x", session=FakeImageSession(FakeImageResponse(body=b"not an image"))).fetch("https://x") is None
    assert CoverLoader(timeout_seconds=1, user_agent="x", session=FakeImageSession(FakeImageResponse(body=b"a" * 20)), max_bytes=10).fetch("https://x") is None
    assert loader.fetch("file:///local.png") is None
