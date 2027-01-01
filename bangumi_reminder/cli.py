"""命令行入口，供 main.py 调用。"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from dataclasses import replace
from pathlib import Path
from typing import Sequence

from .client import BangumiClient, BangumiError
from .config import AppConfig, ConfigError, load_config
from .delivery import build_monthly_notification, monthly_push_due
from .hot import NormalizationError
from .monthly_render import (
    CoverLoader,
    RenderError,
    RenderResult,
    collect_monthly_cards,
    render_monthly_top10,
)
from .models import AiredProgress
from .notifications import NotificationError, ServerChanNotifier, build_serverchan_notifier
from .pipeline import RunResult, run_once
from .progress import (
    ProgressDataError,
    build_notification_message,
    format_episode_label,
)
from .progress_pipeline import ProgressRunResult, run_progress_once
from .progress_state_file import (
    ProgressStateFileError,
    export_progress_state,
    import_progress_state,
)
from .progress_store import ProgressStore
from .publish import GitRawPublisher, ImagePublishError, wait_for_public_url
from .update_render import (
    UpdateRenderResult,
    build_update_card_items,
    render_update_notification,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Bangumi 在播热门榜 + 追番更新提醒（Pillow 图片 + Server酱）。"
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "config.yaml",
        help="配置文件路径（默认：项目目录下的 config.yaml）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只抓取、计算并打印；不写 SQLite/JSON/PNG，也不发送 Server酱、不更新通知状态",
    )
    parser.add_argument(
        "--only",
        choices=("all", "hot", "progress"),
        default="all",
        help="all=热门榜+追番进度（默认）；hot=只跑本月热门；progress=只检查追番进度",
    )
    parser.add_argument(
        "--from-file",
        type=Path,
        metavar="RAW_JSON",
        help="离线调试热门榜：从保存的 /calendar 原始 JSON 读取；此模式只跑 hot",
    )
    parser.add_argument(
        "--publish-images",
        action="store_true",
        help=(
            "GitHub Actions 用：把生成的 PNG 与追番状态提交并推送到当前仓库，"
            "再用 raw 公开 URL 发送带图 Server酱消息"
        ),
    )
    return parser


class _FixtureClient:
    def __init__(self, path: Path) -> None:
        self.path = path

    def fetch_calendar(self) -> list[dict]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise OSError(f"无法读取离线响应文件 {self.path}: {exc}") from exc
        if not isinstance(payload, list):
            raise NormalizationError("离线响应文件的顶层必须是 JSON 数组")
        return payload


def _format_score(value: float | None) -> str:
    return f"{value:.2f}" if value is not None else "暂无"


def _print_hot_result(result: RunResult, *, from_file: Path | None) -> None:
    mode = "实时抓取" if from_file is None else f"离线响应 {from_file}"
    print(f"数据来源：{mode}")
    print(f"快照日期：{result.snapshot_date}（Asia/Shanghai）")
    print(f"有效候选：{result.candidate_count} 部动画；展示前 {len(result.top)} 名")
    print("排序口径：当前在看人数 collection.doing，高到低")
    print("-" * 72)
    for item in result.top:
        subject = item.subject
        print(
            f"{item.rank:>2}. {item.display_title}  "
            f"在看 {subject.doing:,}  评分 {_format_score(subject.score)} "
            f"({subject.rating_total:,} 人评分)"
        )
    print("-" * 72)
    if result.persisted:
        print(f"SQLite：已写入 {result.candidate_count} 条 → {result.db_path}")
        print(f"渲染输入：已导出 Top {len(result.top)} → {result.latest_json_path}")
    else:
        print("dry-run：未写入 SQLite 和 latest_hot.json")


def _progress_summary(progress: AiredProgress) -> str:
    latest = progress.latest_aired
    latest_text = format_episode_label(latest) if latest is not None else "暂无已播章节"
    total_text = (
        f"全 {progress.total_episodes} 话"
        if progress.total_episodes is not None
        else "总集数未知"
    )
    text = f"已播出 {progress.aired_count} 话 / {total_text}，最新：{latest_text}"
    next_episode = progress.next_episode
    if next_episode is None:
        text += "；暂无已排期的下一话"
    else:
        date_text = next_episode.airdate or "日期未定"
        text += f"；下一话：{format_episode_label(next_episode)}（{date_text}）"
    return text


def _print_progress_result(result: ProgressRunResult, config: AppConfig) -> None:
    print("\n===== 追番更新进度 =====")
    if result.tracked_count == 0:
        print("progress.tracked_subjects 为空，已跳过（在 config.yaml 填入想追踪的条目 ID）")
        return

    print(f"检查时间：{result.checked_at}")
    print(
        f"关注 {result.tracked_count} 部；成功抓取 {len(result.subjects)} 部；"
        f"失败 {len(result.failures)} 部"
    )
    baseline_ids = set(result.baseline_subject_ids)
    events_by_id = {event.progress.subject.subject_id: event for event in result.events}
    for progress in result.subjects:
        subject_id = progress.subject.subject_id
        title = progress.subject.display_title
        event = events_by_id.get(subject_id)
        if subject_id in baseline_ids:
            tag = "基线"
            extra = "首次记录，不发送历史集数"
        elif event is not None:
            tag = "已提醒" if result.notification_status == "sent" else "发现新集"
            new_labels = "、".join(format_episode_label(ep) for ep in event.new_episodes)
            extra = f"本次新增 {len(event.new_episodes)} 集：{new_labels}"
        else:
            tag = "无新增"
            extra = ""
        print(f"[{tag}] {title}（#{subject_id}）：{_progress_summary(progress)}")
        if extra:
            print(f"         {extra}")

    for subject_id, message in result.failures:
        print(f"[失败] #{subject_id}：{message}", file=sys.stderr)
    print(f"通知结果：{result.notification_detail}")


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 1

    if args.from_file is not None and args.only == "progress":
        print("[错误] --from-file 仅用于离线调试热门榜，不能与 --only progress 同时使用", file=sys.stderr)
        return 2
    if args.publish_images and args.dry_run:
        print("[错误] --publish-images 不能与 --dry-run 同时使用", file=sys.stderr)
        return 2
    if args.publish_images and args.from_file is not None:
        print("[错误] --publish-images 不能与离线样例 --from-file 同时使用", file=sys.stderr)
        return 2

    run_hot = args.only in ("all", "hot")
    run_progress = args.only in ("all", "progress") and args.from_file is None
    exit_code = 0
    hot_result: RunResult | None = None
    progress_result: ProgressRunResult | None = None
    render_result: RenderResult | None = None
    detail_fallback_ids: tuple[int, ...] = ()
    update_render_result: UpdateRenderResult | None = None
    notifier: ServerChanNotifier | None = None
    publisher = GitRawPublisher(config.source_path.parent) if args.publish_images else None
    published_urls: dict[Path, str] = {}
    monthly_push_status = "skipped"
    monthly_push_detail = ""
    state_counts: tuple[int, int] | None = None

    # 热门榜的月卡推送也需要通知器（--only hot --publish-images 时没有 run_progress）。
    if not args.dry_run and (run_progress or (run_hot and args.publish_images)):
        notifier = build_serverchan_notifier(config.notify)

    # Actions/新机器：先从仓库状态文件恢复基线、已处理章节和通知去重状态。
    if run_progress and not args.dry_run and config.progress.tracked_subjects:
        try:
            with ProgressStore(config.hot.db_path) as store:
                imported = import_progress_state(store, config.state.progress_state_path)
            if imported != (0, 0):
                print(
                    f"状态恢复：从 {config.state.progress_state_path} 导入 "
                    f"{imported[0]} 部作品、{imported[1]} 个已播章节"
                )
        except (ProgressStateFileError, sqlite3.Error, OSError) as exc:
            print(f"[状态导入错误] {exc}", file=sys.stderr)
            return 1

    if run_hot:
        try:
            if args.from_file is not None:
                fixture_path = args.from_file.expanduser().resolve()
                hot_result = run_once(config, _FixtureClient(fixture_path), persist=not args.dry_run)
            else:
                with BangumiClient(config.http) as client:
                    hot_result = run_once(config, client, persist=not args.dry_run)
        except (BangumiError, NormalizationError, sqlite3.Error, OSError, ValueError) as exc:
            print(f"[热门榜错误] {exc}", file=sys.stderr)
            exit_code = 1

    # 只有实时热门榜成功写库后才补充详情并渲染图片；dry-run 与离线样例不生成正式图片。
    if (
        run_hot
        and hot_result is not None
        and hot_result.persisted
        and args.from_file is None
    ):
        try:
            with BangumiClient(config.http) as detail_client:
                collection = collect_monthly_cards(
                    hot_result.top,
                    client=detail_client,
                    interval=config.render.detail_request_interval_seconds,
                )
            detail_fallback_ids = collection.detail_fallback_ids
            with CoverLoader(
                timeout_seconds=config.render.image_timeout_seconds,
                user_agent=config.http.user_agent,
                trust_env_proxy=config.http.trust_env_proxy,
            ) as cover_loader:
                render_result = render_monthly_top10(
                    collection.items,
                    config.render.monthly_output_path,
                    snapshot_date=hot_result.snapshot_date,
                    bold_font_path=config.render.bold_font_path,
                    regular_font_path=config.render.regular_font_path,
                    cover_loader=cover_loader.fetch,
                )
        except (BangumiError, RenderError, OSError, ValueError) as exc:
            print(f"[渲染错误] {exc}", file=sys.stderr)
            exit_code = 1

    if run_progress:
        try:
            # 发布模式先不发文字，等图片渲染/提交/公开后再发带图消息。
            pipeline_notifier = None if args.publish_images else notifier
            if not config.progress.tracked_subjects:
                progress_result = run_progress_once(
                    config,
                    None,  # type: ignore[arg-type]
                    notifier=pipeline_notifier,
                    persist=not args.dry_run,
                )
            else:
                with BangumiClient(config.http) as client:
                    progress_result = run_progress_once(
                        config,
                        client,
                        notifier=pipeline_notifier,
                        persist=not args.dry_run,
                    )
        except (BangumiError, ProgressDataError, sqlite3.Error, OSError, ValueError) as exc:
            print(f"[追番进度错误] {exc}", file=sys.stderr)
            exit_code = 1

    # 只有真正发现新增已播集时才生成更新通知图；无更新不覆盖旧图。
    if progress_result is not None and progress_result.events and not args.dry_run:
        try:
            update_items = build_update_card_items(progress_result.events)
            with CoverLoader(
                timeout_seconds=config.render.image_timeout_seconds,
                user_agent=config.http.user_agent,
                trust_env_proxy=config.http.trust_env_proxy,
            ) as cover_loader:
                update_render_result = render_update_notification(
                    update_items,
                    config.render.update_output_path,
                    checked_at=progress_result.checked_at,
                    bold_font_path=config.render.bold_font_path,
                    regular_font_path=config.render.regular_font_path,
                    cover_loader=cover_loader.fetch,
                )
        except (RenderError, OSError, ValueError) as exc:
            print(f"[更新通知图渲染错误] {exc}", file=sys.stderr)
            exit_code = 1

    # ---------- GitHub Actions 发布模式：图片入库/公开 → Server酱带图消息 → 标记通知 → 导出状态 ----------
    if args.publish_images and publisher is not None and not args.dry_run:
        image_paths: list[Path] = []
        if render_result is not None:
            image_paths.append(render_result.output_path)
        if update_render_result is not None:
            image_paths.append(update_render_result.output_path)
        publish_failed = False
        if image_paths:
            date_text = (
                hot_result.snapshot_date
                if hot_result is not None
                else progress_result.snapshot_date
                if progress_result is not None
                else "update"
            )
            try:
                published_urls = publisher.publish_images(
                    image_paths,
                    f"chore: update generated images {date_text}",
                )
                for path, url in published_urls.items():
                    print(f"公开图片：{url}")
            except ImagePublishError as exc:
                publish_failed = True
                exit_code = 1
                print(f"[图片发布错误] {exc}", file=sys.stderr)

        monthly_url = (
            published_urls.get(render_result.output_path.resolve())
            if render_result is not None
            else None
        )
        update_url = (
            published_urls.get(update_render_result.output_path.resolve())
            if update_render_result is not None
            else None
        )

        # 追番更新：检测 → 渲染 → 发布 → 带图推送 → 成功后才标记 handled_at/notified_at。
        if progress_result is not None and progress_result.events:
            event_count = sum(len(event.new_episodes) for event in progress_result.events)
            status = "failed"
            detail = ""
            if publish_failed or update_url is None:
                detail = "更新通知图未能发布到公网 CDN URL；未发送 Server酱，保留待通知状态，下次重试"
            elif notifier is None:
                status = "disabled"
                detail = (
                    f"发现 {len(progress_result.events)} 部作品共 {event_count} 集新播出，"
                    f"图片已公开为 {update_url}，但 Server酱未启用"
                    f"（检查 notify.serverchan.enabled 和环境变量 {config.notify.key_env}）；"
                    "已保留待通知，配置后下次补发"
                )
            else:
                title = ""
                try:
                    if not wait_for_public_url(update_url, user_agent=config.http.user_agent):
                        detail = f"公开图片 URL 在等待时间内不可访问：{update_url}；未发送，保留待通知"
                    else:
                        title, desp = build_notification_message(
                            progress_result.events,
                            progress_result.checked_at,
                            image_urls=[update_url],
                        )
                        notifier.send(title, desp)
                        with ProgressStore(config.hot.db_path) as store:
                            store.mark_notified(list(progress_result.events), progress_result.checked_at)
                except NotificationError as exc:
                    detail = f"Server酱带图推送失败：{exc}；已保留待通知状态，下次重试"
                else:
                    if title:
                        status = "sent"
                        detail = (
                            f"Server酱带图推送成功：{title}（{len(progress_result.events)} 部作品，"
                            f"{event_count} 集新播出）"
                        )
            progress_result = replace(
                progress_result,
                notification_status=status,
                notification_detail=detail,
            )

        # 本月热门：按配置频率（默认每周一）推送；同一次运行图片已在上方一并提交。
        if (
            hot_result is not None
            and render_result is not None
            and monthly_push_due(config.monthly_notify, hot_result.snapshot_date)
        ):
            if publish_failed or monthly_url is None:
                monthly_push_status = "failed"
                monthly_push_detail = "月卡图片未能发布到公网；未发送"
                exit_code = 1
            elif notifier is None:
                monthly_push_status = "disabled"
                monthly_push_detail = (
                    f"图片已公开为 {monthly_url}，但 Server酱未启用"
                    f"（检查 {config.notify.key_env}）；本次月卡未推送"
                )
                exit_code = 1
            else:
                try:
                    if not wait_for_public_url(monthly_url, user_agent=config.http.user_agent):
                        raise NotificationError(f"公开图片 URL 不可访问: {monthly_url}")
                    title, desp = build_monthly_notification(
                        hot_result.snapshot_date, monthly_url
                    )
                    notifier.send(title, desp)
                except NotificationError as exc:
                    monthly_push_status = "failed"
                    monthly_push_detail = f"Server酱月卡推送失败：{exc}"
                    exit_code = 1
                else:
                    monthly_push_status = "sent"
                    monthly_push_detail = f"Server酱带图推送成功：{title}"
        elif render_result is not None and not monthly_push_due(
            config.monthly_notify,
            hot_result.snapshot_date if hot_result is not None else "",
        ):
            monthly_push_status = "not_due"
            monthly_push_detail = (
                f"频率 {config.monthly_notify.cadence}，今天不推送（图片已生成并提交）"
            )

    # 本地或 Actions 都在每轮成功后导出可提交的状态文件；Actions 再提交并 push。
    if (
        progress_result is not None
        and not args.dry_run
        and config.progress.tracked_subjects
    ):
        try:
            with ProgressStore(config.hot.db_path) as store:
                exported = export_progress_state(store, config.state.progress_state_path)
            state_counts = (
                len(exported["progress_state"]),
                len(exported["progress_episodes"]),
            )
            if args.publish_images and publisher is not None:
                publisher.commit_and_push(
                    [config.state.progress_state_path],
                    f"chore: persist Bangumi progress state {progress_result.snapshot_date}",
                )
        except (sqlite3.Error, OSError, ImagePublishError) as exc:
            exit_code = 1
            print(f"[状态持久化错误] {exc}", file=sys.stderr)

    if hot_result is not None:
        _print_hot_result(hot_result, from_file=args.from_file)
        if render_result is not None:
            print(
                f"图片：已生成 → {render_result.output_path} "
                f"（{render_result.canvas_width}×{render_result.canvas_height}，"
                f"{render_result.columns} 列 × {render_result.rows} 行，"
                f"卡片高 {render_result.card_height}px）"
            )
            if detail_fallback_ids:
                print(
                    f"详情回退：{len(detail_fallback_ids)} 条使用放送星期/日历封面 "
                    f"{detail_fallback_ids}"
                )
            if render_result.placeholder_subject_ids:
                print(
                    f"封面占位：{len(render_result.placeholder_subject_ids)} 张使用纯色占位块 "
                    f"{render_result.placeholder_subject_ids}"
                )
    if progress_result is not None:
        _print_progress_result(progress_result, config)
        if update_render_result is not None:
            print(
                f"更新通知图：已生成 → {update_render_result.output_path} "
                f"（{update_render_result.canvas_width}×{update_render_result.canvas_height}，"
                f"{update_render_result.item_count} 部作品）"
            )
            if update_render_result.placeholder_subject_ids:
                print(
                    f"更新图封面占位：{len(update_render_result.placeholder_subject_ids)} 张 "
                    f"{update_render_result.placeholder_subject_ids}"
                )
        if progress_result.failures:
            exit_code = 1
        if progress_result.notification_status in ("disabled", "failed"):
            exit_code = 1
        if state_counts is not None:
            print(
                f"状态文件：已导出 {state_counts[0]} 部作品、{state_counts[1]} 个章节 → "
                f"{config.state.progress_state_path}"
            )
    if args.publish_images and monthly_push_status != "skipped":
        print(f"月卡推送：{monthly_push_status} — {monthly_push_detail}")

    if notifier is not None:
        notifier.close()
    return exit_code
