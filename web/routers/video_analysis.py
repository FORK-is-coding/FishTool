"""09 视频拆解 Web 路由（prefix=/video-analysis，挂在 /api 下）。

    GET    /api/video-analysis/capabilities                  # ffmpeg / Pillow / 视觉模型配置状态
    GET    /api/video-analysis/rules                         # 系统预设 + 自定义规则
    POST   /api/video-analysis/rules                         # 新建自定义规则
    DELETE /api/video-analysis/rules/{rule_key}              # 删除自定义规则（系统规则 409）
    POST   /api/video-analysis/tasks                         # 发起拆解任务
    GET    /api/video-analysis/tasks/{task_key}              # 任务状态 + 结果
    POST   /api/video-analysis/tasks/{task_key}/cancel       # 取消任务
    GET    /api/video-analysis/history?keyword=&limit=&offset=
    DELETE /api/video-analysis/history/{task_key}            # 删除记录与帧缓存
    GET    /api/video-analysis/history/{task_key}/export     # 导出 Markdown
    GET    /api/video-analysis/frames/{task_key}/{frame_name}  # 证据帧 / 故事板图片

约束：
- 写接口挂 ``require_local_write``（Host 回环 + 同源 + X-Local-Token），读接口挂 ``require_local_read``；
  token 复用 ``/api/comment/semantic/local-token``。
- ``video_analysis.enabled=false`` 时全部返回 404。
- 路由只做参数校验、调用 service 与错误码翻译；service 由 ``web/main.py`` lifespan 注入，未注入时 503。
- 外部输入只接受 ``bilibili/link.py`` 能认出的 BV 号，不接受任意 URL。
"""
from __future__ import annotations

import re
from typing import Any, Dict, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from bilibili.link import VideoInputError, require_bvid
from core.config import config as runtime_config
from core.exceptions import BiliOpsException
from core.logger import get_logger
from modules.video_analyzer.extractor import (
    find_ffmpeg_executable,
    is_pillow_available,
    resolve_frame_file,
)
from web.local_guard import require_local_read, require_local_write

logger = get_logger(__name__)

#: task_key 为 uuid4().hex（32 位小写 hex）；路由层先挡一道，service 层再校验。
_TASK_KEY_RE = re.compile(r"^[0-9a-f]{32}$")
#: 规则键：系统预设为小写下划线，自定义为 custom_<12 hex>。
_RULE_KEY_RE = re.compile(r"^[a-z0-9_]{3,64}$")
#: Windows 文件名非法字符。
_FILENAME_BAD_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]+')

_service: Optional[Any] = None


def set_video_analysis_service(service: Any) -> None:
    """注入 VideoAnalysisService（lifespan 装配后调用；None 表示未启用）。"""
    global _service
    _service = service


def get_video_analysis_service() -> Any:
    """返回已注入的服务；未装配时 503。"""
    if _service is None:
        raise HTTPException(
            status_code=503,
            detail={"error_code": "video_analysis_unavailable", "message": "视频拆解服务未启用"},
        )
    return _service


def is_video_analysis_enabled() -> bool:
    """读取总开关 ``video_analysis.enabled``（缺省开启）。"""
    raw = runtime_config.get("video_analysis.enabled", True)
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


async def require_video_analysis_enabled() -> None:
    """总开关关闭时所有端点 404，与 lottery_patrol 的口径一致。"""
    if not is_video_analysis_enabled():
        raise HTTPException(status_code=404, detail="not_found")


router = APIRouter(
    prefix="/video-analysis",
    tags=["video-analysis"],
    dependencies=[Depends(require_video_analysis_enabled)],
)
_READ = [Depends(require_local_read)]
_WRITE = [Depends(require_local_write)]


# ---------------------------------------------------------------------------
# 请求体
# ---------------------------------------------------------------------------
class CreateTaskRequest(BaseModel):
    """发起拆解任务。"""

    model_config = ConfigDict(extra="forbid")

    url_or_bvid: str = Field(..., min_length=1, max_length=500)
    page_num: StrictInt = Field(default=1, ge=1, le=1000)
    rule_key: str = Field(default="bili_viral_replication", min_length=3, max_length=64)
    fps: float = Field(default=2.0, ge=0.5, le=2.0)
    max_duration_s: StrictInt = Field(default=300, ge=30, le=900)
    allow_text_fallback: StrictBool = True


class CreateRuleRequest(BaseModel):
    """新建自定义拆解规则。"""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    prompt_template: str = Field(..., min_length=10, max_length=4000)


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def _check_task_key(task_key: str) -> str:
    if not _TASK_KEY_RE.fullmatch(task_key or ""):
        raise HTTPException(status_code=404, detail={"error_code": "not_found", "message": "任务不存在"})
    return task_key


def _bad_request(message: str, code: str = "validation_error") -> HTTPException:
    return HTTPException(status_code=400, detail={"error_code": code, "message": message})


def _safe_export_name(title: str, bvid: str) -> str:
    base = _FILENAME_BAD_CHARS.sub("_", (title or "").strip())[:60].strip(" ._") or "video"
    return f"{bvid}_{base}_拆解.md"


def _build_export_markdown(task: Dict[str, Any]) -> str:
    """把任务结果拼成可导出的 Markdown（标题 / 指标 / 报告 / 复刻要点 / 分镜）。"""
    meta = task.get("metadata") or {}
    lines = [
        f"# 视频拆解：{task.get('title') or task.get('bvid')}",
        "",
        f"- BV号：{task.get('bvid')}（P{task.get('page_num') or 1}）",
        f"- UP主：{task.get('author') or '未知'}",
        f"- 数据充分度：{task.get('data_adequacy') or '未知'}",
        f"- 播放 {meta.get('view', 0)} · 点赞率 {meta.get('like_rate_pct')}% · 投币率 {meta.get('coin_rate_pct')}%"
        f" · 收藏率 {meta.get('favorite_rate_pct')}% · 弹幕/分钟 {meta.get('danmaku_per_min')}",
        "",
        task.get("report_markdown") or "（无报告正文）",
        "",
    ]
    replication = task.get("replication") or {}
    if replication:
        lines.append("## 复刻要点")
        for label, key in (("母题公式", "core_formula"), ("钩子模板", "hook_template"),
                           ("标题封面协同", "title_cover_synergy")):
            if replication.get(key):
                lines.append(f"- **{label}**：{replication[key]}")
        for label, key in (("脚本骨架", "script_skeleton"), ("剪辑打法", "editing_playbook")):
            items = replication.get(key)
            if isinstance(items, list) and items:
                lines.append(f"- **{label}**：")
                lines.extend(f"  - {item}" for item in items)
        lines.append("")
    timeline = task.get("timeline") or []
    if timeline:
        lines.append("## 分镜时间轴")
        lines.append("| 时间 | 类型 | 画面 | 花字 | 节奏 | 作用 |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for seg in timeline:
            cells = [
                str(seg.get(k) or "").replace("|", "/").replace("\n", " ")
                for k in ("time_label", "shot_type", "visual_summary", "on_screen_text", "pacing_note", "hook_role")
            ]
            lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 端点
# ---------------------------------------------------------------------------
@router.get("/capabilities", dependencies=_READ)
async def get_capabilities() -> Dict[str, Any]:
    """返回本机能力：ffmpeg 是否可用、Pillow 是否可用、视觉模型配置情况（不返回任何密钥）。"""
    vision_base = (runtime_config.get("llm.vision_api_base", "") or "").strip()
    vision_model = (runtime_config.get("llm.vision_model", "") or "").strip()
    main_model = (runtime_config.get("llm.model", "") or "").strip()
    has_main_key = bool((runtime_config.get_secret("llm_api_key") or "").strip())
    has_vision_key = bool((runtime_config.get_secret("llm_vision_api_key") or "").strip())
    llm_ready = has_vision_key if vision_base else (has_main_key or has_vision_key)
    return {
        "success": True,
        "data": {
            "ffmpeg_available": find_ffmpeg_executable() is not None,
            "pillow_available": is_pillow_available(),
            "llm_configured": llm_ready,
            "vision_model": vision_model or main_model,
            "vision_model_explicit": bool(vision_model),
            "vision_endpoint_separate": bool(vision_base),
            "limits": {"fps_max": 2.0, "max_duration_s": 900, "max_vlm_calls": 25},
        },
    }


@router.get("/rules", dependencies=_READ)
async def list_rules() -> Dict[str, Any]:
    """列出系统预设与自定义拆解规则。"""
    service = get_video_analysis_service()
    return {"success": True, "data": service.list_rules()}


@router.post("/rules", dependencies=_WRITE)
async def create_rule(req: CreateRuleRequest) -> Dict[str, Any]:
    """新建自定义拆解规则（只描述分析维度，系统级防注入约束由服务端固定追加）。"""
    service = get_video_analysis_service()
    name = req.name.strip()
    template = req.prompt_template.strip()
    if not name or len(template) < 10:
        raise _bad_request("规则名称与分析要求不能为空")
    rule = service.create_rule(name=name, description=req.description, prompt_template=template)
    return {"success": True, "data": rule}


@router.delete("/rules/{rule_key}", dependencies=_WRITE)
async def delete_rule(rule_key: str) -> Dict[str, Any]:
    """删除自定义规则；系统预设规则返回 409。"""
    if not _RULE_KEY_RE.fullmatch(rule_key or ""):
        raise HTTPException(status_code=404, detail={"error_code": "not_found", "message": "规则不存在"})
    service = get_video_analysis_service()
    try:
        deleted = service.delete_rule(rule_key)
    except BiliOpsException as exc:
        raise HTTPException(status_code=409, detail={"error_code": "system_rule", "message": exc.message}) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail={"error_code": "not_found", "message": "规则不存在"})
    return {"success": True}


@router.post("/tasks", dependencies=_WRITE)
async def create_task(req: CreateTaskRequest) -> Dict[str, Any]:
    """发起拆解任务：只接受能识别出 BV 号的输入。"""
    service = get_video_analysis_service()
    try:
        bvid = require_bvid(req.url_or_bvid)
    except VideoInputError as exc:
        raise _bad_request(str(exc), "invalid_video_input") from exc
    if not _RULE_KEY_RE.fullmatch(req.rule_key):
        raise _bad_request("分析规则不存在", "rule_not_found")
    try:
        task = service.create_task(
            url_or_bvid=bvid,
            page_num=req.page_num,
            rule_key=req.rule_key,
            fps=req.fps,
            max_duration_s=req.max_duration_s,
            allow_text_fallback=req.allow_text_fallback,
        )
    except BiliOpsException as exc:
        # service 层只会因规则不存在等可预期原因抛业务异常
        raise _bad_request(exc.message, "task_rejected") from exc
    return {"success": True, "data": task}


@router.get("/tasks/{task_key}", dependencies=_READ)
async def get_task(task_key: str) -> Dict[str, Any]:
    """任务状态与结果（含 metadata / timeline / report_markdown / replication / frames）。"""
    service = get_video_analysis_service()
    task = service.get_task(_check_task_key(task_key))
    if task is None:
        raise HTTPException(status_code=404, detail={"error_code": "not_found", "message": "任务不存在"})
    return {"success": True, "data": task}


@router.post("/tasks/{task_key}/cancel", dependencies=_WRITE)
async def cancel_task(task_key: str) -> Dict[str, Any]:
    """取消进行中的任务；已结束的任务原样返回。"""
    service = get_video_analysis_service()
    if not service.cancel_task(_check_task_key(task_key)):
        raise HTTPException(status_code=404, detail={"error_code": "not_found", "message": "任务不存在"})
    return {"success": True, "data": service.get_task(task_key)}


@router.get("/history", dependencies=_READ)
async def list_history(
    keyword: str = Query(default="", max_length=100),
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=100000),
) -> Dict[str, Any]:
    """历史任务列表（不含报告正文）。"""
    service = get_video_analysis_service()
    return {"success": True, "data": service.list_history(keyword=keyword, limit=limit, offset=offset)}


@router.delete("/history/{task_key}", dependencies=_WRITE)
async def delete_history(task_key: str) -> Dict[str, Any]:
    """删除历史记录与对应帧缓存目录。"""
    service = get_video_analysis_service()
    if not service.delete_task(_check_task_key(task_key)):
        raise HTTPException(status_code=404, detail={"error_code": "not_found", "message": "任务不存在"})
    return {"success": True}


@router.get("/history/{task_key}/export", dependencies=_READ)
async def export_history(task_key: str) -> Response:
    """导出拆解结果为 Markdown 附件。"""
    service = get_video_analysis_service()
    task = service.get_task(_check_task_key(task_key))
    if task is None:
        raise HTTPException(status_code=404, detail={"error_code": "not_found", "message": "任务不存在"})
    filename = _safe_export_name(str(task.get("title") or ""), str(task.get("bvid") or "video"))
    return Response(
        content=_build_export_markdown(task).encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/frames/{task_key}/{frame_name}", dependencies=_READ)
async def get_frame(task_key: str, frame_name: str) -> FileResponse:
    """读取证据帧 / 故事板 JPEG；task_key 与文件名都走白名单正则，防路径穿越。"""
    _check_task_key(task_key)
    try:
        path = resolve_frame_file(task_key, frame_name)
    except (FileNotFoundError, BiliOpsException) as exc:
        raise HTTPException(status_code=404, detail={"error_code": "not_found", "message": "帧图片不存在"}) from exc
    return FileResponse(
        str(path),
        media_type="image/jpeg",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=86400"},
    )
