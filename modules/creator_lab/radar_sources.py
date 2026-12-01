"""站外热点雷达的来源适配器。

每个适配器写死 URL，用户不能传入地址；解析函数是纯函数，
只认识各平台当前公开接口的字段，字段缺失或结构变化时抛 :class:`SourceParseError`，
由上层把该来源标成「失败」，而不是当作「没有热点」。外链一律由服务端按关键词构造，不用上游返回的 url。

热度值保留平台原始语义（微博为搜索热度、抖音为热度值等），不做跨平台换算；缺失为 ``None``。
这些接口是平台网页端公开展示的榜单，非官方开放 API，随时可能变更或限流；
只做用户手动刷新 + 缓存，不做高频轮询。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote

import httpx

from .common import clip_text

MAX_ITEMS_PER_SOURCE = 100
#: 单个榜单响应体上限（热榜通常几十 KB）。
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


class SourceParseError(ValueError):
    """来源响应结构不符合预期。"""


class SourceFetchError(Exception):
    """来源请求失败：网络错误、非 200 状态码（含重定向）、响应过大或不是 JSON。"""


async def fetch_public_json(
    url: str,
    *,
    params: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    max_bytes: int = MAX_RESPONSE_BYTES,
    timeout_s: float = 10.0,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> Any:
    """匿名读取一个公开 JSON 榜单（不带 Cookie、不跟随重定向、响应体有上限）。"""
    request_headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json, text/plain, */*",
                       **(headers or {})}
    chunks: List[bytes] = []
    try:
        async with httpx.AsyncClient(timeout=timeout_s, transport=transport) as client:
            async with client.stream("GET", url, params=params, headers=request_headers) as resp:
                if resp.status_code != 200:
                    raise SourceFetchError(f"HTTP {resp.status_code}")
                total = 0
                async for chunk in resp.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise SourceFetchError("响应体超过大小上限")
                    chunks.append(chunk)
    except httpx.HTTPError as exc:
        raise SourceFetchError(f"网络请求失败: {type(exc).__name__}") from exc
    try:
        return json.loads(b"".join(chunks).decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise SourceFetchError("响应不是有效 JSON") from exc


@dataclass(frozen=True)
class RadarItem:
    rank: int
    title: str
    hot_value: Optional[int]
    url: str
    label: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"rank": self.rank, "title": self.title, "hot_value": self.hot_value,
                "url": self.url, "label": self.label}


@dataclass(frozen=True)
class SourceSpec:
    name: str
    label: str
    url: str
    params: Optional[Dict[str, Any]]
    headers: Optional[Dict[str, str]]
    parse: Callable[[Any], List[RadarItem]]


def _to_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip().replace(",", "")
    # 知乎形如「1234 万热度」
    multiplier = 1
    if "万" in text:
        multiplier = 10000
    digits = "".join(ch for ch in text if ch.isdigit() or ch == ".")
    if not digits:
        return None
    try:
        return int(float(digits) * multiplier)
    except ValueError:
        return None


def _finish(rows: List[Tuple[str, Optional[int], str, str]]) -> List[RadarItem]:
    items: List[RadarItem] = []
    for title, hot, url, label in rows:
        clean = clip_text(title, 120)
        if not clean:
            continue
        items.append(RadarItem(rank=len(items) + 1, title=clean, hot_value=hot,
                               url=url, label=clip_text(label, 20)))
        if len(items) >= MAX_ITEMS_PER_SOURCE:
            break
    return items


def parse_weibo(payload: Any) -> List[RadarItem]:
    if isinstance(payload, dict) and payload.get("ok") not in (None, 1, True):
        raise SourceParseError("微博热搜拒绝了匿名请求（可能需要登录或触发访客验证）")
    data = payload.get("data") if isinstance(payload, dict) else None
    rows = data.get("realtime") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise SourceParseError("微博热搜结构变化：缺少 data.realtime")
    out = []
    for row in rows:
        if not isinstance(row, dict) or row.get("is_ad"):
            continue
        word = row.get("word") or row.get("note")
        if not word:
            continue
        url = "https://s.weibo.com/weibo?q=" + quote("#" + str(word) + "#")
        out.append((word, _to_int(row.get("num")), url, row.get("label_name") or ""))
    return _finish(out)


def parse_baidu(payload: Any) -> List[RadarItem]:
    data = payload.get("data") if isinstance(payload, dict) else None
    cards = data.get("cards") if isinstance(data, dict) else None
    if not isinstance(cards, list) or not cards or not isinstance(cards[0], dict):
        raise SourceParseError("百度热搜结构变化：缺少 data.cards")
    content = cards[0].get("content")
    # 部分版本 content 外再包一层 [{content:[...]}]
    if isinstance(content, list) and content and isinstance(content[0], dict) and isinstance(content[0].get("content"), list):
        content = content[0]["content"]
    if not isinstance(content, list):
        raise SourceParseError("百度热搜结构变化：缺少 content")
    out = []
    for row in content:
        if not isinstance(row, dict):
            continue
        word = row.get("word") or row.get("query")
        # 外链一律由服务端按关键词构造，不信任上游返回的 url 字段。
        url = "https://www.baidu.com/s?wd=" + quote(str(word or ""))
        out.append((word, _to_int(row.get("hotScore")), url, row.get("hotTag") or ""))
    return _finish(out)


def parse_zhihu(payload: Any) -> List[RadarItem]:
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise SourceParseError("知乎热榜结构变化：缺少 data")
    out = []
    for row in rows:
        target = row.get("target") if isinstance(row, dict) else None
        if not isinstance(target, dict):
            continue
        title = target.get("title") or (target.get("title_area") or {}).get("text")
        qid = str(target.get("id") or "")
        # target.url 是 api.zhihu.com 的接口地址；只按纯数字问题 ID 构造站内链接，其它情况不给链接。
        url = f"https://www.zhihu.com/question/{qid}" if qid.isdigit() else ""
        out.append((title, _to_int(row.get("detail_text")), url, ""))
    return _finish(out)


def parse_douyin(payload: Any) -> List[RadarItem]:
    rows = payload.get("word_list") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise SourceParseError("抖音热榜结构变化：缺少 word_list")
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        word = row.get("word")
        url = "https://www.douyin.com/search/" + quote(str(word or ""))
        out.append((word, _to_int(row.get("hot_value")), url, ""))
    return _finish(out)


def parse_bilibili_keywords(items: Any) -> List[RadarItem]:
    """B站热搜由主程序注入的 fetcher 提供（复用 06 发现通道与配额），这里只做归一。"""
    if not isinstance(items, list):
        raise SourceParseError("B站热搜返回格式错误")
    out = []
    for row in items:
        data = row.to_dict() if hasattr(row, "to_dict") else row
        if not isinstance(data, dict):
            continue
        word = data.get("keyword") or data.get("title")
        url = "https://search.bilibili.com/all?keyword=" + quote(str(word or ""))
        out.append((word, _to_int(data.get("heat_score")), url, ""))
    return _finish(out)


EXTERNAL_SOURCES: Dict[str, SourceSpec] = {
    "weibo": SourceSpec(
        name="weibo", label="微博热搜",
        url="https://weibo.com/ajax/side/hotSearch", params=None,
        headers={"Referer": "https://weibo.com/"}, parse=parse_weibo,
    ),
    "baidu": SourceSpec(
        name="baidu", label="百度热搜",
        url="https://top.baidu.com/api/board", params={"platform": "wise", "tab": "realtime"},
        headers=None, parse=parse_baidu,
    ),
    "zhihu": SourceSpec(
        name="zhihu", label="知乎热榜",
        url="https://api.zhihu.com/topstory/hot-lists/total", params={"limit": 50},
        headers=None, parse=parse_zhihu,
    ),
    "douyin": SourceSpec(
        name="douyin", label="抖音热榜",
        url="https://www.iesdouyin.com/web/api/v2/hotsearch/billboard/word/", params=None,
        headers=None, parse=parse_douyin,
    ),
}

SOURCE_LABELS: Dict[str, str] = {"bilibili": "B站热搜", **{k: v.label for k, v in EXTERNAL_SOURCES.items()}}
