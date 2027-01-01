from pathlib import Path

import pytest
from PIL import Image

from bangumi_reminder.models import (
    AiredProgress,
    Episode,
    ProgressEvent,
    SubjectInfo,
)
from bangumi_reminder.update_render import (
    COLOR_NEW_BADGE,
    UPDATE_CANVAS_WIDTH,
    UPDATE_CARD_HEIGHT,
    UPDATE_CARD_WIDTH,
    UPDATE_COVER_HEIGHT,
    UPDATE_COVER_WIDTH,
    UPDATE_CARD_GAP,
    UPDATE_FOOTER_SPACE,
    UPDATE_HEADER_TOP,
    UPDATE_SINGLE_HEIGHT,
    UpdateCardItem,
    build_update_card_items,
    format_airdate,
    render_update_notification,
    truncate_summary,
)


def item(subject_id=101, title="学生会也有洞！", **overrides):
    values = {
        "subject_id": subject_id,
        "title": title,
        "episode_number": 10.0,
        "airdate": "2026-12-31",
        "score": 7.8,
        "summary": "这是一个测试用的一句话简介，用来验证更新通知图里的可选简介能够正常换行和截断。",
        "cover_url": f"https://example.invalid/{subject_id}.jpg",
        "new_episode_count": 1,
        "aired_count": 10,
        "total_episodes": 12,
    }
    values.update(overrides)
    return UpdateCardItem(**values)


def ok_loader(url):
    return Image.new("RGB", (360, 500), (70, 130, 190))


def test_truncate_summary_and_format_airdate():
    assert truncate_summary("  a\n b  ", 60) == "a b"
    long = "简" * 61
    result = truncate_summary(long, 60)
    assert result == "简" * 60 + "…"
    assert len(result) == 61
    assert truncate_summary("短简介", 60) == "短简介"
    assert format_airdate("2026-12-31") == "2026-12-31 · 周四"
    assert format_airdate(None) == "日期未定"
    assert format_airdate("bad-date") == "bad-date"


def test_build_update_card_items_uses_latest_new_episode_and_subject_metadata():
    subject = SubjectInfo(
        subject_id=101,
        name="Alpha",
        name_cn="示例阿尔法",
        eps=12,
        summary="  测试   简介 ",
        score=8.6,
        cover_url="https://img.example/101.jpg",
    )
    ep1 = Episode(1, 9.0, "nine", "第九话", "2026-12-24")
    ep2 = Episode(2, 10.0, "ten", "第十话", "2026-12-31")
    progress = AiredProgress(subject, (ep1, ep2), (ep1, ep2), None)
    event = ProgressEvent(progress=progress, new_episodes=(ep1, ep2))
    items = build_update_card_items([event])
    assert len(items) == 1
    card = items[0]
    assert card.title == "示例阿尔法"
    assert card.episode_number == 10.0
    assert card.airdate == "2026-12-31"
    assert card.summary == "  测试   简介 "
    assert card.score == 8.6
    assert card.cover_url == "https://img.example/101.jpg"
    assert card.new_episode_count == 2
    assert card.aired_count == 2
    assert card.total_episodes == 12


def test_render_single_update_is_750x1000_centered_card_with_required_colors(tmp_path):
    output = tmp_path / "output" / "update_notification.png"
    result = render_update_notification(
        [item(title="这是一个非常非常长以便测试两行省略号的更新通知番名")],
        output,
        checked_at="2026-12-31T09:00:00+08:00",
        cover_loader=ok_loader,
    )
    assert output.is_file()
    assert result.canvas_width == UPDATE_CANVAS_WIDTH == 750
    assert result.canvas_height == UPDATE_SINGLE_HEIGHT == 1000
    assert result.item_count == 1
    assert result.card_height == UPDATE_CARD_HEIGHT == 660
    assert result.placeholder_subject_ids == ()
    with Image.open(output) as image:
        assert image.size == (750, 1000)
        assert image.mode == "RGB" and image.format == "PNG"
        colors = dict((color, count) for count, color in image.getcolors(maxcolors=10_000_000))
        # 强调色用于“第 X 话”和进度条；NEW 标签使用独立红色圆角矩形。
        assert colors.get((91, 141, 239), 0) > 100
        assert colors.get(COLOR_NEW_BADGE, 0) > 200
        # 卡片中心在画布中心 (750x1000 的卡片 top=170)。
        card_x = (750 - UPDATE_CARD_WIDTH) // 2
        card_y = (1000 - UPDATE_CARD_HEIGHT) // 2
        assert card_y == 170
        assert image.getpixel((card_x + UPDATE_CARD_WIDTH // 2, card_y + 8)) == (255, 255, 255)
        # NEW 标签在卡片右上区域。
        badge_crop = image.crop((card_x + UPDATE_CARD_WIDTH - 130, card_y + 20, card_x + UPDATE_CARD_WIDTH - 20, card_y + 70))
        assert any(color == COLOR_NEW_BADGE for _, color in badge_crop.getcolors(maxcolors=100000))


def test_render_multiple_updates_stacks_into_one_taller_image(tmp_path):
    output = tmp_path / "multi.png"
    items = [
        item(101, "第一部更新的动画"),
        item(202, "第二部更新的动画", episode_number=5.0, new_episode_count=3, airdate=None, score=None, summary=""),
    ]
    result = render_update_notification(items, output, checked_at="2026-12-31", cover_loader=ok_loader)
    expected_height = 164 + 2 * 660 + 1 * 24 + 96
    assert result.item_count == 2
    assert result.canvas_width == 750
    assert result.canvas_height == expected_height == 1604
    assert not output.with_name(output.name + ".tmp").exists()
    with Image.open(output) as image:
        assert image.size == (750, expected_height)
        # 两张卡片各有一个 NEW 标签色块。
        positions = [
            (card_y + 20, card_y + 70)
            for card_y in (
                UPDATE_HEADER_TOP,
                UPDATE_HEADER_TOP + UPDATE_CARD_HEIGHT + UPDATE_CARD_GAP,
            )
        ]
        for top, bottom in positions:
            crop = image.crop((500, top, 720, bottom))
            assert any(color == COLOR_NEW_BADGE for _, color in crop.getcolors(maxcolors=100000))


def test_failed_or_missing_update_cover_uses_solid_placeholder_with_initial(tmp_path):
    output = tmp_path / "fallback.png"
    calls = []

    def loader(url):
        calls.append(url)
        if "raise" in url:
            raise RuntimeError("broken image")
        return None

    items = [
        item(2, "魔法少女", cover_url="https://example.invalid/return-none.jpg"),
        item(3, "科幻日常", cover_url="https://example.invalid/raise.jpg"),
        item(4, "恋爱喜剧", cover_url=""),
    ]
    result = render_update_notification(items, output, checked_at="2026-12-31", cover_loader=loader)
    assert result.item_count == 3
    assert result.placeholder_subject_ids == (2, 3, 4)
    assert len(calls) == 2
    with Image.open(output) as image:
        # 第一张卡片的封面位置：纯色占位色由 subject_id=2 决定。
        first_card_y = UPDATE_HEADER_TOP
        card_x = (750 - UPDATE_CARD_WIDTH) // 2
        cover_x = card_x + 34
        cover_y = first_card_y + 52
        assert image.getpixel((cover_x + 12, cover_y + 45)) == (255, 129, 115)
        assert image.getpixel((cover_x, cover_y)) != (255, 129, 115)  # 圆角外部透明白底
    assert UPDATE_COVER_WIDTH == 180 and UPDATE_COVER_HEIGHT == 250


def test_update_render_rejects_empty_items_and_bad_font(tmp_path):
    from bangumi_reminder.monthly_render import RenderError

    with pytest.raises(RenderError, match="没有可渲染"):
        render_update_notification([], tmp_path / "x.png")
    with pytest.raises(RenderError, match="字体文件不存在"):
        render_update_notification([item()], tmp_path / "x.png", bold_font_path=tmp_path / "missing.ttf")
