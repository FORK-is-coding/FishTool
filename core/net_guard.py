"""出站请求防护：私网地址判定与受限的公开 JSON 读取。

只服务于「写死 URL、只读公开数据」的场景（如站外热榜），不接受用户传入的任意 URL：
- 协议固定 https，端口只允许缺省 / 443，不带 userinfo；
- 主机名必须在调用方声明的 ``allowed_hosts`` 里（精确或后缀匹配）；
- 请求前 DNS 解析，拒绝私网 / 环回 / link-local / 多播 / 保留 / 未指定地址；
- 不跟随重定向，3xx 视为失败；响应体有字节上限；不携带任何 Cookie。
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
from typing import Any, Dict, Iterable, Optional
from urllib.parse import urlsplit

import httpx

DEFAULT_MAX_BYTES = 2 * 1024 * 1024
DEFAULT_TIMEOUT_S = 10.0
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


class OutboundBlocked(Exception):
    """出站请求被安全策略拒绝（地址 / 协议 / 白名单 / 重定向 / 体积）。"""


class OutboundFailed(Exception):
    """出站请求失败（网络错误、HTTP 错误码、响应不是 JSON）。"""


def is_blocked_ip(ip_obj: "ipaddress.IPv4Address | ipaddress.IPv6Address") -> bool:
    """判断 IP 是否为私网、环回、链路本地、多播、保留或未指定地址（IPv4 映射地址按 IPv4 判断）。"""
    if ip_obj.version == 6 and ip_obj.ipv4_mapped is not None:
        return is_blocked_ip(ip_obj.ipv4_mapped)
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


#: 代理软件（Clash / Surge 等 TUN fake-ip 模式）分配的虚拟地址段；``ipaddress`` 视其为保留地址。
#: 只在调用方显式声明 ``allow_fake_ip=True``（目标 URL 写死、HTTPS 校验证书）时放行。
FAKE_IP_NETWORK = ipaddress.ip_network("198.18.0.0/15")


def is_ip_literal(hostname: str) -> bool:
    """主机名是否为 IP 字面量（含 IPv6 zone id 写法）。"""
    try:
        ipaddress.ip_address((hostname or "").split("%", 1)[0])
    except ValueError:
        return False
    return True


def host_allowed(hostname: str, allowed_hosts: Iterable[str]) -> bool:
    """主机名是否精确等于或以 ``.后缀`` 结尾于白名单中的某一项。"""
    host = (hostname or "").strip().lower().rstrip(".")
    if not host:
        return False
    return any(host == item or host.endswith("." + item) for item in (h.lower() for h in allowed_hosts))


async def assert_public_https_url(url: str, allowed_hosts: Iterable[str], *, allow_fake_ip: bool = False) -> str:
    """校验 URL 为白名单内、解析到公网地址的 https 地址；不通过时抛 :class:`OutboundBlocked`。

    ``allow_fake_ip=True`` 时放行代理 fake-ip 段（198.18.0.0/15），其它受限地址仍拒绝。
    """
    parts = urlsplit((url or "").strip())
    if parts.scheme.lower() != "https":
        raise OutboundBlocked("只允许 HTTPS 地址")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise OutboundBlocked("地址不能包含凭据")
    if parts.port not in (None, 443):
        raise OutboundBlocked("只允许默认 HTTPS 端口")
    hostname = (parts.hostname or "").strip().lower().rstrip(".")
    if not hostname or is_ip_literal(hostname):
        raise OutboundBlocked("不允许直接访问 IP 地址")
    if not host_allowed(hostname, allowed_hosts):
        raise OutboundBlocked(f"域名不在白名单内: {hostname}")
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise OutboundFailed(f"域名解析失败: {hostname}") from exc
    for info in infos:
        try:
            ip_obj = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        except ValueError:
            continue
        if allow_fake_ip and ip_obj.version == 4 and ip_obj in FAKE_IP_NETWORK:
            continue
        if is_blocked_ip(ip_obj):
            hint = "（若开了代理的 fake-ip 模式，请把该域名设为直连）" if ip_obj.version == 4 and ip_obj in FAKE_IP_NETWORK else ""
            raise OutboundBlocked(f"域名解析到受限地址: {hostname}{hint}")
    return url


async def fetch_public_json(
    url: str,
    *,
    allowed_hosts: Iterable[str],
    params: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    max_bytes: int = DEFAULT_MAX_BYTES,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    transport: Optional[httpx.AsyncBaseTransport] = None,
    allow_fake_ip: bool = False,
) -> Any:
    """读取一个公开 JSON 接口；所有安全约束见模块说明。

    Args:
        url: 写死在适配器里的 https 地址。
        allowed_hosts: 允许的主机名（精确或后缀）。
        params: 查询参数。
        headers: 额外请求头（不允许 Cookie / Authorization）。
        max_bytes: 响应体字节上限。
        timeout_s: 总超时。
        transport: 测试注入的 httpx 传输层。

    Raises:
        OutboundBlocked: 安全策略拒绝。
        OutboundFailed: 网络 / HTTP / 解析失败。
    """
    await assert_public_https_url(url, allowed_hosts, allow_fake_ip=allow_fake_ip)
    safe_headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json, text/plain, */*"}
    for key, value in (headers or {}).items():
        if key.lower() in ("cookie", "authorization", "proxy-authorization"):
            raise OutboundBlocked("不允许携带凭据请求头")
        safe_headers[key] = value
    try:
        async with httpx.AsyncClient(
            timeout=timeout_s, follow_redirects=False, transport=transport, trust_env=False,
        ) as client:
            async with client.stream("GET", url, params=params, headers=safe_headers) as resp:
                if 300 <= resp.status_code < 400:
                    raise OutboundBlocked(f"拒绝跟随重定向（HTTP {resp.status_code}）")
                if resp.status_code >= 400:
                    raise OutboundFailed(f"HTTP {resp.status_code}")
                declared = resp.headers.get("content-length")
                if declared and declared.isdigit() and int(declared) > max_bytes:
                    raise OutboundBlocked("响应体超过大小上限")
                chunks = []
                total = 0
                async for chunk in resp.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise OutboundBlocked("响应体超过大小上限")
                    chunks.append(chunk)
    except httpx.HTTPError as exc:
        raise OutboundFailed(f"网络请求失败: {type(exc).__name__}") from exc
    raw = b"".join(chunks)
    try:
        return json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise OutboundFailed("响应不是有效 JSON") from exc
