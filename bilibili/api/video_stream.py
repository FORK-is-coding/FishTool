"""
B站视频流、字幕与弹幕接口 Mixin。

提供视频详情、官方 CC 字幕、XML 弹幕密度与合规视频流下载能力：
- 元数据与 WBI 接口复用 ``BilibiliAPI.get()``（走 RateLimiter、CookiePool 与分域配额）；
- 字幕 JSON、弹幕 XML 与视频 CDN 流采用受限专用请求，绕过外层 ``code==0`` JSON 解包，
  强制执行 HTTPS、CDN 域名后缀白名单、DNS 私网/环回拦截、禁止重定向及不携带主站 Cookie。
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import aiohttp

from core.exceptions import BilibiliAPIError, InvalidResponseError, NetworkError
from core.logger import get_logger

logger = get_logger(__name__)

# B站合法静态/媒体 CDN 域名后缀白名单
_ALLOWED_CDN_SUFFIXES: Tuple[str, ...] = (
    "hdslb.com",
    "bilivideo.com",
    "bilivideo.cn",
    "biliapi.net",
    "szbdyd.com",
    "akamaized.net",
)

# 视频单文件流最大下载体积（400 MB），防止超大视频打爆本地磁盘
DEFAULT_MAX_VIDEO_BYTES = 400 * 1024 * 1024
# 字幕 JSON 最大体积（5 MB）
_MAX_SUBTITLE_BYTES = 5 * 1024 * 1024
# 弹幕 XML 解压后最大体积（20 MB），防压缩炸弹
_MAX_DANMAKU_BYTES = 20 * 1024 * 1024


def _is_blocked_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """判断 IP 是否为私网、环回、链路本地、未指定或保留地址。"""
    if ip_obj.version == 6 and ip_obj.ipv4_mapped is not None:
        return _is_blocked_ip(ip_obj.ipv4_mapped)
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def _is_ip_literal(hostname: str) -> bool:
    """主机名是否为 IPv4/IPv6 字面量（含 zone id 写法）。"""
    try:
        ipaddress.ip_address(hostname.split("%", 1)[0])
    except ValueError:
        return False
    return True


def is_allowed_cdn_host(hostname: str) -> bool:
    """主机名是否严格命中 B站媒体 CDN 后缀白名单。"""
    host = (hostname or "").strip().lower().rstrip(".")
    return any(host == suffix or host.endswith("." + suffix) for suffix in _ALLOWED_CDN_SUFFIXES)


async def _validate_bili_cdn_url(url: str) -> str:
    """严格校验 B站 CDN 下载 URL，防止 SSRF 与协议降级。

    要求：
    - 协议固定 ``https``（协议相对路径 ``//...`` 自动补全为 ``https://...``）
    - 不允许包含 userinfo（``@`` / username / password）
    - 端口仅允许缺省或 ``443``
    - 主机名必须严格匹配 ``_ALLOWED_CDN_SUFFIXES``
    - 若主机名为 IP 字面量直接拒绝；域名需经 DNS 解析且无私网/环回地址
    """
    raw = (url or "").strip()
    if raw.startswith("//"):
        raw = "https:" + raw
    parts = urlsplit(raw)
    if parts.scheme.lower() != "https":
        raise BilibiliAPIError("下载链接必须为 HTTPS 协议")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise BilibiliAPIError("下载链接不能包含凭据信息")
    if parts.port not in (None, 443):
        raise BilibiliAPIError("下载链接使用了非标准端口，已拒绝")

    hostname = (parts.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise BilibiliAPIError("下载链接缺少主机名")

    if _is_ip_literal(hostname):
        raise BilibiliAPIError("不允许直接请求 IP 地址作为媒体流源")

    if not is_allowed_cdn_host(hostname):
        raise BilibiliAPIError(f"下载域名不在 B站媒体白名单内: {hostname}")

    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise NetworkError(f"媒体域名解析失败 ({hostname}): {exc}") from exc

    for info in infos:
        addr_str = str(info[4][0]).split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(addr_str)
        except ValueError:
            continue
        if _is_blocked_ip(ip_obj):
            raise BilibiliAPIError(f"媒体域名解析到了受限内网地址，已拒绝: {hostname}")

    return raw


def _safe_parse_danmaku_xml(raw_bytes: bytes) -> List[Dict[str, Any]]:
    """安全解压并解析 B站 XML 弹幕，拒绝 DTD/实体扩展。"""
    data = raw_bytes
    # 探测 deflate (-15) / zlib / gzip，限制最大解压体积防止 zip bomb
    for wbits in (-zlib.MAX_WBITS, zlib.MAX_WBITS, 16 + zlib.MAX_WBITS):
        try:
            decompressor = zlib.decompressobj(wbits)
            chunk = decompressor.decompress(raw_bytes, _MAX_DANMAKU_BYTES + 1)
            if len(chunk) > _MAX_DANMAKU_BYTES:
                raise InvalidResponseError("弹幕数据超过最大安全限制")
            data = chunk
            break
        except zlib.error:
            continue

    text = data.decode("utf-8", errors="replace").lstrip()
    if "<!DOCTYPE" in text[:1024].upper() or "<!ENTITY" in text[:1024].upper():
        raise InvalidResponseError("弹幕 XML 包含不安全的 DTD/实体声明")

    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise InvalidResponseError(f"弹幕 XML 解析失败: {exc}") from exc

    items: List[Dict[str, Any]] = []
    for node in root.findall("d"):
        p_attr = node.attrib.get("p", "")
        parts = p_attr.split(",")
        try:
            time_sec = float(parts[0]) if parts and parts[0] else 0.0
        except ValueError:
            time_sec = 0.0
        content = (node.text or "").strip()
        if content:
            items.append({"time_s": round(max(0.0, time_sec), 2), "text": content[:200]})
    return items


class VideoStreamMixin:
    """视频详情、字幕、弹幕与视频流下载 Mixin（混入 BilibiliAPI）。"""

    def _cdn_headers(self) -> Dict[str, str]:
        """CDN 请求头：只带 UA 与 Referer，绝不带主站 Cookie。"""
        return {
            "User-Agent": self.headers.get("User-Agent", "Mozilla/5.0"),
            "Referer": "https://www.bilibili.com/",
        }

    async def get_video_view(self, bvid: str) -> Dict[str, Any]:
        """获取视频详情（含 aid、pages 分 P、stat 互动数据、duration 等）。"""
        data = await self.get(
            f"{self.BASE_URL}/x/web-interface/view",
            params={"bvid": bvid},
            need_sign=False,
            quota_category=self.quota_category or "flex",
        )
        return data if isinstance(data, dict) else {}

    async def get_video_subtitle_list(self, aid: int, cid: int) -> List[Dict[str, Any]]:
        """通过 /x/player/wbi/v2 获取字幕元数据列表；失败或无字幕时返回空列表。"""
        data = await self.get(
            f"{self.BASE_URL}/x/player/wbi/v2",
            params={"aid": int(aid), "cid": int(cid)},
            need_sign=True,
            quota_category=self.quota_category or "flex",
        )
        subtitle_block = data.get("subtitle") if isinstance(data, dict) else None
        subtitles = subtitle_block.get("subtitles") if isinstance(subtitle_block, dict) else None
        return list(subtitles) if isinstance(subtitles, list) else []

    async def fetch_subtitle_json(self, subtitle_url: str) -> List[Dict[str, Any]]:
        """安全下载 CC 字幕 JSON（跳过 code==0 解包，不发送主站 Cookie）。"""
        safe_url = await _validate_bili_cdn_url(subtitle_url)
        # 独立会话 + DummyCookieJar：主会话的默认头可能带主站 Cookie，CDN 请求一律不复用。
        timeout = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(timeout=timeout, cookie_jar=aiohttp.DummyCookieJar()) as cdn_session:
            async with cdn_session.get(safe_url, headers=self._cdn_headers(), allow_redirects=False) as resp:
                if 300 <= resp.status < 400:
                    raise BilibiliAPIError("字幕地址发生非预期重定向，已拒绝")
                if resp.status >= 400:
                    raise NetworkError(f"下载字幕失败: HTTP {resp.status}")
                raw = await resp.content.read(_MAX_SUBTITLE_BYTES + 1)
        if len(raw) > _MAX_SUBTITLE_BYTES:
            raise InvalidResponseError("字幕文件过大")
        try:
            payload = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError as exc:
            raise InvalidResponseError(f"字幕 JSON 解析失败: {exc}") from exc
        body = payload.get("body") if isinstance(payload, dict) else None
        if not isinstance(body, list):
            return []
        result: List[Dict[str, Any]] = []
        for item in body:
            if not isinstance(item, dict):
                continue
            content = str(item.get("content") or "").strip()
            if not content:
                continue
            result.append({
                "from_s": float(item.get("from") or 0.0),
                "to_s": float(item.get("to") or 0.0),
                "content": content,
            })
        return result

    async def get_video_danmaku(self, cid: int) -> List[Dict[str, Any]]:
        """拉取 /x/v1/dm/list.so 弹幕 XML（走限频与闸门，跳过 JSON 解包）。"""
        await self.init_session()
        url = f"{self.BASE_URL}/x/v1/dm/list.so"
        if self.rate_limiter is not None:
            await self.rate_limiter.acquire(endpoint=url)
        self._before_attempt(self.quota_category or "flex")
        # 弹幕接口属于主站 api.bilibili.com，沿用主会话（含登录态与指纹）。
        async with self.session.get(url, params={"oid": int(cid)}, allow_redirects=False) as resp:
            if resp.status != 200:
                raise NetworkError(f"拉取弹幕失败: HTTP {resp.status}")
            raw = await resp.content.read(_MAX_DANMAKU_BYTES + 1)
            if len(raw) > _MAX_DANMAKU_BYTES:
                raise InvalidResponseError("弹幕响应体超过大小限制")
        return _safe_parse_danmaku_xml(raw)

    async def get_video_playurl(self, bvid: str, cid: int, qn: int = 64) -> Dict[str, Any]:
        """获取视频播放地址（优先 fnval=1 单文件 MP4，回退 fnval=16 DASH 视频流）。"""
        # 优先尝试单文件 MP4（720P=64 / 480P=32 / 360P=16）
        data = await self.get(
            f"{self.BASE_URL}/x/player/wbi/playurl",
            params={"bvid": bvid, "cid": int(cid), "qn": int(qn), "fnval": 1, "platform": "html5"},
            need_sign=True,
            quota_category=self.quota_category or "flex",
        )
        if isinstance(data, dict) and data.get("durl"):
            durl = data["durl"]
            if isinstance(durl, list) and durl and durl[0].get("url"):
                return {
                    "kind": "mp4",
                    "quality": data.get("quality", qn),
                    "url": durl[0]["url"],
                    "backup_urls": durl[0].get("backup_url") or [],
                }

        # 回退 DASH，取最小可用视频流以节省流量与抽帧耗时
        dash_data = await self.get(
            f"{self.BASE_URL}/x/player/wbi/playurl",
            params={"bvid": bvid, "cid": int(cid), "qn": int(qn), "fnval": 16},
            need_sign=True,
            quota_category=self.quota_category or "flex",
        )
        dash = dash_data.get("dash") if isinstance(dash_data, dict) else None
        videos = dash.get("video") if isinstance(dash, dict) else None
        if isinstance(videos, list) and videos:
            # 优先选 480P/720P (id 32/64) 或最低够用码率
            sorted_videos = sorted(
                videos,
                key=lambda v: (0 if v.get("id") in (32, 64) else 1, int(v.get("bandwidth") or 0)),
            )
            chosen = sorted_videos[0]
            base_url = chosen.get("baseUrl") or chosen.get("base_url")
            if base_url:
                return {
                    "kind": "dash_video",
                    "quality": chosen.get("id"),
                    "url": base_url,
                    "backup_urls": chosen.get("backupUrl") or chosen.get("backup_url") or [],
                }
        raise BilibiliAPIError("未能从 playurl 获取可用视频流地址")

    async def download_stream_to_file(
        self,
        url: str,
        dest_path: Path,
        *,
        max_bytes: int = DEFAULT_MAX_VIDEO_BYTES,
        timeout_s: int = 180,
        progress_cb: Optional[Callable[[int, Optional[int]], None]] = None,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> int:
        """流式下载 CDN 视频流到本地文件，严格防 SSRF 且不发送主站 Cookie。"""
        current_url = await _validate_bili_cdn_url(url)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        headers = self._cdn_headers()
        timeout = aiohttp.ClientTimeout(total=timeout_s)
        async with aiohttp.ClientSession(timeout=timeout, cookie_jar=aiohttp.DummyCookieJar()) as dl_session:
            for _hop in range(4):
                async with dl_session.get(current_url, headers=headers, allow_redirects=False) as resp:
                    if 300 <= resp.status < 400:
                        loc = resp.headers.get("Location")
                        if not loc:
                            raise NetworkError("媒体流重定向缺少 Location")
                        current_url = await _validate_bili_cdn_url(loc)
                        continue
                    if resp.status >= 400:
                        raise NetworkError(f"下载视频流失败: HTTP {resp.status}")

                    total_header = resp.headers.get("Content-Length")
                    total_bytes = int(total_header) if total_header and total_header.isdigit() else None
                    if total_bytes is not None and total_bytes > max_bytes:
                        raise BilibiliAPIError(f"视频流体积 ({total_bytes} bytes) 超过上限 ({max_bytes} bytes)")

                    written = 0
                    with dest_path.open("wb") as fp:
                        async for chunk in resp.content.iter_chunked(65536):
                            if cancel_event is not None and cancel_event.is_set():
                                raise asyncio.CancelledError("任务已取消")
                            written += len(chunk)
                            if written > max_bytes:
                                raise BilibiliAPIError("视频流实际下载大小超过安全上限")
                            fp.write(chunk)
                            if progress_cb is not None:
                                progress_cb(written, total_bytes)
                    return written
            raise BilibiliAPIError("媒体流重定向次数过多，已中止")
