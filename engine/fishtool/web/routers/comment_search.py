"""02 评论监控 · 评论关键词检索、CSV 导出与脱敏 AI 归纳报告路由（挂在 /api/comment 下）。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from core.exceptions import LLMError, LLMNotConfiguredError, TokenLimitExceededError
from core.logger import get_logger
from modules.comment import search as search_service
from modules.comment.search import NoMatchedCommentsError
from web.local_guard import require_local_read, require_local_write

logger = get_logger(__name__)

router = APIRouter()
_READ = [Depends(require_local_read)]
_WRITE = [Depends(require_local_write)]


def _err(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"error_code": code, "message": message})


class SearchReportRequest(BaseModel):
    keywords: Optional[str] = Field(default=None, max_length=1200)
    exclude_keywords: Optional[str] = Field(default=None, max_length=1200)
    match_mode: Literal["any", "all"] = "any"
    bvid: Optional[str] = Field(default=None, max_length=200)
    start_date: Optional[str] = Field(default=None, max_length=20)
    end_date: Optional[str] = Field(default=None, max_length=20)
    sentiment: Literal["all", "positive", "negative", "neutral", "risk"] = "all"
    sort: Literal["ctime_desc", "like_desc"] = "ctime_desc"
    requirements: str = Field(default="", max_length=500)


@router.get("/videos", dependencies=_READ)
async def list_comment_videos() -> Dict[str, Any]:
    return {"success": True, "data": {"videos": search_service.list_search_videos()}}


@router.get("/search", dependencies=_READ)
async def search_comments(
    keywords: Optional[str] = Query(default=None),
    exclude_keywords: Optional[str] = Query(default=None),
    match_mode: str = Query(default="any"),
    bvid: Optional[str] = Query(default=None),
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    sentiment: str = Query(default="all"),
    sort: str = Query(default="ctime_desc"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=search_service.MAX_PAGE_SIZE),
) -> Dict[str, Any]:
    try:
        data = search_service.search_comments(
            keywords=keywords,
            exclude_keywords=exclude_keywords,
            match_mode=match_mode,
            bvid=bvid,
            start_date=start_date,
            end_date=end_date,
            sentiment=sentiment,
            sort=sort,
            page=page,
            page_size=page_size,
        )
    except ValueError as exc:
        raise _err(400, "invalid_search_params", str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/search/export", dependencies=_READ)
async def export_search_comments(
    keywords: Optional[str] = Query(default=None),
    exclude_keywords: Optional[str] = Query(default=None),
    match_mode: str = Query(default="any"),
    bvid: Optional[str] = Query(default=None),
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    sentiment: str = Query(default="all"),
    sort: str = Query(default="ctime_desc"),
) -> StreamingResponse:
    try:
        csv_text, truncated, total = search_service.export_search_csv(
            keywords=keywords,
            exclude_keywords=exclude_keywords,
            match_mode=match_mode,
            bvid=bvid,
            start_date=start_date,
            end_date=end_date,
            sentiment=sentiment,
            sort=sort,
        )
    except ValueError as exc:
        raise _err(400, "invalid_search_params", str(exc)) from exc

    filename = f"comments_search_{datetime.now():%Y%m%d%H%M}.csv"
    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"',
        "X-Export-Truncated": "true" if truncated else "false",
        "X-Export-Total": str(total),
    }
    return StreamingResponse(
        iter([csv_text]),
        media_type="text/csv; charset=utf-8",
        headers=headers,
    )


@router.post("/search/report", dependencies=_WRITE)
async def create_search_report(request: SearchReportRequest) -> Dict[str, Any]:
    try:
        data = await search_service.generate_search_report(
            keywords=request.keywords,
            exclude_keywords=request.exclude_keywords,
            match_mode=request.match_mode,
            bvid=request.bvid,
            start_date=request.start_date,
            end_date=request.end_date,
            sentiment=request.sentiment,
            sort=request.sort,
            requirements=request.requirements,
        )
    except NoMatchedCommentsError as exc:
        raise _err(400, "no_matched_comments", str(exc)) from exc
    except ValueError as exc:
        raise _err(400, "invalid_search_params", str(exc)) from exc
    except LLMNotConfiguredError as exc:
        raise _err(503, "llm_not_configured", "请先在「03 配置」页配置大模型") from exc
    except TokenLimitExceededError as exc:
        raise _err(429, "token_limit", "今日大模型额度已用完") from exc
    except LLMError as exc:
        raise _err(502, "llm_error", "模型未能生成归纳报告，请检查配置或稍后重试") from exc
    return {"success": True, "data": data}
