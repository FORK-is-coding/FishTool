"""视频流 / 字幕 / 弹幕：CDN 白名单、弹幕解压与体积上限、CDN 请求不带主站 Cookie。"""
from __future__ import annotations

import asyncio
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


@pytest.mark.parametrize("host", ["upos-sz-mirrorcos.bilivideo.com", "i0.hdslb.com", "aisubtitle.hdslb.com."])
def test_allowed_cdn_hosts(host) -> None:
    assert is_allowed_cdn_host(host)


@pytest.mark.parametrize("host", ["evilhdslb.com", "hdslb.com.evil.test", "127.0.0.1", ""])
def test_rejected_cdn_hosts(host) -> None:
    assert not is_allowed_cdn_host(host)


@pytest.mark.parametrize("url", ["http://i0.hdslb.com/a.json", "https://evil.example.com/a.json", "file:///etc/passwd"])
def test_validate_rejects_non_https_or_foreign_host(url) -> None:
    with pytest.raises(BilibiliAPIError):
        _validate_bili_cdn_url(url)


def test_validate_completes_protocol_relative_url() -> None:
    assert _validate_bili_cdn_url("//i0.hdslb.com/bfs/subtitle/x.json").startswith("https://i0.hdslb.com/")


def test_danmaku_parse_raw_deflate() -> None:
    xml = '<?xml version="1.0"?><i><d p="1.5,1,25,16777215">前方高能</d><d p="bad">x</d><d p="3,1">  </d></i>'
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    raw = compressor.compress(xml.encode("utf-8")) + compressor.flush()
    items = _safe_parse_danmaku_xml(raw)
    assert items == [{"time_s": 1.5, "text": "前方高能"}, {"time_s": 0.0, "text": "x"}]


def test_danmaku_parse_plain_xml() -> None:
    items = _safe_parse_danmaku_xml('<i><d p="12.25,1">哈哈</d></i>'.encode("utf-8"))
    assert items == [{"time_s": 12.25, "text": "哈哈"}]


def test_danmaku_rejects_decompression_bomb(monkeypatch) -> None:
    monkeypatch.setattr(video_stream, "_MAX_DANMAKU_BYTES", 1024)
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    raw = compressor.compress(b"<i>" + b"a" * 10000 + b"</i>") + compressor.flush()
    with pytest.raises(InvalidResponseError):
        _safe_parse_danmaku_xml(raw)


class _FakeResp:
    """模拟分块到达的响应：``read(n)`` 只给第一块（与 aiohttp 行为一致），``iter_chunked`` 给全部。"""

    def __init__(self, status=200, body=b"", headers=None, chunk=None):
        self.status = status
        self._body = body
        self._chunk = chunk
        self.headers = headers or {}
        self.content = self

    async def read(self, n=-1):
        return self._body[: self._chunk] if self._chunk else self._body

    async def iter_chunked(self, size):
        step = min(size, self._chunk or size)
        for i in range(0, len(self._body), step):
            yield self._body[i:i + step]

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


def test_subtitle_body_arriving_in_chunks_is_read_fully(recording) -> None:
    body = ('{"body":[' + ",".join('{"from":%d,"to":%d,"content":"第%d句"}' % (i, i + 1, i) for i in range(200)) + "]}").encode()
    recording.queue = [_FakeResp(200, body, chunk=512)]
    result = _run(_Api().fetch_subtitle_json("https://aisubtitle.hdslb.com/bfs/subtitle/a.json"))
    assert len(result) == 200


def test_danmaku_body_arriving_in_chunks_is_read_fully() -> None:
    """实网弹幕接口分块返回，只读第一块会截断 XML（unclosed token）。"""
    xml = "<i>" + "".join('<d p="%d,1">弹幕%d</d>' % (i, i) for i in range(300)) + "</i>"
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    raw = compressor.compress(xml.encode("utf-8")) + compressor.flush()

    class _Session:
        def get(self, url, params=None, allow_redirects=True):
            return _FakeResp(200, raw, chunk=256)

    api = _Api()
    api.BASE_URL = "https://api.bilibili.com"
    api.rate_limiter = None
    api.quota_category = None
    api.session = _Session()

    async def _noop(*args, **kwargs):
        return None

    api.init_session = _noop
    api._before_attempt = lambda category: None
    assert len(_run(api.get_video_danmaku(1))) == 300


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
    recording.queue = [_FakeResp(302, b"", {"Location": "https://evil.example.com/v.mp4"})]
    with pytest.raises(BilibiliAPIError):
        _run(_Api().download_stream_to_file("https://upos-1.bilivideo.com/v.mp4", tmp_path / "v.mp4"))


def test_download_enforces_byte_limit(recording, tmp_path) -> None:
    recording.queue = [_FakeResp(200, b"x" * 5000)]
    with pytest.raises(BilibiliAPIError):
        _run(_Api().download_stream_to_file("https://upos-1.bilivideo.com/v.mp4", tmp_path / "v.mp4", max_bytes=1000))
