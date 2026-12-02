"""评论预警闭环 Web API 路由（挂在 /api/comment 下）。"""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from core.exceptions import LLMError, LLMNotConfiguredError, TokenLimitExceededError
from core.logger import get_logger
from modules.comment import alerts_service
from web.local_guard import require_local_read, require_local_write

from . import comment as comment_router

logger = get_logger(__name__)

router = APIRouter()
_READ = [Depends(require_local_read)]
_WRITE = [Depends(require_local_write)]


def _err(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"error_code": code, "message": message})


def _sync_running_monitor(rules: Dict[str, Any]) -> None:
    mon = comment_router._monitor
    if mon is not None:
        alerts_service.apply_rules_to_monitor(mon, rules)


class AlertPatchRequest(BaseModel):
    status: Optional[Literal["new", "watch", "confirmed", "ignored"]] = None
    note: Optional[str] = Field(default=None, max_length=500)


class AlertNoiseRequest(BaseModel):
    keywords: List[str] = Field(default_factory=list)
    note: Optional[str] = Field(default=None, max_length=500)


class AlertClearRequest(BaseModel):
    scope: Literal["ignored", "older_than_days"]
    days: int = Field(default=30, ge=1, le=3650)


class AlertRulesRequest(BaseModel):
    custom_keywords: Optional[List[str]] = None
    noise_rules: Optional[List[str]] = None
    context_hints: Optional[List[str]] = None
    negative_ratio_threshold: Optional[float] = None
    comment_surge_threshold: Optional[float] = None
    risk_count_threshold: Optional[int] = None
    dedupe_window_hours: Optional[int] = None


# 静态路径必须注册在动态 /{alert_id} 之前
@router.get("/alerts/overview", dependencies=_READ)
async def get_alerts_overview(
    status: str = Query(default="unhandled"),
    bvid: Optional[str] = Query(default=None),
    level: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> Dict[str, Any]:
    try:
        data = alerts_service.get_alerts_overview(status=status, bvid=bvid, level=level, limit=limit)
    except ValueError as exc:
        raise _err(400, "invalid_query", str(exc)) from exc
    return {"success": True, "data": data}


@router.post("/alerts/clear", dependencies=_WRITE)
async def clear_alerts(request: AlertClearRequest) -> Dict[str, Any]:
    try:
        deleted = alerts_service.clear_alerts(scope=request.scope, days=request.days)
    except ValueError as exc:
        raise _err(400, "invalid_clear_scope", str(exc)) from exc
    return {"success": True, "data": {"deleted": deleted}}


@router.patch("/alerts/{alert_id}", dependencies=_WRITE)
async def patch_alert(alert_id: int, request: AlertPatchRequest) -> Dict[str, Any]:
    if request.status is None and request.note is None:
        raise _err(400, "empty_patch", "请提供需要更新的状态或备注")
    try:
        updated = alerts_service.update_alert(alert_id, status=request.status, note=request.note)
    except ValueError as exc:
        raise _err(400, "invalid_alert_status", str(exc)) from exc
    if updated is None:
        raise _err(404, "alert_not_found", "预警不存在")
    return {"success": True, "data": updated}


@router.post("/alerts/{alert_id}/noise", dependencies=_WRITE)
async def add_alert_noise(alert_id: int, request: AlertNoiseRequest) -> Dict[str, Any]:
    try:
        updated, rules = alerts_service.add_noise_and_ignore(
            alert_id, request.keywords, note=request.note
        )
    except ValueError as exc:
        raise _err(400, "invalid_noise_keywords", str(exc)) from exc
    if updated is None:
        raise _err(404, "alert_not_found", "预警不存在")
    _sync_running_monitor(rules)
    return {"success": True, "data": {"alert": updated, "rules": rules}}


@router.post("/alerts/{alert_id}/review", dependencies=_WRITE)
async def review_alert(alert_id: int) -> Dict[str, Any]:
    try:
        reviewed = await alerts_service.review_alert(alert_id)
    except LLMNotConfiguredError as exc:
        raise _err(503, "llm_not_configured", "请先在「03 配置」页配置大模型") from exc
    except TokenLimitExceededError as exc:
        raise _err(429, "token_limit", "今日大模型额度已用完") from exc
    except LLMError as exc:
        raise _err(502, "llm_error", "模型未能完成复核，请检查配置或稍后重试") from exc
    if reviewed is None:
        raise _err(404, "alert_not_found", "预警不存在")
    return {"success": True, "data": reviewed}


@router.get("/alert-rules", dependencies=_READ)
async def get_alert_rules() -> Dict[str, Any]:
    return {"success": True, "data": alerts_service.load_rules()}


@router.put("/alert-rules", dependencies=_WRITE)
async def put_alert_rules(request: AlertRulesRequest) -> Dict[str, Any]:
    payload = request.model_dump(exclude_unset=True)
    try:
        saved = alerts_service.save_rules(payload)
    except ValueError as exc:
        raise _err(400, "invalid_alert_rules", str(exc)) from exc
    _sync_running_monitor(saved)
    return {"success": True, "data": saved}
