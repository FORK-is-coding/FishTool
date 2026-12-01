"""单视频跟踪（``hotspot_watch``）管理 API（FishTool 02 · 批 4）。

职责：把 02 批 2 / 批 3 落地的 watch 数据与服务通过 Web API 暴露出去：

- ``GET  /watch``                列表（支持 ``state`` 三态过滤 + ``limit``/``offset`` 分页）；
- ``GET  /watch/{bvid}``         单目标详情（含 ``state_json`` / ``failure_count`` /
  ``last_error_code`` / ``next_due_epoch_s`` 等）；
- ``POST /watch``                手动加 watch（``bvid`` 必填，``collection_tid`` /
  ``sample_interval_s`` 可选；重复 bvid 走库里幂等 UPSERT，不炸）；
- ``POST /watch/{bvid}/release`` 手动停追（写 ``stop_reason='manual_stop'`` +
  ``released_epoch_s``，``active=0``）；
- ``POST /watch/collector/enable|disable`` 运行时启停持续采集并持久化开关。

口径（批 4 硬要求，照单实现）：
- 三态判定**唯一复用** ``modules.hotspot.watch_store.classify_state``；本文件不另写
  一套 ``active`` / ``ttl`` 判断，避免两套判断早晚漂移；
- 手动停追写 ``manual_stop``；自动到期释放由 ``watch_store.release_expired`` 负责，
  本文件一行不碰，故自动到期行的原因码不受手动路径影响（重复调用为幂等空操作）；
- 列表每项带**算好的** ``state`` 字段（由 ``classify_state(row, now)`` 现算下发），
  前端不自行判断三态；
- 列表 / 详情 / 创建响应另带 ``collector``（watch 采样任务运行态）与 ``display_state``：
  tracking 但采样任务未运行时为 ``pending_enable``，``state`` 三态本身不变；
- 时间字段一律 ``*_epoch_s`` 原样透出，本层**不做任何格式化 / 时区换算**。

事务口径：读路径只查不改；写路径由本文件 ``commit``（``watch_store`` 只 ``flush``，
不 commit / rollback / close，事务由调用方持有）。
"""
from __future__ import annotations

import time
from typing import Any, Callable, Optional

from fastapi import Depends, HTTPException, Query
from sqlalchemy import update

from core.database import HotspotWatch, get_session
from core.logger import get_logger
from modules.hotspot.watch_store import WatchState, classify_state, upsert_watch
from web.local_guard import require_local_write

from . import router
from .schemas import WatchCreateRequest

logger = get_logger(__name__)

#: ``/watch`` 链路**恒用** ``algorithm/lifecycle_v2.LifecycleV2``：编排层缺省构造器
#: ``watch_service._build_detector`` 与 ``watch_service.DEFAULT_DETECTOR`` 都硬绑该类。
#: 故本层版本号**写死取自该链路**，**不经算法注册表**——注册表默认是 ``heuristic_v1``，
#: 且其注册名与 watch 实际算法解耦，走注册表会引入「报错版本 / KeyError」风险。
#: 单测钉死本常量与 ``LifecycleV2().version`` 等值，防漂移。
_WATCH_ALGORITHM_VERSION = "lifecycle_v2"

#: state 过滤合法取值：唯一来源是 watch_store 的 ``WatchState`` 枚举，不在此另造态名。
_WATCH_STATE_VALUES = frozenset(state.value for state in WatchState)

#: watch 采样循环的开启配置项（与 ``core/monitor_service.py`` 中 ``start()`` 的判断同名）。
_WATCH_ENABLE_CONFIG_KEY = "monitor.watch_enable"

#: 展示态：记录处于 tracking，但后台 watch 采样任务未运行（state 三态本身不变）。
_DISPLAY_PENDING_ENABLE = "pending_enable"

#: 常驻服务运行态提供者（由 ``web/main.py`` lifespan 注入，返回 ``snapshot()`` 结构）。
_runtime_provider: Optional[Callable[[], dict]] = None
_enable_watch_controller: Optional[Callable[[], Any]] = None
_disable_watch_controller: Optional[Callable[[], Any]] = None


def configure_runtime(provider: Optional[Callable[[], dict]]) -> None:
    """注入常驻服务运行态提供者（由 ``web/main.py`` lifespan 或测试调用）。

    Args:
        provider: 无参可调用对象，返回含 ``watch_task_running`` 的 dict
            （即 ``ResidentCommentMonitor.snapshot()``）；传 None 表示解除注入。
    """
    global _runtime_provider
    _runtime_provider = provider


def configure_collector_controls(
    enable: Optional[Callable[[], Any]], disable: Optional[Callable[[], Any]]
) -> None:
    """注入 watch 运行时启停控制器；应用关闭时须解除注入。"""
    global _enable_watch_controller, _disable_watch_controller
    _enable_watch_controller = enable
    _disable_watch_controller = disable


def _collector_status() -> dict[str, Any]:
    """读取 watch 采样任务的运行态；未注入或读取异常时按「未运行」降级，绝不抛出。

    Returns:
        ``{"running": bool, "status_known": bool, "enable_config_key": str}``；
        ``status_known=False`` 表示无法确认运行态（未注入 / 读取失败）。
    """
    status = {"running": False, "status_known": False, "enable_config_key": _WATCH_ENABLE_CONFIG_KEY}
    if _runtime_provider is None:
        return status
    try:
        snapshot = _runtime_provider() or {}
        status["running"] = bool(snapshot.get("watch_task_running", False))
        status["status_known"] = "watch_task_running" in snapshot
    except Exception as exc:  # noqa: BLE001 - 运行态只用于展示，读取失败不阻断 watch 接口
        logger.warning("读取 watch 采样任务运行态失败，按未运行展示: %s", exc)
    return status


def _display_state(state: str, collector: dict[str, Any]) -> str:
    """计算展示态：tracking 且采集任务未运行时为 ``pending_enable``，其余原样透传 state。

    Args:
        state: ``classify_state`` 算好的三态值。
        collector: :func:`_collector_status` 的结果。

    Returns:
        展示态字符串。
    """
    if state == WatchState.TRACKING.value and not collector.get("running"):
        return _DISPLAY_PENDING_ENABLE
    return state


def _with_collector(dto: dict[str, Any]) -> dict[str, Any]:
    """给单目标 DTO 附上 ``collector`` 运行态与 ``display_state``（详情 / 创建接口用）。

    Args:
        dto: :func:`_serialize_watch_dto` 的结果。

    Returns:
        同一个 dict，追加 ``collector`` 与 ``display_state`` 两个字段。
    """
    collector = _collector_status()
    dto["collector"] = collector
    dto["display_state"] = _display_state(dto["state"], collector)
    return dto


def _now_epoch_s() -> int:
    """返回当前 UTC 秒级时间戳（本模块唯一取时入口，便于测试注入固定时钟）。

    Returns:
        秒级 int 时间戳。
    """
    return int(time.time())


def _serialize_watch(row: HotspotWatch, now_epoch_s: int) -> dict[str, Any]:
    """把一行 ``hotspot_watch`` 序列化为 API DTO。

    时间字段一律 ``*_epoch_s`` 原样透出、不做格式化；``state`` 由
    ``classify_state(row, now)`` 现算，保证与算法层三态判定同源。

    Args:
        row: ``hotspot_watch`` ORM 行。
        now_epoch_s: 判定时刻（UTC 秒）。

    Returns:
        可直接 JSON 化的 dict（字段名与表列一一对应，附算好的 ``state``）。
    """
    return {
        "bvid": row.bvid,
        "category_key": row.category_key,
        "collection_tid": row.collection_tid,
        "discovery_source": row.discovery_source,
        "active": bool(row.active),
        "stop_reason": row.stop_reason,
        "first_seen_epoch_s": row.first_seen_epoch_s,
        "last_seen_epoch_s": row.last_seen_epoch_s,
        "ttl_end_epoch_s": row.ttl_end_epoch_s,
        "released_epoch_s": row.released_epoch_s,
        "next_due_epoch_s": row.next_due_epoch_s,
        "last_attempt_epoch_s": row.last_attempt_epoch_s,
        "last_success_epoch_s": row.last_success_epoch_s,
        "failure_count": row.failure_count,
        "last_error_code": row.last_error_code,
        "sample_interval_s": row.sample_interval_s,
        "last_evaluation_epoch_s": row.last_evaluation_epoch_s,
        "last_confirmed_stage": row.last_confirmed_stage,
        "state_json": row.state_json,
        "state_revision": row.state_revision,
        "coverage_ratio": row.coverage_ratio,
        "coverage_state": row.coverage_state,
        "state": classify_state(row, now_epoch_s).value,
    }


def _serialize_watch_dto(row: HotspotWatch, now_epoch_s: int) -> dict[str, Any]:
    """序列化一行 watch 并附上**链路算法版本号**，供 /watch 系列端点统一下发。

    版本号**写死取自 watch 链路**（恒 ``LifecycleV2``）；不改动 :func:`_serialize_watch`
    本身（其契约是「字段名与表列一一对应」）。纯加字段，不改既有字段名与语义。

    Args:
        row: ``hotspot_watch`` ORM 行。
        now_epoch_s: 判定时刻（UTC 秒）。

    Returns:
        dict: :func:`_serialize_watch` 的结果外加 ``algorithm_version``。
    """
    dto = _serialize_watch(row, now_epoch_s)
    dto["algorithm_version"] = _WATCH_ALGORITHM_VERSION
    return dto


async def _set_collector_enabled(enabled: bool) -> dict[str, Any]:
    """调用已装配的启停控制器，并返回重新读取的采集状态。"""
    controller = _enable_watch_controller if enabled else _disable_watch_controller
    if controller is None:
        raise HTTPException(status_code=503, detail="watch 采样控制服务尚未初始化")
    try:
        await controller()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"watch 采样配置无效: {exc}") from exc
    except Exception as exc:
        logger.error("切换 watch 采样任务失败: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"切换 watch 采样任务失败: {exc}") from exc
    return {"success": True, "data": {"collector": _collector_status()}}


@router.post("/watch/collector/enable", dependencies=[Depends(require_local_write)])
async def enable_collector():
    """运行时开启持续采集并持久化开关。"""
    return await _set_collector_enabled(True)


@router.post("/watch/collector/disable", dependencies=[Depends(require_local_write)])
async def disable_collector():
    """运行时停止持续采集，保留所有跟踪目标。"""
    return await _set_collector_enabled(False)


@router.get("/watch")
async def list_watch(
    state: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    """列出跟踪目标，支持三态过滤与分页。

    Args:
        state: 可选过滤值，取值 ``tracking`` / ``expired`` / ``released``；缺省返回全部。
        limit: 单页条数，1—200，默认 50。
        offset: 起始偏移，>=0，默认 0。

    Returns:
        ``{"success": True, "data": {"items": [...], "total": N, "limit": L, "offset": O}}``。
        其中 ``total`` 是**过滤后**的匹配总数，``items`` 是「先过滤、后分页」的切片；
        data 另带 ``collector``（采样任务运行态），每项另带 ``display_state``。

    Raises:
        HTTPException: state 非法 400；库读取失败 500。
    """
    if state is not None and state not in _WATCH_STATE_VALUES:
        raise HTTPException(status_code=400, detail=f"未知的 state 过滤值: {state}")

    now_epoch_s = _now_epoch_s()
    session = get_session()
    try:
        # 三态过滤一律走 classify_state（逐行现算），不在 SQL 里另写一套 active/ttl 判断。
        rows = session.query(HotspotWatch).order_by(HotspotWatch.id.asc()).all()
        # 采集任务运行态整页只读一次；state 过滤仍只按三态，不受展示态影响。
        collector = _collector_status()
        matched: list[dict[str, Any]] = []
        for row in rows:
            item = _serialize_watch(row, now_epoch_s)
            if state is None or item["state"] == state:
                item["display_state"] = _display_state(item["state"], collector)
                matched.append(item)
        # 先按 state 过滤，再对逻辑结果集做分页，避免「SQL 先分页后过滤」造成漏项。
        page = matched[offset: offset + limit]
        return {
            "success": True,
            "data": {
                "items": page,
                "total": len(matched),
                "limit": limit,
                "offset": offset,
                # 来源字段：与本页每个目标所用算法同源（watch 链路恒 LifecycleV2）。
                "algorithm_version": _WATCH_ALGORITHM_VERSION,
                "collector": collector,
            },
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("读取跟踪列表失败: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"读取跟踪列表失败: {exc}") from exc
    finally:
        session.close()


@router.get("/watch/{bvid}")
async def get_watch(bvid: str):
    """返回单个跟踪目标的详情。

    Args:
        bvid: 视频 BV 号（路径参数）。

    Returns:
        ``{"success": True, "data": {...}}``；data 含 ``state_json``、``failure_count``、
        ``last_error_code``、``next_due_epoch_s`` 等全部列与算好的 ``state``。

    Raises:
        HTTPException: 目标不存在 404；库读取失败 500。
    """
    now_epoch_s = _now_epoch_s()
    session = get_session()
    try:
        row = session.query(HotspotWatch).filter(HotspotWatch.bvid == bvid).first()
        if row is None:
            raise HTTPException(status_code=404, detail=f"跟踪目标不存在: {bvid}")
        return {"success": True, "data": _with_collector(_serialize_watch_dto(row, now_epoch_s))}
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("读取跟踪目标失败 bvid=%s: %s", bvid, exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"读取跟踪目标失败: {exc}") from exc
    finally:
        session.close()


@router.post("/watch")
async def create_watch(payload: WatchCreateRequest):
    """手动加入一个跟踪目标（重复 bvid 走幂等 UPSERT，不报错、不重置调度）。

    Args:
        payload: ``WatchCreateRequest``；``bvid`` 必填，``collection_tid`` /
            ``sample_interval_s`` 可选（缺省时沿用库内既有值 / watch_store 默认 3600）。

    Returns:
        ``{"success": True, "data": {...}}``，data 为入库后的行；重复 bvid 时返回既有行，
        幂等结果一致。

    Raises:
        HTTPException: bvid 非法 400；写库失败 500。
    """
    now_epoch_s = _now_epoch_s()
    session = get_session()
    try:
        kwargs: dict[str, Any] = {"bvid": payload.bvid, "now_epoch_s": now_epoch_s}
        if payload.collection_tid is not None:
            kwargs["collection_tid"] = payload.collection_tid
        if payload.sample_interval_s is not None:
            kwargs["sample_interval_s"] = payload.sample_interval_s
        # upsert_watch 只 flush；幂等由 bvid UNIQUE + ON CONFLICT 保证，重复不产生第二行。
        row = upsert_watch(session, **kwargs)
        session.commit()
        session.refresh(row)
        return {"success": True, "data": _with_collector(_serialize_watch_dto(row, now_epoch_s))}
    except ValueError as exc:
        session.rollback()
        logger.warning("加入跟踪参数非法 bvid=%s: %s", payload.bvid, exc)
        raise HTTPException(status_code=400, detail=f"非法的跟踪参数: {exc}") from exc
    except HTTPException:
        raise
    except Exception as exc:
        session.rollback()
        logger.error("加入跟踪失败 bvid=%s: %s", payload.bvid, exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"加入跟踪失败: {exc}") from exc
    finally:
        session.close()


@router.post("/watch/{bvid}/release")
async def release_watch(bvid: str):
    """手动停追：把仍在池中的目标置为「已释放」，写 ``stop_reason='manual_stop'``。

    口径：只有**手动停追**才写 ``manual_stop``；自动到期释放由
    ``watch_store.release_expired`` 负责，本接口不碰，因此已释放行（无论自动还是手动）
    不会被本接口再次改写原因码——对已释放行重复调用是幂等空操作。

    Args:
        bvid: 视频 BV 号（路径参数）。

    Returns:
        ``{"success": True, "data": {...}}``，data 为释放后的行（``state`` 应为 released）。

    Raises:
        HTTPException: 目标不存在 404；写库失败 500。
    """
    now_epoch_s = _now_epoch_s()
    session = get_session()
    try:
        exists = session.query(HotspotWatch.id).filter(HotspotWatch.bvid == bvid).first()
        if exists is None:
            raise HTTPException(status_code=404, detail=f"跟踪目标不存在: {bvid}")
        # 条件 UPDATE：只释放仍在池中的行，不覆盖已释放行原有的 stop_reason；
        # 释放改变调度状态，按 02 §0 裁定一同事务内 state_revision + 1（fence 迟到写入）。
        session.execute(
            update(HotspotWatch)
            .where(HotspotWatch.bvid == bvid, HotspotWatch.active.is_(True))
            .values(
                active=False,
                stop_reason="manual_stop",
                released_epoch_s=now_epoch_s,
                state_revision=HotspotWatch.state_revision + 1,
            )
        )
        session.commit()
        row = session.query(HotspotWatch).filter(HotspotWatch.bvid == bvid).one()
        return {"success": True, "data": _serialize_watch_dto(row, now_epoch_s)}
    except HTTPException:
        raise
    except Exception as exc:
        session.rollback()
        logger.error("停止跟踪失败 bvid=%s: %s", bvid, exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"停止跟踪失败: {exc}") from exc
    finally:
        session.close()
