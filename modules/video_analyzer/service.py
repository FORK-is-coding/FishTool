"""
视频拆解后台任务编排服务（生命周期、持久化、取消与启动恢复）。
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from bilibili.api import BilibiliAPI
from bilibili.cookie_pool import get_cookie_pool
from bilibili.link import require_bvid
from bilibili.rate_limiter import get_rate_limiter
from core.database import VideoAnalysisRule, VideoAnalysisTask, get_session
from core.error_policy import ErrorPriority, log_low_priority, report_exception
from core.exceptions import BiliOpsException
from core.logger import get_logger

from .analyzer import VideoContentAnalyzer, compute_video_metrics
from .extractor import (
    ExtractedFrames,
    build_storyboards,
    cleanup_expired_video_caches,
    delete_task_cache_dir,
    extract_frames_ffmpeg,
    find_ffmpeg_executable,
    is_pillow_available,
    resolve_task_cache_dir,
)
from .rules import get_default_rules

logger = get_logger(__name__)

_ACTIVE_STATUSES = frozenset({
    "queued",
    "downloading",
    "extracting",
    "analyzing_segments",
    "analyzing_summary",
})


class VideoAnalysisService:
    """视频拆解工作台核心服务。"""

    def __init__(
        self,
        *,
        session_factory: Callable[[], Any] = get_session,
        api_factory: Optional[Callable[[], BilibiliAPI]] = None,
    ) -> None:
        self._session_factory = session_factory
        self._api_factory = api_factory
        self._tasks: Dict[str, asyncio.Task[None]] = {}
        self._cancel_events: Dict[str, asyncio.Event] = {}
        self._semaphore = asyncio.Semaphore(1)

    def ensure_default_rules(self) -> None:
        """幂等初始化系统预设拆解规则。"""
        db = self._session_factory()
        try:
            for item in get_default_rules():
                exists = db.query(VideoAnalysisRule).filter(
                    VideoAnalysisRule.rule_key == item["rule_key"]
                ).first()
                if exists is None:
                    db.add(VideoAnalysisRule(
                        rule_key=item["rule_key"],
                        name=item["name"],
                        description=item["description"],
                        prompt_template=item["prompt_template"],
                        is_system=True,
                    ))
            db.commit()
        except Exception as exc:
            db.rollback()
            log_low_priority(exc, logger=logger, action="初始化视频拆解系统规则")
        finally:
            db.close()

    def recover_on_startup(self) -> int:
        """启动时恢复遗留运行中任务为 interrupted，并清理过期缓存。"""
        self.ensure_default_rules()
        try:
            cleanup_expired_video_caches()
        except Exception as exc:
            log_low_priority(exc, logger=logger, action="清理过期视频拆解缓存")

        db = self._session_factory()
        updated = 0
        try:
            rows = db.query(VideoAnalysisTask).filter(
                VideoAnalysisTask.status.in_(list(_ACTIVE_STATUSES))
            ).all()
            for row in rows:
                row.status = "interrupted"
                row.stage_message = "服务重启导致任务中断，请重新发起"
                updated += 1
            if updated:
                db.commit()
            return updated
        except Exception as exc:
            db.rollback()
            log_low_priority(exc, logger=logger, action="恢复中断的视频拆解任务")
            return 0
        finally:
            db.close()

    async def shutdown(self) -> None:
        """关闭服务：取消所有进行中的后台拆解任务并等待回收。"""
        for ev in self._cancel_events.values():
            ev.set()
        tasks = [t for t in self._tasks.values() if not t.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._cancel_events.clear()

    def list_rules(self) -> List[Dict[str, Any]]:
        self.ensure_default_rules()
        db = self._session_factory()
        try:
            rows = db.query(VideoAnalysisRule).order_by(
                VideoAnalysisRule.is_system.desc(),
                VideoAnalysisRule.id.asc(),
            ).all()
            return [
                {
                    "rule_key": r.rule_key,
                    "name": r.name,
                    "description": r.description,
                    "prompt_template": r.prompt_template,
                    "is_system": bool(r.is_system),
                }
                for r in rows
            ]
        finally:
            db.close()

    def create_rule(self, *, name: str, description: str, prompt_template: str) -> Dict[str, Any]:
        rule_key = f"custom_{uuid.uuid4().hex[:12]}"
        db = self._session_factory()
        try:
            row = VideoAnalysisRule(
                rule_key=rule_key,
                name=name.strip(),
                description=description.strip(),
                prompt_template=prompt_template.strip(),
                is_system=False,
            )
            db.add(row)
            db.commit()
            return {
                "rule_key": row.rule_key,
                "name": row.name,
                "description": row.description,
                "prompt_template": row.prompt_template,
                "is_system": False,
            }
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def delete_rule(self, rule_key: str) -> bool:
        db = self._session_factory()
        try:
            row = db.query(VideoAnalysisRule).filter(VideoAnalysisRule.rule_key == rule_key).first()
            if row is None:
                return False
            if row.is_system:
                raise BiliOpsException("系统预设规则不可删除")
            db.delete(row)
            db.commit()
            return True
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def create_task(
        self,
        *,
        url_or_bvid: str,
        page_num: int = 1,
        rule_key: str = "bili_viral_replication",
        fps: float = 2.0,
        max_duration_s: int = 600,
        allow_text_fallback: bool = True,
    ) -> Dict[str, Any]:
        bvid = require_bvid(url_or_bvid)
        safe_fps = max(0.5, min(2.0, float(fps)))
        safe_duration = max(30, min(900, int(max_duration_s)))
        safe_page = max(1, int(page_num))

        self.ensure_default_rules()
        db = self._session_factory()
        try:
            rule = db.query(VideoAnalysisRule).filter(VideoAnalysisRule.rule_key == rule_key).first()
            if rule is None:
                raise BiliOpsException(f"分析规则不存在: {rule_key}")
            rule_dict = {
                "rule_key": rule.rule_key,
                "name": rule.name,
                "prompt_template": rule.prompt_template,
            }

            task_key = uuid.uuid4().hex
            row = VideoAnalysisTask(
                task_key=task_key,
                bvid=bvid,
                page_num=safe_page,
                source_url=url_or_bvid.strip()[:500],
                rule_key=rule.rule_key,
                fps=safe_fps,
                max_duration_s=safe_duration,
                status="queued",
                progress=2,
                stage_message="拆解任务已创建，排队等待执行",
            )
            db.add(row)
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

        cancel_event = asyncio.Event()
        self._cancel_events[task_key] = cancel_event
        bg = asyncio.create_task(
            self._run_task(
                task_key=task_key,
                bvid=bvid,
                page_num=safe_page,
                rule=rule_dict,
                fps=safe_fps,
                max_duration_s=safe_duration,
                allow_text_fallback=allow_text_fallback,
                cancel_event=cancel_event,
            )
        )
        self._tasks[task_key] = bg
        bg.add_done_callback(lambda _t, k=task_key: self._cleanup_task_handle(k))
        return self.get_task(task_key) or {"task_key": task_key, "status": "queued"}

    def _cleanup_task_handle(self, task_key: str) -> None:
        self._tasks.pop(task_key, None)
        self._cancel_events.pop(task_key, None)

    def cancel_task(self, task_key: str) -> bool:
        ev = self._cancel_events.get(task_key)
        if ev is not None:
            ev.set()
        task = self._tasks.get(task_key)
        if task is not None and not task.done():
            task.cancel()

        db = self._session_factory()
        try:
            row = db.query(VideoAnalysisTask).filter(VideoAnalysisTask.task_key == task_key).first()
            if row is None:
                return False
            if row.status in _ACTIVE_STATUSES:
                row.status = "cancelled"
                row.stage_message = "已取消"
                db.commit()
            return True
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def get_task(self, task_key: str) -> Optional[Dict[str, Any]]:
        db = self._session_factory()
        try:
            row = db.query(VideoAnalysisTask).filter(VideoAnalysisTask.task_key == task_key).first()
            if row is None:
                return None
            return self._serialize_task(row, include_detail=True)
        finally:
            db.close()

    def list_history(self, *, keyword: str = "", limit: int = 30, offset: int = 0) -> Dict[str, Any]:
        db = self._session_factory()
        try:
            query = db.query(VideoAnalysisTask)
            kw = (keyword or "").strip()
            if kw:
                like_kw = f"%{kw}%"
                query = query.filter(
                    VideoAnalysisTask.bvid.ilike(like_kw)
                    | VideoAnalysisTask.title.ilike(like_kw)
                    | VideoAnalysisTask.author.ilike(like_kw)
                )
            total = query.count()
            rows = (
                query.order_by(VideoAnalysisTask.created_at.desc(), VideoAnalysisTask.id.desc())
                .offset(max(0, offset))
                .limit(max(1, min(100, limit)))
                .all()
            )
            return {
                "total": total,
                "items": [self._serialize_task(r, include_detail=False) for r in rows],
            }
        finally:
            db.close()

    def delete_task(self, task_key: str) -> bool:
        if task_key in self._tasks and not self._tasks[task_key].done():
            self.cancel_task(task_key)
        db = self._session_factory()
        try:
            row = db.query(VideoAnalysisTask).filter(VideoAnalysisTask.task_key == task_key).first()
            if row is None:
                return False
            db.delete(row)
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

        delete_task_cache_dir(task_key)
        return True

    def _serialize_task(self, row: VideoAnalysisTask, *, include_detail: bool) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "task_key": row.task_key,
            "bvid": row.bvid,
            "page_num": row.page_num,
            "source_url": row.source_url,
            "title": row.title or "",
            "author": row.author or "",
            "mid": row.mid,
            "duration": row.duration or 0,
            "cover": row.cover or "",
            "rule_key": row.rule_key,
            "fps": row.fps,
            "max_duration_s": row.max_duration_s,
            "status": row.status,
            "progress": row.progress,
            "stage_message": row.stage_message or "",
            "data_adequacy": row.data_adequacy or "",
            "frame_count": row.frame_count or 0,
            "storyboard_count": row.storyboard_count or 0,
            "token_used": row.token_used or 0,
            "error": row.error or "",
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "completed_at": row.completed_at.isoformat() if row.completed_at else None,
        }
        if include_detail:
            payload["metadata"] = row.metadata_json or {}
            payload["timeline"] = row.timeline_json or []
            payload["report_markdown"] = row.report_markdown or ""
            payload["replication"] = row.replication_json or {}
            payload["frames"] = self._list_frame_urls(row.task_key)
        return payload

    def _list_frame_urls(self, task_key: str) -> List[str]:
        try:
            task_dir = resolve_task_cache_dir(task_key)
            if not task_dir.exists():
                return []
            return [p.name for p in sorted(task_dir.glob("frame_*.jpg"))]
        except Exception as exc:
            log_low_priority(exc, logger=logger, action="枚举视频关键帧目录")
            return []

    def _update_db(self, task_key: str, **fields: Any) -> None:
        db = self._session_factory()
        try:
            row = db.query(VideoAnalysisTask).filter(VideoAnalysisTask.task_key == task_key).first()
            if row is None:
                return
            for k, v in fields.items():
                setattr(row, k, v)
            db.commit()
        except Exception as exc:
            db.rollback()
            log_low_priority(exc, logger=logger, action="更新视频拆解任务进度")
        finally:
            db.close()

    def _build_api_client(self) -> BilibiliAPI:
        if self._api_factory is not None:
            return self._api_factory()
        return BilibiliAPI(
            rate_limiter=get_rate_limiter(),
            cookie_pool=get_cookie_pool(),
            quota_category="flex",
        )

    async def _run_task(
        self,
        *,
        task_key: str,
        bvid: str,
        page_num: int,
        rule: Dict[str, str],
        fps: float,
        max_duration_s: int,
        allow_text_fallback: bool,
        cancel_event: asyncio.Event,
    ) -> None:
        temp_video: Optional[Any] = None
        async with self._semaphore:
            if cancel_event.is_set():
                self._update_db(task_key, status="cancelled", stage_message="任务已取消")
                return

            api = self._build_api_client()
            try:
                async with api:
                    self._update_db(task_key, status="downloading", progress=6, stage_message="正在获取视频元数据与分P信息…")
                    view_data = await api.get_video_view(bvid)
                    pages = view_data.get("pages") if isinstance(view_data.get("pages"), list) else []
                    cid = int(view_data.get("cid") or 0)
                    duration_s = int(view_data.get("duration") or 0)
                    if pages:
                        if page_num > len(pages):
                            raise BiliOpsException(f"分P P{page_num} 超出视频总分P数 ({len(pages)})")
                        page_obj = pages[page_num - 1]
                        cid = int(page_obj.get("cid") or cid)
                        duration_s = int(page_obj.get("duration") or duration_s)

                    owner = view_data.get("owner") if isinstance(view_data.get("owner"), dict) else {}
                    self._update_db(
                        task_key,
                        title=str(view_data.get("title") or "")[:500],
                        author=str(owner.get("name") or "")[:100],
                        mid=owner.get("mid"),
                        duration=duration_s,
                        cover=str(view_data.get("pic") or "")[:500],
                        progress=12,
                        stage_message="正在拉取 CC 字幕与弹幕数据…",
                    )

                    subtitles: List[Dict[str, Any]] = []
                    try:
                        sub_list = await api.get_video_subtitle_list(int(view_data.get("aid") or 0), cid)
                        if sub_list:
                            first_sub = next((s for s in sub_list if s.get("subtitle_url")), None)
                            if first_sub:
                                subtitles = await api.fetch_subtitle_json(str(first_sub["subtitle_url"]))
                    except Exception as exc:
                        log_low_priority(exc, logger=logger, action="获取视频CC字幕")

                    danmaku: List[Dict[str, Any]] = []
                    try:
                        danmaku = await api.get_video_danmaku(cid)
                    except Exception as exc:
                        log_low_priority(exc, logger=logger, action="获取视频弹幕")

                    metrics = compute_video_metrics(view_data, duration_s, danmaku)
                    self._update_db(task_key, metadata_json=metrics, progress=18)

                    extracted: Optional[ExtractedFrames] = None
                    ffmpeg_bin = find_ffmpeg_executable()
                    if ffmpeg_bin:
                        task_dir = resolve_task_cache_dir(task_key)
                        temp_video = task_dir / "source_video.mp4"
                        try:
                            self._update_db(task_key, status="downloading", progress=22, stage_message="正在解析合规视频流并下载…")
                            stream_info = await api.get_video_playurl(bvid, cid, qn=64)
                            await api.download_stream_to_file(
                                stream_info["url"],
                                temp_video,
                                cancel_event=cancel_event,
                            )

                            self._update_db(
                                task_key,
                                status="extracting",
                                progress=32,
                                stage_message=f"正在使用 ffmpeg 按 {fps} fps 抽帧并合成故事板…",
                            )
                            frame_paths = await extract_frames_ffmpeg(
                                temp_video,
                                task_dir,
                                fps=fps,
                                max_duration_s=max_duration_s,
                                cancel_event=cancel_event,
                            )
                            extracted = build_storyboards(frame_paths, task_dir, fps=fps)
                            self._update_db(
                                task_key,
                                frames_dir=task_key,
                                frame_count=len(extracted.frame_paths),
                                storyboard_count=len(extracted.storyboard_paths),
                                progress=38,
                            )
                        except Exception as exc:
                            if not allow_text_fallback:
                                raise
                            log_low_priority(exc, logger=logger, action="下载或抽帧失败，回退纯文本拆解")
                        finally:
                            # 抽帧完成或失败均立即清理原视频大文件
                            if temp_video is not None and temp_video.exists():
                                try:
                                    temp_video.unlink()
                                except OSError as exc:
                                    log_low_priority(exc, logger=logger, action="删除临时视频文件")
                    elif not allow_text_fallback:
                        raise BiliOpsException("未检测到 ffmpeg，无法执行 2fps 抽帧；可勾选纯文本降级拆解")

                if cancel_event.is_set():
                    self._update_db(task_key, status="cancelled", stage_message="任务已取消")
                    return

                self._update_db(task_key, status="analyzing_segments", progress=40, stage_message="正在调用大模型拆解视频内容…")

                async def _on_progress(pct: int, msg: str) -> None:
                    if cancel_event.is_set():
                        raise asyncio.CancelledError("任务已取消")
                    self._update_db(task_key, progress=pct, stage_message=msg)

                analyzer = VideoContentAnalyzer()
                analysis = await analyzer.analyze(
                    bvid=bvid,
                    view_data=view_data,
                    metrics=metrics,
                    subtitles=subtitles,
                    danmaku=danmaku,
                    rule=rule,
                    extracted=extracted,
                    allow_text_fallback=allow_text_fallback,
                    on_progress=_on_progress,
                )

                self._update_db(
                    task_key,
                    status="completed",
                    progress=100,
                    stage_message="视频拆解与复刻方案生成完成",
                    data_adequacy=analysis["data_adequacy"],
                    timeline_json=analysis["timeline"],
                    report_markdown=analysis["report_markdown"],
                    replication_json=analysis["replication"],
                    token_used=analysis.get("token_used", 0),
                    completed_at=datetime.now(),
                )
            except asyncio.CancelledError:
                self._update_db(task_key, status="cancelled", stage_message="任务已取消")
            except Exception as exc:
                report_exception(
                    exc,
                    logger=logger,
                    action="执行视频拆解任务",
                    priority=ErrorPriority.HIGH,
                    context={"task_key": task_key, "bvid": bvid},
                    source="video_analyzer",
                )
                self._update_db(
                    task_key,
                    status="failed",
                    stage_message="拆解失败",
                    error=str(exc)[:1000],
                )
