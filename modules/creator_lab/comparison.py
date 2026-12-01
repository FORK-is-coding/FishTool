"""多视频横向对比：基于 09 视频拆解结果做指标矩阵（本地计算）+ LLM 结论。

- 输入 2–6 个已完成的拆解任务；指标全部来自拆解时保存的 ``metadata_json``，不重新请求 B站。
- 缺失值为 ``None``，不参与排名，也不按 0 计算。
- LLM 不可用（未配置 / 当日额度用完）时只返回矩阵，``generated_by="matrix_only"``。
"""
from __future__ import annotations

import json
import statistics
import uuid
from typing import Any, Callable, Dict, List, Optional

from core.database import CreatorComparison, VideoAnalysisTask, get_session
from core.exceptions import BiliOpsException, LLMError, LLMNotConfiguredError, TokenLimitExceededError
from core.logger import get_logger

from .common import INJECTION_GUARD, clip_list, clip_text, extract_json_object, usage_tokens

logger = get_logger(__name__)

MIN_VIDEOS = 2
MAX_VIDEOS = 6
#: 读过画面的数据充分度：只有这些任务的分镜段数 / 开场钩子可以横向比较。
VISION_ADEQUACY = ("full_vision_and_transcript", "vision_only")

#: (字段, 中文名, 是否越大越好)
METRICS = (
    ("view", "播放", True),
    ("like_rate_pct", "点赞率%", True),
    ("coin_rate_pct", "投币率%", True),
    ("favorite_rate_pct", "收藏率%", True),
    ("share_rate_pct", "分享率%", True),
    ("danmaku_per_min", "弹幕/分钟", True),
    ("duration", "时长(秒)", None),
    ("segment_count", "分镜段数", None),
)


def _num(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _video_row(task: Dict[str, Any]) -> Dict[str, Any]:
    meta = task.get("metadata") or {}
    timeline = task.get("timeline") or []
    # 未读画面的任务分镜是字幕分段 / 抽帧占位：段数与开场钩子都不可比，记为缺失。
    has_vision = task.get("data_adequacy") in VISION_ADEQUACY
    first_hook = (next((seg for seg in timeline if float(seg.get("start_s") or 0) < 15), None)
                  if has_vision else None)
    values = {key: _num(meta.get(key)) for key, _, _ in METRICS if key not in ("duration", "segment_count")}
    values["duration"] = _num(task.get("duration"))
    values["segment_count"] = float(len(timeline)) if (timeline and has_vision) else None
    return {
        "task_key": task["task_key"],
        "bvid": task["bvid"],
        "title": task.get("title") or task["bvid"],
        "author": task.get("author") or "",
        "data_adequacy": task.get("data_adequacy") or "",
        "values": values,
        "opening_hook": {
            "hook_role": clip_text((first_hook or {}).get("hook_role"), 40),
            "visual_summary": clip_text((first_hook or {}).get("visual_summary"), 120),
        } if first_hook else None,
        "archetypes": list(meta.get("viral_archetypes") or [])[:4],
    }


def build_matrix(tasks: List[Dict[str, Any]]) -> Dict[str, Any]:
    """计算每项指标的组内名次与相对中位数倍数（纯函数，便于测试）。"""
    rows = [_video_row(t) for t in tasks]
    metrics_out = []
    for key, label, higher_better in METRICS:
        present = [(r["task_key"], r["values"][key]) for r in rows if r["values"][key] is not None]
        median = statistics.median([v for _, v in present]) if present else None
        ranks: Dict[str, int] = {}
        if higher_better is not None and present:
            ordered = sorted(present, key=lambda kv: kv[1], reverse=higher_better)
            for idx, (task_key, _) in enumerate(ordered):
                ranks[task_key] = idx + 1
        cells = {}
        for r in rows:
            value = r["values"][key]
            ratio = round(value / median, 2) if (value is not None and median) else None
            cells[r["task_key"]] = {"value": value, "rank": ranks.get(r["task_key"]), "vs_median": ratio}
        metrics_out.append({"key": key, "label": label, "rankable": higher_better is not None,
                            "median": median, "cells": cells})
    return {"videos": rows, "metrics": metrics_out}


def _load_tasks(session_factory: Callable[[], Any], task_keys: List[str]) -> List[Dict[str, Any]]:
    db = session_factory()
    try:
        rows = db.query(VideoAnalysisTask).filter(VideoAnalysisTask.task_key.in_(task_keys)).all()
        by_key = {r.task_key: r for r in rows}
        out = []
        for key in task_keys:
            row = by_key.get(key)
            if row is None:
                raise BiliOpsException(f"拆解任务不存在: {key}", "TASK_NOT_FOUND")
            if row.status != "completed":
                raise BiliOpsException(f"拆解任务尚未完成: {row.bvid}", "TASK_NOT_COMPLETED")
            out.append({
                "task_key": row.task_key, "bvid": row.bvid, "title": row.title, "author": row.author,
                "duration": row.duration, "data_adequacy": row.data_adequacy,
                "metadata": row.metadata_json or {}, "timeline": row.timeline_json or [],
                "replication": row.replication_json or {},
            })
        return out
    finally:
        db.close()


def _render_markdown(title: str, matrix: Dict[str, Any], insights: Dict[str, Any]) -> str:
    videos = matrix["videos"]
    lines = [f"# {title}", "", "| 指标 | " + " | ".join(v["bvid"] for v in videos) + " |",
             "| --- | " + " | ".join("---" for _ in videos) + " |"]
    for metric in matrix["metrics"]:
        cells = []
        for v in videos:
            cell = metric["cells"][v["task_key"]]
            text = "—" if cell["value"] is None else (f"{cell['value']:g}")
            if cell["rank"] == 1:
                text += " ⭐"
            cells.append(text)
        lines.append(f"| {metric['label']} | " + " | ".join(cells) + " |")
    lines.append("")
    for heading, key in (("共性规律", "common_patterns"), ("建议", "recommendations")):
        items = insights.get(key) or []
        if items:
            lines.append(f"## {heading}")
            lines.extend(f"- {item}" for item in items)
            lines.append("")
    diffs = insights.get("differentiators") or []
    if diffs:
        lines.append("## 各自的差异点")
        lines.extend(f"- [{d['bvid']}] {d['point']}" for d in diffs)
        lines.append("")
    if insights.get("summary_markdown"):
        lines.extend(["## 综合分析", insights["summary_markdown"], ""])
    return "\n".join(lines)


class ComparisonService:
    def __init__(self, *, session_factory: Callable[[], Any] = get_session,
                 llm_factory: Optional[Callable[[], Any]] = None) -> None:
        self._session_factory = session_factory
        self._llm_factory = llm_factory

    async def create(self, task_keys: List[str], *, title: str = "") -> Dict[str, Any]:
        keys = list(dict.fromkeys(k for k in task_keys if k))
        if not (MIN_VIDEOS <= len(keys) <= MAX_VIDEOS):
            raise BiliOpsException(f"请选择 {MIN_VIDEOS}–{MAX_VIDEOS} 条不同的视频", "COMPARE_COUNT")
        tasks = _load_tasks(self._session_factory, keys)
        matrix = build_matrix(tasks)
        report_title = clip_text(title, 120) or "多视频横向对比：" + " / ".join(t["bvid"] for t in tasks)
        insights: Dict[str, Any] = {}
        generated_by = "matrix_only"
        token_used = 0
        notice = ""
        if self._llm_factory is not None:
            try:
                insights, token_used = await self._run_llm(tasks, matrix)
                generated_by = "llm"
            except LLMNotConfiguredError:
                notice = "未配置大模型，只生成了指标矩阵"
            except TokenLimitExceededError as exc:
                notice = getattr(exc, "user_message", "") or "今日大模型额度已用完，只生成了指标矩阵"
            except LLMError as exc:
                logger.warning("横向对比 LLM 调用失败: %s", exc)
                notice = "大模型调用失败，只生成了指标矩阵"
        else:
            notice = "未配置大模型，只生成了指标矩阵"
        report = _render_markdown(report_title, matrix, insights)
        key = uuid.uuid4().hex
        db = self._session_factory()
        try:
            db.add(CreatorComparison(
                comparison_key=key, title=report_title, task_keys_json=keys, matrix_json=matrix,
                insights_json=dict(insights, notice=notice), report_markdown=report,
                generated_by=generated_by, status="completed", token_used=token_used,
            ))
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
        return self.get(key)

    async def _run_llm(self, tasks: List[Dict[str, Any]], matrix: Dict[str, Any]):
        from llm.client import extract_reply

        bvids = {t["bvid"] for t in tasks}
        data = {
            "matrix": [
                {"metric": m["label"],
                 "values": {next(v["bvid"] for v in matrix["videos"] if v["task_key"] == k): c["value"]
                            for k, c in m["cells"].items()}}
                for m in matrix["metrics"]
            ],
            "videos": [
                {"bvid": t["bvid"], "title": clip_text(t["title"], 120), "data_adequacy": t["data_adequacy"],
                 "timeline": [
                     {k: seg.get(k) for k in ("time_label", "shot_type", "hook_role", "visual_summary", "on_screen_text")}
                     for seg in (t["timeline"] or [])[:20]
                 ],
                 "replication": {k: t["replication"].get(k) for k in ("core_formula", "hook_template", "editing_playbook")
                                 if t["replication"].get(k)}}
                for t in tasks
            ],
        }
        prompt = (
            "对比 DATA_JSON 中同题材的几条 B站视频，从数据表现与内容结构两方面找出规律。"
            "每条结论都要引用 [BV号] 或具体指标；data_adequacy 不是 full_vision_and_transcript 的视频，不要臆测其画面细节。"
            "严格输出 JSON 对象：{\"common_patterns\":[\"...\"],\"differentiators\":[{\"bvid\":\"BV...\",\"point\":\"...\"}],"
            "\"recommendations\":[\"可执行的建议\"],\"summary_markdown\":\"300字内综合分析\"}\n"
            f"DATA_JSON: {json.dumps(data, ensure_ascii=False)}"
        )
        client = self._llm_factory()
        result = await client.chat_completion(
            [{"role": "system", "content": INJECTION_GUARD}, {"role": "user", "content": prompt}],
            temperature=0.4, module="creator_compare",
        )
        reply = extract_reply(result)
        try:
            parsed = extract_json_object(reply)
        except (ValueError, TypeError):
            return {"summary_markdown": clip_text(reply, 4000)}, usage_tokens(result)
        diffs = []
        for row in parsed.get("differentiators") or []:
            if isinstance(row, dict) and row.get("bvid") in bvids and str(row.get("point") or "").strip():
                diffs.append({"bvid": row["bvid"], "point": clip_text(row["point"], 200)})
        insights = {
            "common_patterns": clip_list(parsed.get("common_patterns"), item_limit=200, max_items=8),
            "differentiators": diffs[:12],
            "recommendations": clip_list(parsed.get("recommendations"), item_limit=200, max_items=8),
            "summary_markdown": clip_text(parsed.get("summary_markdown"), 4000),
        }
        return insights, usage_tokens(result)

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        db = self._session_factory()
        try:
            row = db.query(CreatorComparison).filter(CreatorComparison.comparison_key == key).first()
            return self._serialize(row, detail=True) if row else None
        finally:
            db.close()

    def list(self, *, limit: int = 30) -> List[Dict[str, Any]]:
        db = self._session_factory()
        try:
            rows = (db.query(CreatorComparison).order_by(CreatorComparison.created_at.desc(), CreatorComparison.id.desc())
                    .limit(max(1, min(100, limit))).all())
            return [self._serialize(r, detail=False) for r in rows]
        finally:
            db.close()

    def delete(self, key: str) -> bool:
        db = self._session_factory()
        try:
            row = db.query(CreatorComparison).filter(CreatorComparison.comparison_key == key).first()
            if row is None:
                return False
            db.delete(row)
            db.commit()
            return True
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _serialize(row: CreatorComparison, *, detail: bool) -> Dict[str, Any]:
        out = {
            "comparison_key": row.comparison_key, "title": row.title, "task_keys": row.task_keys_json or [],
            "generated_by": row.generated_by, "status": row.status, "token_used": row.token_used or 0,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        if detail:
            out.update(matrix=row.matrix_json or {}, insights=row.insights_json or {},
                       report_markdown=row.report_markdown or "")
        return out
