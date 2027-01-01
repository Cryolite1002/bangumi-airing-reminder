import json
from pathlib import Path

import pytest

from bangumi_reminder.hot import (
    NormalizationError,
    build_latest_payload,
    normalize_calendar,
    rank_subjects,
)
from bangumi_reminder.models import RankedSubject, SubjectSnapshot

FIXTURE = Path(__file__).parent / "fixtures" / "calendar_sample.json"


def load_calendar():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def make_subject(subject_id: int, **overrides) -> SubjectSnapshot:
    values = {
        "subject_id": subject_id,
        "name": f"name-{subject_id}",
        "name_cn": f"中文-{subject_id}",
        "score": 7.0,
        "rating_total": 100,
        "rating_rank": 1000,
        "doing": 500,
        "collect": 100,
        "wish": 100,
        "air_date": "2026-10-01",
        "air_weekday": 4,
        "total_episodes": 12,
        "cover_url": "",
    }
    values.update(overrides)
    return SubjectSnapshot(**values)


def test_normalize_filters_non_anime_and_dedupes_by_first_seen():
    subjects = normalize_calendar(load_calendar())
    assert [s.subject_id for s in subjects] == [101, 102, 103, 104, 106, 107]
    assert 105 not in {s.subject_id for s in subjects}


def test_normalize_maps_fields_and_handles_missing_optional_values():
    subjects = {s.subject_id: s for s in normalize_calendar(load_calendar())}

    first = subjects[101]
    assert first.name_cn == "示例阿尔法"
    assert first.score == 8.2
    assert first.rating_total == 3000
    assert first.doing == 12000
    assert first.wish == 5000
    assert first.total_episodes == 12
    assert first.cover_url.endswith("101-common.jpg")
    assert first.cover_medium_url.endswith("101-medium.jpg")

    sparse = subjects[106]
    assert sparse.name_cn == ""
    assert sparse.score is None
    assert sparse.rating_rank is None
    assert sparse.doing == 0
    assert sparse.total_episodes == 12
    assert sparse.cover_url.endswith("106-small.jpg")


def test_rank_uses_doing_then_rating_total_then_score_then_id():
    subjects = normalize_calendar(load_calendar())
    ranked = rank_subjects(subjects)
    assert [r.subject.subject_id for r in ranked] == [101, 104, 107, 102, 103, 106]
    assert [r.rank for r in ranked] == [1, 2, 3, 4, 5, 6]

    tied = [
        make_subject(20, score=7.5),
        make_subject(10, score=7.5),
        make_subject(30, score=7.5, rating_total=200),
        make_subject(40, doing=600, score=None),
    ]
    assert [r.subject.subject_id for r in rank_subjects(tied)] == [40, 30, 10, 20]


def test_display_title_falls_back_to_original_name_then_id():
    ranked = rank_subjects(normalize_calendar(load_calendar()))
    by_id = {r.subject.subject_id: r for r in ranked}
    assert by_id[101].display_title == "示例阿尔法"
    assert by_id[106].display_title == "Epsilon Sample"
    unnamed = RankedSubject(rank=1, subject=make_subject(1, name="", name_cn=""))
    assert unnamed.display_title == "#1"


def test_build_payload_exports_only_top_n_with_metric_metadata():
    ranked = rank_subjects(normalize_calendar(load_calendar()))
    payload = build_latest_payload(
        snapshot_date="2026-12-31",
        fetched_at="2026-12-31T09:00:00+08:00",
        ranked_all=ranked,
        top_n=3,
    )
    assert payload["schema_version"] == 1
    assert payload["candidate_count"] == 6
    assert payload["top_n"] == 3
    assert payload["item_count"] == 3
    assert payload["metric"] == "collection.doing"
    assert "非官方榜单" in payload["metric_description"]
    assert [x["subject_id"] for x in payload["items"]] == [101, 104, 107]
    assert payload["items"][0]["display_title"] == "示例阿尔法"
    assert payload["items"][0]["doing"] == 12000
    # 最外层提供的是渲染所需的稳定结构，不泄漏原始 calendar 包装层。
    assert "weekday" not in payload["items"][0]


def test_normalize_rejects_non_list_top_level():
    with pytest.raises(NormalizationError):
        normalize_calendar({"not": "a list"})  # type: ignore[arg-type]
