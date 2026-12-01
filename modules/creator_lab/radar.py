"""站外热点雷达：手动刷新各平台公开热榜、快照落库、关键词命中与借势角度。

原则：
- 采集与结论分离：快照与命中表是事实；借势角度是 AI 建议，单独接口生成。
- 某来源失败或被跳过时如实记录 ``status`` 与原因，前端不得把「没抓到」显示成「没有热点」。
- 只做手动刷新：同一来源 60 秒冷却，快照 10 分钟内视为新鲜（``fresh``）。
"""
from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional

from core.database import CreatorRadarSnapshot, get_session
from core.exceptions import BiliOpsException
from core.logger import get_logger
from core.net_guard import OutboundBlocked, OutboundFailed, fetch_public_json
from core.request_budget import RequestBudgetExceeded

from .common import INJECTION_GUARD, clip_list, clip_text, extract_json_object, usage_tokens
from .prefs import RADAR_SOURCES, PreferenceStore
from .radar_sources import (
    EXTERNAL_SOURCES,
    SOURCE_LABELS,
    SourceParseError,
    parse_bilibili_keywords,
)

logger = get_logger(__name__)

REFRESH_COOLDOWN_S = 60
#: B站热搜与 06 常驻发现共用 (no_cookie, discovery) 每日配额（budget.yaml 保底类别），最多 10 分钟一次。
BILI_MIN_INTERVAL_S = 600
FRESH_WINDOW_S = 600
SNAPSHOT_RETENTION_DAYS = 7

#: B站热搜 fetcher：返回 ``BroadKeyword`` 列表（或 dict 列表）；由 web 层注入，复用 06 发现通道。
BiliFetcher = Callable[[], Awaitable[List[Any]]]
#: 外部 JSON fetcher（测试可注入）：签名同 :func:`core.net_guard.fetch_public_json`。
JsonFetcher = Callable[..., Awaitable[Any]]


class RadarCooldown(BiliOpsException):
    """来源仍在冷却期。"""

    def __init__(self, sources: List[str], retry_after_s: int) -> None:
        super().__init__(f"刷新过于频繁，请 {retry_after_s} 秒后再试", "RADAR_COOLDOWN")
        self.sources = sources
        self.retry_after_s = retry_after_s


def compile_keyword(word: str) -> "re.Pattern[str]":
    """关键词按字面量匹配（先转义，避免 ``C++``、``.`` 被当成正则）。"""
    return re.compile(re.escape(word), re.IGNORECASE)


def match_keywords(snapshots: List[Dict[str, Any]], keywords: Dict[str, List[str]]) -> List[Dict[str, Any]]:
    """在各来源最新快照里查关键词命中，返回 ``[{keyword, group, hits[...]}]``（只含有命中的词）。"""
    results: List[Dict[str, Any]] = []
    for group in ("mine", "track", "competitor"):
        for word in keywords.get(group) or []:
            pattern = compile_keyword(word)
            hits = []
            for snap in snapshots:
                for item in snap.get("items") or []:
                    if pattern.search(str(item.get("title") or "")):
                        hits.append({
                            "source": snap["source"],
                            "source_label": SOURCE_LABELS.get(snap["source"], snap["source"]),
                            "rank": item.get("rank"),
                            "title": item.get("title"),
                            "url": item.get("url") or "",
                            "hot_value": item.get("hot_value"),
                        })
            if hits:
                hits.sort(key=lambda h: (h["rank"] or 9999))
                results.append({"keyword": word, "group": group, "hits": hits})
    return results


class RadarService:
    """雷达服务（无常驻任务，全部由请求驱动）。"""

    def __init__(
        self,
        *,
        session_factory: Callable[[], Any] = get_session,
        prefs: Optional[PreferenceStore] = None,
        bili_fetcher: Optional[BiliFetcher] = None,
        json_fetcher: JsonFetcher = fetch_public_json,
        llm_factory: Optional[Callable[[], Any]] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._session_factory = session_factory
        self._prefs = prefs or PreferenceStore(session_factory)
        self._bili_fetcher = bili_fetcher
        self._json_fetcher = json_fetcher
        self._llm_factory = llm_factory
        self._clock = clock
        self._last_refresh: Dict[str, float] = {}
        self._lock = asyncio.Lock()

    # ---------------------------------------------------------------- 读取
    def latest(self, *, cooling: Optional[Dict[str, int]] = None) -> Dict[str, Any]:
        """每个启用来源：最近一次尝试的状态 + 最近一次成功的榜单（失败不会覆盖旧榜单）+ 关键词命中。

        ``sources`` 里每项的 ``status`` / ``message`` / ``attempted_at`` 来自最近一次尝试；
        ``items`` / ``captured_at`` / ``snapshot_id`` 来自最近一次成功（没有成功过时为空）。
        """
        prefs = self._prefs.load()
        now = datetime.now()
        present: List[Dict[str, Any]] = []
        for source in prefs["sources"]:
            attempt = self._latest_snapshot(source)
            if attempt is None:
                continue
            good = attempt if attempt["status"] == "ok" else self._latest_snapshot(source, ok_only=True)
            entry = {
                "source": source,
                "source_label": SOURCE_LABELS.get(source, source),
                "status": attempt["status"],
                "message": attempt["message"],
                "attempted_at": attempt["captured_at"],
                "snapshot_id": good["snapshot_id"] if good else "",
                "items": good["items"] if good else [],
                "item_count": good["item_count"] if good else 0,
                "captured_at": good["captured_at"] if good else "",
                "fresh": bool(good) and (now - good["captured_at_dt"]).total_seconds() <= FRESH_WINDOW_S,
                "stale": bool(good) and attempt["status"] != "ok",
                "cooling_s": (cooling or {}).get(source, 0),
            }
            present.append(entry)
        missing = [s for s in prefs["sources"] if all(p["source"] != s for p in present)]
        return {
            "sources": present,
            "never_fetched": missing,
            "hits": match_keywords([s for s in present if s["items"]], prefs["keywords"]),
            "keywords": prefs["keywords"],
            "labels": dict(SOURCE_LABELS),
        }

    def get_item(self, snapshot_id: str, rank: int) -> Optional[Dict[str, Any]]:
        """按快照 + 名次取一条热榜条目（Brief 来源用）。"""
        db = self._session_factory()
        try:
            row = db.query(CreatorRadarSnapshot).filter(CreatorRadarSnapshot.snapshot_id == snapshot_id).first()
            if row is None:
                return None
            for item in row.items_json or []:
                if item.get("rank") == rank:
                    return dict(item, source=row.source, source_label=SOURCE_LABELS.get(row.source, row.source),
                                snapshot_id=row.snapshot_id, captured_at=row.captured_at.isoformat())
            return None
        finally:
            db.close()

    def _latest_snapshot(self, source: str, *, ok_only: bool = False) -> Optional[Dict[str, Any]]:
        db = self._session_factory()
        try:
            query = db.query(CreatorRadarSnapshot).filter(CreatorRadarSnapshot.source == source)
            if ok_only:
                query = query.filter(CreatorRadarSnapshot.status == "ok")
            row = query.order_by(CreatorRadarSnapshot.captured_at.desc(), CreatorRadarSnapshot.id.desc()).first()
            if row is None:
                return None
            return {
                "snapshot_id": row.snapshot_id,
                "source": row.source,
                "source_label": SOURCE_LABELS.get(row.source, row.source),
                "status": row.status,
                "message": row.message or "",
                "items": row.items_json or [],
                "item_count": row.item_count or 0,
                "captured_at": row.captured_at.isoformat(),
                "captured_at_dt": row.captured_at,
            }
        finally:
            db.close()

    # ---------------------------------------------------------------- 刷新
    def _cooldown_for(self, source: str) -> int:
        """B站热搜与 06 常驻发现共用 (no_cookie, discovery) 配额，最小间隔放宽到 10 分钟。"""
        return BILI_MIN_INTERVAL_S if source == "bilibili" else REFRESH_COOLDOWN_S

    async def refresh(self, sources: Optional[Iterable[str]] = None) -> Dict[str, Any]:
        """并发刷新指定来源（缺省为偏好里启用的来源）。

        冷却中的来源跳过（不发请求、不写快照，结果里带 ``cooling_s``）；
        只有**全部**请求来源都在冷却时才抛 :class:`RadarCooldown`（路由翻成 429）。
        """
        prefs = self._prefs.load()
        wanted = [s for s in (list(sources) if sources else prefs["sources"]) if s in RADAR_SOURCES]
        if not wanted:
            raise BiliOpsException("请至少选择一个来源", "RADAR_NO_SOURCE")
        async with self._lock:  # 单飞：同一时刻只有一个刷新在决定「谁该抓」
            now = self._clock()
            # 进程重启后内存里没有冷却记录：用该来源最近一次快照时间补上，避免重启即可绕过 B站 10 分钟间隔。
            for s in wanted:
                if s not in self._last_refresh:
                    last = self._latest_snapshot(s)
                    if last is not None:
                        age = (datetime.now() - last["captured_at_dt"]).total_seconds()
                        self._last_refresh[s] = now - max(0.0, age)
            cooling: Dict[str, int] = {}
            due: List[str] = []
            for s in wanted:
                remaining = self._cooldown_for(s) - (now - self._last_refresh.get(s, -1e9))
                if remaining > 0:
                    cooling[s] = max(1, int(remaining))
                else:
                    due.append(s)
            if not due:
                raise RadarCooldown(sorted(cooling), max(cooling.values()))
            for s in due:
                self._last_refresh[s] = now
        results = await asyncio.gather(*(self._fetch_one(s) for s in due))
        for result in results:
            self._save_snapshot(result)
        self._prune_old()
        return self.latest(cooling=cooling)

    async def _fetch_one(self, source: str) -> Dict[str, Any]:
        base = {"source": source, "items": [], "status": "ok", "message": ""}
        try:
            if source == "bilibili":
                if self._bili_fetcher is None:
                    return dict(base, status="skipped", message="B站热搜通道未启用")
                items = parse_bilibili_keywords(await self._bili_fetcher())
            else:
                spec = EXTERNAL_SOURCES[source]
                # URL 写死且走 HTTPS 证书校验，放行代理 fake-ip（否则开 TUN 代理的用户所有站外源都会失败）。
                payload = await self._json_fetcher(
                    spec.url, allowed_hosts=spec.allowed_hosts, params=spec.params, headers=spec.headers,
                    allow_fake_ip=True,
                )
                items = spec.parse(payload)
            return dict(base, items=[item.to_dict() for item in items])
        except RequestBudgetExceeded as exc:
            return dict(base, status="skipped", message=f"请求额度或风控冷却中：{exc}"[:300])
        except (OutboundBlocked, OutboundFailed, SourceParseError) as exc:
            logger.warning("雷达来源 %s 抓取失败: %s", source, exc)
            return dict(base, status="failed", message=str(exc)[:300])
        except Exception as exc:  # noqa: BLE001 - 单来源失败只记入快照，不影响其它来源
            logger.warning("雷达来源 %s 异常: %s", source, exc, exc_info=True)
            return dict(base, status="failed", message=f"{type(exc).__name__}: {exc}"[:300])

    def _save_snapshot(self, result: Dict[str, Any]) -> None:
        db = self._session_factory()
        try:
            db.add(CreatorRadarSnapshot(
                snapshot_id=uuid.uuid4().hex,
                source=result["source"],
                status=result["status"],
                message=result["message"],
                items_json=result["items"],
                item_count=len(result["items"]),
            ))
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def _prune_old(self) -> None:
        """只保留近 7 天快照，避免表无限增长。"""
        cutoff = datetime.now() - timedelta(days=SNAPSHOT_RETENTION_DAYS)
        db = self._session_factory()
        try:
            db.query(CreatorRadarSnapshot).filter(CreatorRadarSnapshot.captured_at < cutoff).delete()
            db.commit()
        except Exception as exc:  # noqa: BLE001 - 清理失败不影响刷新结果
            db.rollback()
            logger.warning("清理过期雷达快照失败: %s", exc)
        finally:
            db.close()

    # ---------------------------------------------------------------- 借势角度
    async def suggest_angles(self, *, top_n: int = 10) -> Dict[str, Any]:
        """结合命中条目、各平台前 N 条与账号定位，生成 3–5 个借势角度。"""
        if self._llm_factory is None:
            raise BiliOpsException("未配置大模型", "LLM_NOT_CONFIGURED")
        state = self.latest()
        ok_sources = [s for s in state["sources"] if s["items"]]
        if not ok_sources:
            raise BiliOpsException("还没有可用的热榜数据，请先刷新", "RADAR_EMPTY")
        refs: Dict[str, Dict[str, Any]] = {}
        boards = []
        for snap in ok_sources:
            rows = []
            for item in snap["items"][:max(3, min(20, top_n))]:
                ref = f"{snap['source']}#{item['rank']}"
                refs[ref] = {"source": snap["source"], "rank": item["rank"], "title": item["title"],
                             "snapshot_id": snap["snapshot_id"]}
                rows.append({"ref": ref, "title": item["title"], "hot_value": item.get("hot_value")})
            boards.append({"platform": snap["source_label"], "items": rows})
        data = {
            "profile": self._prefs.load()["profile"],
            "keyword_hits": [
                {"keyword": h["keyword"], "group": h["group"],
                 "refs": [f"{x['source']}#{x['rank']}" for x in h["hits"][:5]]}
                for h in state["hits"]
            ],
            "boards": boards,
        }
        prompt = (
            "你是 B站内容运营顾问。基于 DATA_JSON 中的各平台热榜与账号定位，给出 3–5 个适合该账号的借势选题角度。"
            "只选与账号赛道能自然结合的热点；涉及灾难、伤亡、违法、未经证实的指控等敏感热点不要借势。"
            "严格输出 JSON 对象：{\"angles\":[{\"angle\":\"选题角度(40字内)\",\"why_now\":\"为什么现在做(60字内)\","
            "\"source_refs\":[\"weibo#3\"],\"format\":\"建议形式(如 知识解说/盘点/实测)\",\"risk\":\"风险或注意事项(40字内)\"}]}\n"
            f"DATA_JSON: {json.dumps(data, ensure_ascii=False)}"
        )
        client = self._llm_factory()
        result = await client.chat_completion(
            [{"role": "system", "content": INJECTION_GUARD}, {"role": "user", "content": prompt}],
            temperature=0.6, module="creator_radar",
        )
        from llm.client import extract_reply  # 延迟导入：只在真正调用 LLM 时需要

        reply = extract_reply(result)
        angles: List[Dict[str, Any]] = []
        try:
            parsed = extract_json_object(reply)
            for row in parsed.get("angles") or []:
                if not isinstance(row, dict) or not str(row.get("angle") or "").strip():
                    continue
                valid_refs = [r for r in clip_list(row.get("source_refs"), item_limit=20, max_items=5) if r in refs]
                angles.append({
                    "angle": clip_text(row.get("angle"), 80),
                    "why_now": clip_text(row.get("why_now"), 160),
                    "format": clip_text(row.get("format"), 40),
                    "risk": clip_text(row.get("risk"), 120),
                    "source_refs": valid_refs,
                    "sources": [refs[r] for r in valid_refs],
                })
        except (ValueError, TypeError) as exc:
            logger.warning("借势角度 JSON 解析失败: %s", exc)
        return {"angles": angles[:5], "raw": "" if angles else clip_text(reply, 2000),
                "token_used": usage_tokens(result)}
