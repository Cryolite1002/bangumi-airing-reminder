from datetime import date

from bangumi_reminder.models import Episode, ProgressEvent, SubjectInfo
from bangumi_reminder.progress import (
    build_aired_progress,
    build_notification_message,
    format_episode_label,
    normalize_episodes,
    normalize_subject,
)


def raw_episode(episode_id, sort, airdate, *, type_=0, name_cn="", name=""):
    return {
        "id": episode_id,
        "type": type_,
        "sort": sort,
        "airdate": airdate,
        "name": name,
        "name_cn": name_cn,
    }


def make_progress(episodes, *, eps=12):
    info = SubjectInfo(subject_id=101, name="Alpha", name_cn="示例阿尔法", eps=eps)
    return build_aired_progress(info, normalize_episodes(episodes), date(2026, 12, 31))


def test_normalize_subject_uses_requested_id_and_display_title():
    info = normalize_subject(101, {"id": 101, "name": "Alpha", "name_cn": "示例阿尔法", "eps": 12})
    assert info.display_title == "示例阿尔法"
    assert info.eps == 12
    blank = normalize_subject(102, {"id": 102, "name": "Only Original", "name_cn": "", "eps": 0})
    assert blank.display_title == "Only Original"
    assert blank.eps is None
    detailed = normalize_subject(
        103,
        {
            "id": 103,
            "name": "Original",
            "name_cn": "示例",
            "eps": 12,
            "summary": "第一行\n  第二行  简介",
            "rating": {"score": 8.6},
            "images": {"medium": "https://img.example/103.jpg"},
        },
    )
    assert detailed.summary == "第一行 第二行 简介"
    assert detailed.score == 8.6
    assert detailed.cover_url == "https://img.example/103.jpg"


def test_normalize_episodes_filters_specials_duplicates_and_bad_dates():
    raw = [
        raw_episode(1, 1, "2026-12-20", name="ep1"),
        raw_episode(2, "2", "2026-12-27", name_cn="第二话"),
        raw_episode(2, 2, "2026-12-27", name="duplicate"),
        raw_episode(3, 3, "not-a-date", name="undated"),
        raw_episode(9, 9.5, "2026-12-31", type_=1, name="special"),
        {"id": 0, "type": 0, "sort": 4, "airdate": "2026-12-31"},
        "not-a-dict",
    ]
    episodes = normalize_episodes(raw)
    assert [e.episode_id for e in episodes] == [1, 2, 3]
    assert episodes[1].sort == 2.0
    assert episodes[2].airdate is None


def test_build_aired_progress_counts_today_selects_latest_and_next():
    raw = [
        raw_episode(3, 3, "2027-01-03", name_cn="第三话"),
        raw_episode(1, 1, "2026-12-20", name_cn="第一话"),
        raw_episode(4, 4, "", name_cn="未定"),
        raw_episode(2, 2, "2026-12-31", name_cn="第二话"),
        raw_episode(5, 5, "2027-01-10", name_cn="第五话"),
    ]
    progress = make_progress(raw, eps=12)
    assert [e.episode_id for e in progress.aired] == [1, 2]
    assert progress.aired_count == 2
    assert progress.latest_aired.episode_id == 2
    assert progress.latest_aired.sort == 2.0
    assert progress.next_episode.episode_id == 3
    assert progress.next_episode.airdate == "2027-01-03"
    assert progress.total_episodes == 12


def test_total_episodes_falls_back_to_known_episode_count():
    progress = make_progress([raw_episode(1, 1, "2026-12-01")], eps=None)
    assert progress.total_episodes == 1
    empty = make_progress([], eps=None)
    assert empty.total_episodes is None
    assert empty.latest_aired is None
    assert empty.next_episode is None


def test_format_episode_label():
    assert format_episode_label(Episode(1, 10.0, "orig", "第十话", "2026-12-01")) == "第 10 话「第十话」"
    assert format_episode_label(Episode(2, 10.5, "orig", "", "2026-12-01")) == "第 10.5 话「orig」"
    assert format_episode_label(Episode(3, None, "", "", None)) == "新一话"


def test_notification_single_new_episode_is_markdown_with_progress_and_next():
    progress = make_progress(
        [
            raw_episode(1, 1, "2026-12-20"),
            raw_episode(2, 2, "2026-12-27"),
            raw_episode(3, 3, "2026-12-31", name_cn="标题[测试]"),
            raw_episode(4, 4, "2027-01-07", name_cn="下一话"),
        ],
        eps=12,
    )
    event = ProgressEvent(progress=progress, new_episodes=(progress.aired[-1],))
    title, desp = build_notification_message([event], "2026-12-31T09:00:00+08:00")
    assert title == "追番更新｜示例阿尔法 更新至第 3 话"
    assert len(title) <= 60
    assert "## 追番更新提醒" in desp
    assert "**新播出**：[第 3 话「标题\\[测试\\]」](https://bgm.tv/ep/3)" in desp
    assert "**当前进度**：已播出 3 话 / 全 12 话" in desp
    assert "**下一话**：第 4 话「下一话」，2027-01-07" in desp
    assert "https://bgm.tv/subject/101" in desp


def test_notification_can_include_public_image_markdown_url():
    progress = make_progress([raw_episode(1, 1, "2026-12-31")], eps=1)
    event = ProgressEvent(progress=progress, new_episodes=(progress.aired[-1],))
    title, desp = build_notification_message(
        [event],
        "2026-12-31T09:00:00+08:00",
        image_urls=["https://raw.githubusercontent.com/u/r/abc/output/update_notification.png"],
    )
    assert title.startswith("追番更新｜")
    assert (
        "![追番更新通知图](https://raw.githubusercontent.com/u/r/abc/output/update_notification.png)"
        in desp
    )
    assert desp.index("![追番更新通知图]") < desp.index("### 示例阿尔法")
    # 空 URL 不会生成空图片。
    _, plain = build_notification_message([event], "2026-12-31T09:00:00+08:00", image_urls=["", "  "])
    assert "![追番更新通知图]" not in plain


def test_notification_aggregates_multiple_subjects_into_one_message():
    progress_a = make_progress(
        [raw_episode(1, 1, "2026-12-20"), raw_episode(2, 2, "2026-12-31")], eps=2
    )
    info_b = SubjectInfo(subject_id=202, name="Beta", name_cn="", eps=None)
    progress_b = build_aired_progress(
        info_b,
        normalize_episodes(
            [
                raw_episode(11, 11, "2026-12-30"),
                raw_episode(12, 12, "2026-12-31"),
                raw_episode(13, 13, "2027-01-06"),
            ]
        ),
        date(2026, 12, 31),
    )
    events = [
        ProgressEvent(progress=progress_a, new_episodes=(progress_a.aired[-1],)),
        ProgressEvent(progress=progress_b, new_episodes=(progress_b.aired[-1], progress_b.aired[0])),
    ]
    title, desp = build_notification_message(events, "2026-12-31T09:00:00+08:00")
    assert title == "追番更新｜2 部动画、共 3 集更新"
    assert "### 示例阿尔法" in desp
    assert "### Beta" in desp
    assert "**当前进度**：已播出 2 话 / 全 3 话" in desp
    assert "**下一话**：第 13 话，2027-01-06" in desp
