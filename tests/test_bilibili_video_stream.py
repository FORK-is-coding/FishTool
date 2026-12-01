"""视频流 / 字幕 / 弹幕：CDN 白名单、SSRF 拦截、弹幕安全解析、CDN 请求不带主站 Cookie。"""
from __future__ import annotations

import asyncio
import socket
import zlib

import pytest

from bilibili.api import video_stream
from bilibili.api.video_stream import (
    VideoStreamMixin,
    _safe_parse_danmaku_xml,
    _validate_bili_cdn_url,
    is_allowed_cdn_host,
)
from core.exceptions import BilibiliAPIError, InvalidResponseError


def _run(coro):
    return asyncio.run(coro)


def _fake_resolver(monkeypatch, addresses):
    async def _getaddrinfo(self, host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (addr, port)) for addr in addresses]

    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", _getaddrinfo)


@pytest.mark.parametrize(
    "host",
    ["upos-sz-mirrorcos.bilivideo.com", "i0.hdslb.com", "hdslb.com", "cn-gdfs.bilivideo.cn", "aisubtitle.hdslb.com."],
)
def test_allowed_cdn_hosts(host) -> None:
    assert is_allowed_cdn_host(host)


@pytest.mark.parametrize(
    "host",
    ["evilhdslb.com", "hdslb.com.evil.test", "bilibili.com.attacker.io", "127.0.0.1", "", "localhost"],
)
def test_rejected_cdn_hosts(host) -> None:
    assert not is_allowed_cdn_host(host)


@pytest.mark.parametrize(
    "url",
    [
        "http://i0.hdslb.com/a.json",               # 非 HTTPS
        "https://user:pw@i0.hdslb.com/a.json",      # userinfo
        "https://i0.hdslb.com:8443/a.json",         # 非标准端口
        "https://127.0.0.1/a.json",                 # IP 字面量
        "https://[::1]/a.json",
        "https://evil.example.com/a.json",          # 白名单外
        "file:///etc/passwd",
        "https:///nohost",
    ],
)
def test_validate_rejects_unsafe_urls(monkeypatch, url) -> None:
    _fake_resolver(monkeypatch, ["93.184.216.34"])
    with pytest.raises(BilibiliAPIError):
        _run(_validate_bili_cdn_url(url))


@pytest.mark.parametrize("addr", ["127.0.0.1", "10.0.0.8", "192.168.1.2", "169.254.169.254", "0.0.0.0"])
def test_validate_rejects_private_resolution(monkeypatch, addr) -> None:
    _fake_resolver(monkeypatch, [addr])
    with pytest.raises(BilibiliAPIError):
        _run(_validate_bili_cdn_url("https://upos.bilivideo.com/x.mp4"))


def test_validate_accepts_public_cdn_and_protocol_relative(monkeypatch) -> None:
    _fake_resolver(monkeypatch, ["101.89.125.10"])
    assert _run(_validate_bili_cdn_url("//i0.hdslb.com/bfs/subtitle/x.json")).startswith("https://i0.hdslb.com/")


def test_danmaku_parse_raw_deflate() -> None:
    xml = '<?xml version="1.0"?><i><d p="1.5,1,25,16777215">前方高能</d><d p="bad">x</d><d p="3,1">  </d></i>'
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    raw = compressor.compress(xml.encode("utf-8")) + compressor.flush()
    items = _safe_parse_danmaku_xml(raw)
    assert items == [{"time_s": 1.5, "text": "前方高能"}, {"time_s": 0.0, "text": "x"}]


def test_danmaku_parse_plain_xml() -> None:
    items = _safe_parse_danmaku_xml('<i><d p="12.25,1">哈哈</d></i>'.encode("utf-8"))
    assert items == [{"time_s": 12.25, "text": "哈哈"}]


def test_danmaku_rejects_dtd_entities() -> None:
    xml = '<?xml version="1.0"?><!DOCTYPE i [<!ENTITY a "aaaa">]><i><d p="1">&a;</d></i>'
    with pytest.raises(InvalidResponseError):
        _safe_parse_danmaku_xml(xml.encode("utf-8"))


def test_danmaku_rejects_decompression_bomb(monkeypatch) -> None:
    monkeypatch.setattr(video_stream, "_MAX_DANMAKU_BYTES", 1024)
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    raw = compressor.compress(b"<i>" + b"a" * 10000 + b"</i>") + compressor.flush()
    with pytest.raises(InvalidResponseError):
        _safe_parse_danmaku_xml(raw)


class _FakeResp:
    def __init__(self, status=200, body=b"", headers=None):
        self.status = status
        self._body = body
        self.headers = headers or {}
        self.content = self

    async def read(self, n=-1):
        return self._body

    async def iter_chunked(self, size):
        for i in range(0, len(self._body), size):
            yield self._body[i:i + size]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _RecordingSession:
    """记录 ClientSession 构造参数与每次 GET 的请求头。"""

    instances: list = []

    def __init__(self, *args, **kwargs):
        self.kwargs = kwargs
        self.calls = []
        self.responses = list(type(self).queue)
        type(self).instances.append(self)

    queue: list = []

    def get(self, url, headers=None, allow_redirects=True, **kwargs):
        self.calls.append({"url": url, "headers": dict(headers or {}), "allow_redirects": allow_redirects})
        return self.responses.pop(0)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Api(VideoStreamMixin):
    def __init__(self):
        self.headers = {"User-Agent": "UA", "Cookie": "SESSDATA=secret; bili_jct=csrf"}


@pytest.fixture()
def recording(monkeypatch):
    _RecordingSession.instances = []
    _RecordingSession.queue = []
    monkeypatch.setattr(video_stream.aiohttp, "ClientSession", _RecordingSession)
    _fake_resolver(monkeypatch, ["101.89.125.10"])
    return _RecordingSession


def test_subtitle_fetch_sends_no_main_cookie(recording) -> None:
    recording.queue = [_FakeResp(200, '{"body":[{"from":1,"to":2.5,"content":"你好"},{"content":""}]}'.encode())]
    result = _run(_Api().fetch_subtitle_json("https://aisubtitle.hdslb.com/bfs/subtitle/a.json"))
    assert result == [{"from_s": 1.0, "to_s": 2.5, "content": "你好"}]
    session = recording.instances[0]
    call = session.calls[0]
    assert "Cookie" not in call["headers"]
    assert call["allow_redirects"] is False
    assert isinstance(session.kwargs.get("cookie_jar"), video_stream.aiohttp.DummyCookieJar)


def test_subtitle_redirect_is_rejected(recording) -> None:
    recording.queue = [_FakeResp(302, b"", {"Location": "https://evil.example.com/"})]
    with pytest.raises(BilibiliAPIError):
        _run(_Api().fetch_subtitle_json("https://aisubtitle.hdslb.com/bfs/subtitle/a.json"))


def test_download_follows_only_whitelisted_redirects(recording, tmp_path) -> None:
    recording.queue = [
        _FakeResp(302, b"", {"Location": "https://upos-2.bilivideo.com/v.mp4"}),
        _FakeResp(200, b"x" * 1000, {"Content-Length": "1000"}),
    ]
    dest = tmp_path / "v.mp4"
    written = _run(_Api().download_stream_to_file("https://upos-1.bilivideo.com/v.mp4", dest))
    assert written == 1000 and dest.read_bytes() == b"x" * 1000
    calls = recording.instances[0].calls
    assert [c["url"] for c in calls] == ["https://upos-1.bilivideo.com/v.mp4", "https://upos-2.bilivideo.com/v.mp4"]
    assert all("Cookie" not in c["headers"] and c["allow_redirects"] is False for c in calls)


def test_download_rejects_redirect_outside_whitelist(recording, tmp_path) -> None:
    recording.queue = [_FakeResp(302, b"", {"Location": "https://169.254.169.254/latest"})]
    with pytest.raises(BilibiliAPIError):
        _run(_Api().download_stream_to_file("https://upos-1.bilivideo.com/v.mp4", tmp_path / "v.mp4"))


def test_download_enforces_byte_limit(recording, tmp_path) -> None:
    recording.queue = [_FakeResp(200, b"x" * 5000)]
    with pytest.raises(BilibiliAPIError):
        _run(_Api().download_stream_to_file("https://upos-1.bilivideo.com/v.mp4", tmp_path / "v.mp4", max_bytes=1000))


def test_download_rejects_declared_oversize(recording, tmp_path) -> None:
    recording.queue = [_FakeResp(200, b"", {"Content-Length": "999999"})]
    with pytest.raises(BilibiliAPIError):
        _run(_Api().download_stream_to_file("https://upos-1.bilivideo.com/v.mp4", tmp_path / "v.mp4", max_bytes=1000))
