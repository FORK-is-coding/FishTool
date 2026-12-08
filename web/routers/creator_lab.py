"""08 创作工作台 Web 路由（prefix=/creator-lab，挂在 /api 下）。

    GET    /api/creator-lab/prefs                       # 偏好（关键词 / 来源 / 账号定位）
    PUT    /api/creator-lab/prefs
    GET    /api/creator-lab/radar                       # 各来源最新快照 + 关键词命中
    POST   /api/creator-lab/radar/refresh               # 刷新；冷却中 429
    POST   /api/creator-lab/radar/angles                # 蹭热度思路（LLM）
    GET    /api/creator-lab/comparisons
    POST   /api/creator-lab/comparisons
    GET    /api/creator-lab/comparisons/{key}
    DELETE /api/creator-lab/comparisons/{key}
    GET    /api/creator-lab/briefs?status=
    POST   /api/creator-lab/briefs
    GET    /api/creator-lab/briefs/{key}
    PUT    /api/creator-lab/briefs/{key}                # 编辑（expected_revision 乐观锁，冲突 409）
    DELETE /api/creator-lab/briefs/{key}
    POST   /api/creator-lab/briefs/{key}/topic          # 存入 01 选题库（幂等）
    GET    /api/creator-lab/briefs/{key}/export         # 导出 Markdown

- 写接口 ``require_local_write``，读接口 ``require_local_read``；``creator_lab.enabled=false`` 时全部 404；
  服务未装配 503。
- 路由只做请求体校验与错误码翻译；记录键、来源引用的存在性由 ``modules/creator_lab`` 查库判定。
"""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from core.config import config as runtime_config
from core.exceptions import BiliOpsException, LLMError, LLMNotConfiguredError, TokenLimitExceededError
from core.logger import get_logger
from modules.creator_lab.brief import BriefConflict
from modules.creator_lab.common import safe_filename
from modules.creator_lab.radar import RadarCooldown
from web.local_guard import require_local_read, require_local_write

logger = get_logger(__name__)

_services: Dict[str, Any] = {}


def set_creator_lab_services(services: Optional[Dict[str, Any]]) -> None:
    """注入 ``{"prefs","radar","comparison","brief"}``；None 表示未启用。"""
    global _services
    _services = dict(services or {})


def _svc(name: str) -> Any:
    service = _services.get(name)
    if service is None:
        raise HTTPException(status_code=503, detail={"error_code": "creator_lab_unavailable",
                                                     "message": "创作工作台服务未启用"})
    return service


def is_creator_lab_enabled() -> bool:
    raw = runtime_config.get("creator_lab.enabled", True)
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


async def require_creator_lab_enabled() -> None:
    if not is_creator_lab_enabled():
        raise HTTPException(status_code=404, detail="not_found")


router = APIRouter(prefix="/creator-lab", tags=["creator-lab"],
                   dependencies=[Depends(require_creator_lab_enabled)])
_READ = [Depends(require_local_read)]
_WRITE = [Depends(require_local_write)]


def _err(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"error_code": code, "message": message})


def _translate(exc: BiliOpsException) -> HTTPException:
    """把业务异常（含 LLM 异常，均继承 BiliOpsException）翻译成 HTTP 错误。"""
    if isinstance(exc, RadarCooldown):
        return HTTPException(status_code=429, detail={"error_code": "radar_cooldown", "message": exc.message,
                                                      "retry_after_s": exc.retry_after_s, "sources": exc.sources})
    if isinstance(exc, BriefConflict):
        return _err(409, "revision_conflict", exc.message)
    if isinstance(exc, LLMNotConfiguredError):
        return _err(503, "llm_not_configured", "该功能需要先在「03 配置」页配置大模型")
    if isinstance(exc, TokenLimitExceededError):
        return _err(429, "token_limit", getattr(exc, "user_message", "") or "今日大模型额度已用完")
    if isinstance(exc, LLMError):
        return _err(502, "llm_error", "大模型调用失败，请稍后重试")
    status = 404 if exc.code in ("TASK_NOT_FOUND", "BRIEF_SOURCE_NOT_FOUND", "BRIEF_COMMENT_NOT_FOUND") else 400
    if exc.code == "LLM_NOT_CONFIGURED":
        status = 503
    return _err(status, str(exc.code).lower(), exc.message)


# ---------------------------------------------------------------------------
# 请求体
# ---------------------------------------------------------------------------
class PrefsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    keywords: Optional[Dict[Literal["mine", "track", "competitor"], List[str]]] = None
    sources: Optional[List[str]] = Field(default=None, max_length=10)
    profile: Optional[Dict[Literal["name", "track", "audience", "style", "taboo"], str]] = None


class RefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sources: Optional[List[Literal["bilibili", "weibo", "baidu", "zhihu", "douyin"]]] = Field(default=None, max_length=5)


class AnglesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    top_n: StrictInt = Field(default=10, ge=3, le=20)


class ComparisonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_keys: List[str] = Field(..., min_length=2, max_length=6)
    title: str = Field(default="", max_length=120)


class BriefRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_type: Literal["radar", "video_task", "comparison", "manual"]
    source_ref: Dict[str, Any] = Field(default_factory=dict)
    topic: str = Field(default="", max_length=120)
    goal: Literal["growth", "engagement", "conversion", "reputation"] = "growth"
    duration_s: StrictInt = Field(default=180, ge=30, le=1200)
    extra: str = Field(default="", max_length=500)
    comment_bvid: str = Field(default="", max_length=32)


class BriefUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: StrictInt = Field(..., ge=1)
    title: Optional[str] = Field(default=None, max_length=200)
    status: Optional[Literal["draft", "adopted", "archived"]] = None
    brief: Optional[Dict[str, Any]] = None


# ---------------------------------------------------------------------------
# 偏好 / 雷达
# ---------------------------------------------------------------------------
@router.get("/prefs", dependencies=_READ)
async def get_prefs() -> Dict[str, Any]:
    return {"success": True, "data": _svc("prefs").load()}


@router.put("/prefs", dependencies=_WRITE)
async def put_prefs(req: PrefsRequest) -> Dict[str, Any]:
    patch = req.model_dump(exclude_none=True)
    return {"success": True, "data": _svc("prefs").save(patch)}


@router.get("/radar", dependencies=_READ)
async def get_radar() -> Dict[str, Any]:
    return {"success": True, "data": _svc("radar").latest()}


@router.post("/radar/refresh", dependencies=_WRITE)
async def refresh_radar(req: RefreshRequest) -> Dict[str, Any]:
    try:
        data = await _svc("radar").refresh(req.sources)
    except BiliOpsException as exc:
        raise _translate(exc) from exc
    return {"success": True, "data": data}


@router.post("/radar/angles", dependencies=_WRITE)
async def radar_angles(req: AnglesRequest) -> Dict[str, Any]:
    try:
        data = await _svc("radar").suggest_angles(top_n=req.top_n)
    except BiliOpsException as exc:
        raise _translate(exc) from exc
    return {"success": True, "data": data}


# ---------------------------------------------------------------------------
# 横向对比
# ---------------------------------------------------------------------------
@router.get("/comparisons", dependencies=_READ)
async def list_comparisons(limit: int = Query(default=30, ge=1, le=100)) -> Dict[str, Any]:
    return {"success": True, "data": _svc("comparison").list(limit=limit)}


@router.post("/comparisons", dependencies=_WRITE)
async def create_comparison(req: ComparisonRequest) -> Dict[str, Any]:
    try:
        data = await _svc("comparison").create(req.task_keys, title=req.title)
    except BiliOpsException as exc:
        raise _translate(exc) from exc
    return {"success": True, "data": data}


@router.get("/comparisons/{key}", dependencies=_READ)
async def get_comparison(key: str) -> Dict[str, Any]:
    data = _svc("comparison").get(key)
    if data is None:
        raise _err(404, "not_found", "对比报告不存在")
    return {"success": True, "data": data}


@router.delete("/comparisons/{key}", dependencies=_WRITE)
async def delete_comparison(key: str) -> Dict[str, Any]:
    if not _svc("comparison").delete(key):
        raise _err(404, "not_found", "对比报告不存在")
    return {"success": True}


# ---------------------------------------------------------------------------
# Brief
# ---------------------------------------------------------------------------
@router.get("/briefs", dependencies=_READ)
async def list_briefs(status: str = Query(default="", max_length=16),
                      limit: int = Query(default=50, ge=1, le=100)) -> Dict[str, Any]:
    return {"success": True, "data": _svc("brief").list(status=status, limit=limit)}


@router.post("/briefs", dependencies=_WRITE)
async def create_brief(req: BriefRequest) -> Dict[str, Any]:
    try:
        data = await _svc("brief").generate(source_type=req.source_type, source_ref=req.source_ref, topic=req.topic,
                                            goal=req.goal, duration_s=req.duration_s, extra=req.extra,
                                            comment_bvid=req.comment_bvid)
    except BiliOpsException as exc:
        raise _translate(exc) from exc
    return {"success": True, "data": data}


@router.get("/briefs/{key}", dependencies=_READ)
async def get_brief(key: str) -> Dict[str, Any]:
    data = _svc("brief").get(key)
    if data is None:
        raise _err(404, "not_found", "方案不存在")
    return {"success": True, "data": data}


@router.put("/briefs/{key}", dependencies=_WRITE)
async def update_brief(key: str, req: BriefUpdateRequest) -> Dict[str, Any]:
    try:
        data = _svc("brief").update(key, expected_revision=req.expected_revision,
                                    title=req.title, status=req.status, brief=req.brief)
    except BiliOpsException as exc:
        raise _translate(exc) from exc
    if data is None:
        raise _err(404, "not_found", "方案不存在")
    return {"success": True, "data": data}


@router.delete("/briefs/{key}", dependencies=_WRITE)
async def delete_brief(key: str) -> Dict[str, Any]:
    if not _svc("brief").delete(key):
        raise _err(404, "not_found", "方案不存在")
    return {"success": True}


@router.post("/briefs/{key}/topic", dependencies=_WRITE)
async def brief_to_topic(key: str) -> Dict[str, Any]:
    data = _svc("brief").save_to_topic_library(key)
    if data is None:
        raise _err(404, "not_found", "方案不存在")
    return {"success": True, "data": data}


@router.get("/briefs/{key}/export", dependencies=_READ)
async def export_brief(key: str) -> Response:
    data = _svc("brief").get(key)
    if data is None:
        raise _err(404, "not_found", "方案不存在")
    filename = safe_filename(data["title"], "_brief.md")
    return Response(
        content=(data.get("report_markdown") or "").encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )
