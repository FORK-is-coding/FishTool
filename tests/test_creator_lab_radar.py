"""站外热点雷达：出站防护、来源解析、关键词字面量匹配、冷却、快照落库与来源状态。"""
from __future__ import annotations

import asyncio
import json
import socket

import httpx
import pytest

from core import net_guard
from core.database import CreatorRadarSnapshot, DatabaseManager
from core.net_guard import OutboundBlocked, OutboundFailed, fetch_public_json
from core.request_budget import RequestBudgetExceeded
from modules.creator_lab import radar_sources
from modules.creator_lab.prefs import PreferenceStore, normalize_prefs
from modules.creator_lab.radar import RadarCooldown, RadarService, match_keywords


def _run(coro):
    return asyncio.run(coro)


def _resolve_to(monkeypatch, addr):
    async def _getaddrinfo(self, host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (addr, port))]

    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", _getaddrinfo)


# ---------------------------------------------------------------------------
# core.net_guard
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "url",
    ["http://weibo.com/a", "https://u:p@weibo.com/a", "https://weibo.com:8443/a", "https://1.2.3.4/a",
     "https://evil.example/a", "https://weibo.com.evil.example/a"],
)
def test_guard_rejects_unsafe_urls(monkeypatch, url) -> None:
    _resolve_to(monkeypatch, "93.184.216.34")
    with pytest.raises(OutboundBlocked):
        _run(net_guard.assert_public_https_url(url, ["weibo.com"]))


@pytest.mark.parametrize("addr", ["127.0.0.1", "10.1.2.3", "172.16.0.1", "169.254.169.254", "::1"])
def test_guard_rejects_private_resolution(monkeypatch, addr) -> None:
    _resolve_to(monkeypatch, addr)
    with pytest.raises(OutboundBlocked):
        _run(net_guard.assert_public_https_url("https://weibo.com/ajax", ["weibo.com"]))


def _transport(handler):
    return httpx.MockTransport(handler)


def test_fetch_public_json_ok_and_no_cookie(monkeypatch) -> None:
    _resolve_to(monkeypatch, "93.184.216.34")
    seen = {}

    def handler(request):
        seen["headers"] = dict(request.headers)
        return httpx.Response(200, json={"ok": 1})

    assert _run(fetch_public_json("https://weibo.com/x", allowed_hosts=["weibo.com"],
                                  transport=_transport(handler))) == {"ok": 1}
    assert "cookie" not in seen["headers"]


def test_fetch_public_json_rejects_redirect_and_size(monkeypatch) -> None:
    _resolve_to(monkeypatch, "93.184.216.34")
    redirect = _transport(lambda r: httpx.Response(302, headers={"Location": "https://127.0.0.1/"}))
    with pytest.raises(OutboundBlocked):
        _run(fetch_public_json("https://weibo.com/x", allowed_hosts=["weibo.com"], transport=redirect))
    big = _transport(lambda r: httpx.Response(200, content=b"x" * 5000))
    with pytest.raises(OutboundBlocked):
        _run(fetch_public_json("https://weibo.com/x", allowed_hosts=["weibo.com"], transport=big, max_bytes=1000))


def test_fetch_public_json_errors(monkeypatch) -> None:
    _resolve_to(monkeypatch, "93.184.216.34")
    with pytest.raises(OutboundFailed):
        _run(fetch_public_json("https://weibo.com/x", allowed_hosts=["weibo.com"],
                               transport=_transport(lambda r: httpx.Response(503))))
    with pytest.raises(OutboundFailed):
        _run(fetch_public_json("https://weibo.com/x", allowed_hosts=["weibo.com"],
                               transport=_transport(lambda r: httpx.Response(200, content=b"<html>"))))
    with pytest.raises(OutboundBlocked):
        _run(fetch_public_json("https://weibo.com/x", allowed_hosts=["weibo.com"], headers={"Cookie": "a=b"},
                               transport=_transport(lambda r: httpx.Response(200, json={}))))


# ---------------------------------------------------------------------------
# 来源解析
# ---------------------------------------------------------------------------
def test_parse_weibo_skips_ads_and_builds_search_url() -> None:
    payload = {"data": {"realtime": [
        {"word": "新游公测", "num": 123456, "label_name": "热"},
        {"word": "广告", "num": 1, "is_ad": 1},
        {"note": "第二条", "num": "999"},
    ]}}
    items = radar_sources.parse_weibo(payload)
    assert [i.title for i in items] == ["新游公测", "第二条"]
    assert [i.rank for i in items] == [1, 2]
    assert items[0].hot_value == 123456 and items[1].hot_value == 999
    assert items[0].url.startswith("https://s.weibo.com/weibo?q=")


def test_parse_baidu_nested_content() -> None:
    payload = {"data": {"cards": [{"content": [{"content": [
        {"word": "话题A", "hotScore": "4983021", "url": "https://www.baidu.com/s?wd=A"},
        {"query": "话题B", "hotScore": None, "url": "javascript:alert(1)"},
    ]}]}]}}
    items = radar_sources.parse_baidu(payload)
    assert [i.title for i in items] == ["话题A", "话题B"]
    assert items[1].hot_value is None
    # 外链由服务端按关键词构造，上游返回的 javascript: 链接被忽略
    assert items[1].url.startswith("https://www.baidu.com/s?wd=") and "javascript" not in items[1].url


def test_weibo_anonymous_rejection_is_parse_error() -> None:
    with pytest.raises(radar_sources.SourceParseError):
        radar_sources.parse_weibo({"ok": -100, "url": "https://passport.weibo.com/visitor"})


def test_zhihu_non_numeric_id_gets_no_link() -> None:
    items = radar_sources.parse_zhihu({"data": [{"target": {"title": "t", "id": "../evil"}}]})
    assert items[0].url == ""


def test_parse_zhihu_and_douyin() -> None:
    zhihu = {"data": [{"target": {"title": "问题一", "id": 123}, "detail_text": "1234 万热度"}]}
    items = radar_sources.parse_zhihu(zhihu)
    assert items[0].url == "https://www.zhihu.com/question/123" and items[0].hot_value == 12340000
    douyin = {"word_list": [{"word": "挑战赛", "hot_value": 8888}]}
    assert radar_sources.parse_douyin(douyin)[0].hot_value == 8888


@pytest.mark.parametrize("parser", [radar_sources.parse_weibo, radar_sources.parse_baidu,
                                    radar_sources.parse_zhihu, radar_sources.parse_douyin])
def test_parsers_raise_on_structure_change(parser) -> None:
    with pytest.raises(radar_sources.SourceParseError):
        parser({"unexpected": True})


def test_parse_items_are_capped_and_titles_clipped() -> None:
    payload = {"word_list": [{"word": "x" * 300, "hot_value": i} for i in range(150)]}
    items = radar_sources.parse_douyin(payload)
    assert len(items) == radar_sources.MAX_ITEMS_PER_SOURCE
    assert len(items[0].title) == 120


# ---------------------------------------------------------------------------
# 偏好与关键词
# ---------------------------------------------------------------------------
def test_normalize_prefs_cleans_input() -> None:
    prefs = normalize_prefs({
        "keywords": {"mine": "原神, 原神，崩铁\n" + ",".join(f"k{i}" for i in range(80)), "competitor": ["A" * 50]},
        "sources": ["weibo", "unknown", "bilibili"],
        "profile": {"name": "N" * 100, "evil": "x"},
    })
    assert prefs["keywords"]["mine"][:2] == ["原神", "崩铁"]
    assert len(prefs["keywords"]["mine"]) == 50
    assert prefs["keywords"]["competitor"] == ["A" * 30]
    assert prefs["sources"] == ["bilibili", "weibo"]
    assert len(prefs["profile"]["name"]) == 60 and "evil" not in prefs["profile"]


def test_keyword_match_is_literal_and_case_insensitive() -> None:
    snaps = [{"source": "weibo", "items": [
        {"rank": 2, "title": "学 C++ 的第一天", "url": ""},
        {"rank": 1, "title": "Cxx 不是 C++", "url": ""},
        {"rank": 3, "title": "abc", "url": ""},
    ]}]
    hits = match_keywords(snaps, {"mine": ["c++"], "track": ["."], "competitor": []})
    assert len(hits) == 1
    assert hits[0]["keyword"] == "c++" and [h["rank"] for h in hits[0]["hits"]] == [1, 2]


# ---------------------------------------------------------------------------
# 服务：刷新 / 冷却 / 来源状态
# ---------------------------------------------------------------------------
@pytest.fixture()
def db(tmp_path):
    return DatabaseManager(str(tmp_path / "radar.db"))


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _service(db, *, json_fetcher, bili_fetcher=None, clock=None, llm=None):
    return RadarService(session_factory=db.get_session, json_fetcher=json_fetcher, bili_fetcher=bili_fetcher,
                        clock=clock or _Clock(), llm_factory=(lambda: llm) if llm else None)


async def _ok_fetcher(url, **kwargs):
    if "weibo" in url:
        return {"data": {"realtime": [{"word": "我的游戏上热搜", "num": 10}]}}
    if "baidu" in url:
        raise OutboundFailed("HTTP 403")
    if "zhihu" in url:
        return {"oops": 1}
    return {"word_list": [{"word": "抖音热点", "hot_value": 5}]}


def test_refresh_records_per_source_status(db) -> None:
    async def bili():
        return [{"keyword": "B站热词", "heat_score": 77}]

    svc = _service(db, json_fetcher=_ok_fetcher, bili_fetcher=bili)
    PreferenceStore(db.get_session).save({"keywords": {"mine": ["我的游戏"]}})
    state = _run(svc.refresh())
    by_source = {s["source"]: s for s in state["sources"]}
    # 默认来源不含抖音（旧版公开接口不稳定，需手动开启）
    assert set(by_source) == {"bilibili", "weibo", "baidu", "zhihu"}
    assert by_source["bilibili"]["status"] == "ok" and by_source["bilibili"]["items"][0]["hot_value"] == 77
    assert by_source["weibo"]["status"] == "ok" and by_source["weibo"]["fresh"] is True
    assert by_source["baidu"]["status"] == "failed" and "403" in by_source["baidu"]["message"]
    assert by_source["baidu"]["items"] == [] and by_source["baidu"]["stale"] is False
    assert by_source["zhihu"]["status"] == "failed"
    assert state["hits"][0]["keyword"] == "我的游戏" and state["hits"][0]["hits"][0]["source"] == "weibo"
    session = db.get_session()
    try:
        assert session.query(CreatorRadarSnapshot).count() == 4
    finally:
        session.close()


def test_failed_attempt_keeps_last_good_board(db) -> None:
    """配额耗尽 / 抓取失败不覆盖上一次成功的榜单，且标记 stale。"""
    clock = _Clock()
    calls = {"n": 0}

    async def flaky(url, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"data": {"realtime": [{"word": "旧热点", "num": 1}]}}
        raise OutboundFailed("HTTP 500")

    svc = _service(db, json_fetcher=flaky, clock=clock)
    _run(svc.refresh(["weibo"]))
    clock.now += 61
    state = _run(svc.refresh(["weibo"]))
    weibo = state["sources"][0]
    assert weibo["status"] == "failed" and "500" in weibo["message"]
    assert weibo["items"][0]["title"] == "旧热点" and weibo["stale"] is True


def test_fake_ip_resolution_allowed_only_when_declared(monkeypatch) -> None:
    _resolve_to(monkeypatch, "198.18.0.5")
    with pytest.raises(OutboundBlocked) as info:
        _run(net_guard.assert_public_https_url("https://weibo.com/x", ["weibo.com"]))
    assert "fake-ip" in str(info.value)
    assert _run(net_guard.assert_public_https_url("https://weibo.com/x", ["weibo.com"], allow_fake_ip=True))


def test_bilibili_skipped_without_fetcher_and_on_budget(db, tmp_path) -> None:
    svc = _service(db, json_fetcher=_ok_fetcher)
    state = _run(svc.refresh(["bilibili"]))
    assert state["sources"][0]["status"] == "skipped"

    async def exhausted():
        raise RequestBudgetExceeded("quota")

    # 另起一个库：同库里刚写过 B站快照，会按 10 分钟间隔被正确拦下
    db2 = DatabaseManager(str(tmp_path / "radar2.db"))
    svc2 = _service(db2, json_fetcher=_ok_fetcher, bili_fetcher=exhausted)
    state2 = _run(svc2.refresh(["bilibili"]))
    assert state2["sources"][0]["status"] == "skipped" and "额度" in state2["sources"][0]["message"]


def test_refresh_cooldown(db) -> None:
    clock = _Clock()
    PreferenceStore(db.get_session).save({"sources": ["weibo", "douyin"]})
    svc = _service(db, json_fetcher=_ok_fetcher, clock=clock)
    _run(svc.refresh(["weibo"]))
    # 只有部分来源在冷却：照常刷新其余来源，冷却来源不发请求、不写快照
    state = _run(svc.refresh(["weibo", "douyin"]))
    by_source = {s["source"]: s for s in state["sources"]}
    assert by_source["weibo"]["cooling_s"] >= 1 and by_source["douyin"]["status"] == "ok"
    # 全部来源都在冷却：抛 RadarCooldown（路由 429）
    with pytest.raises(RadarCooldown) as info:
        _run(svc.refresh(["weibo", "douyin"]))
    assert info.value.sources == ["douyin", "weibo"] and info.value.retry_after_s >= 1
    clock.now += 61
    _run(svc.refresh(["weibo"]))


def test_bilibili_min_interval_protects_discovery_quota(db) -> None:
    clock = _Clock()
    calls = {"n": 0}

    async def bili():
        calls["n"] += 1
        return [{"keyword": "x", "heat_score": 1}]

    svc = _service(db, json_fetcher=_ok_fetcher, bili_fetcher=bili, clock=clock)
    _run(svc.refresh(["bilibili"]))
    clock.now += 120  # 普通来源早已过冷却，B站仍在 10 分钟间隔内
    with pytest.raises(RadarCooldown):
        _run(svc.refresh(["bilibili"]))
    clock.now += 600
    _run(svc.refresh(["bilibili"]))
    assert calls["n"] == 2
    # 「重启」（新实例、内存冷却清空）后仍按最近快照时间判断间隔
    restarted = _service(db, json_fetcher=_ok_fetcher, bili_fetcher=bili, clock=_Clock())
    with pytest.raises(RadarCooldown):
        _run(restarted.refresh(["bilibili"]))
    assert calls["n"] == 2


def test_get_item_for_brief_source(db) -> None:
    svc = _service(db, json_fetcher=_ok_fetcher)
    state = _run(svc.refresh(["weibo"]))
    snap = state["sources"][0]
    item = svc.get_item(snap["snapshot_id"], 1)
    assert item["title"] == "我的游戏上热搜" and item["source_label"] == "微博热搜"
    assert svc.get_item(snap["snapshot_id"], 99) is None
    assert svc.get_item("nope", 1) is None


class _FakeLLM:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    async def chat_completion(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        return {"choices": [{"message": {"content": self.reply}, "finish_reason": "stop"}], "usage": {"total_tokens": 42}}


def test_suggest_angles_filters_unknown_refs(db) -> None:
    reply = json.dumps({"angles": [
        {"angle": "借势新游热搜做实测", "why_now": "今天上榜", "source_refs": ["weibo#1", "fake#9"], "risk": "核实信息"},
        {"angle": ""},
    ]}, ensure_ascii=False)
    llm = _FakeLLM(reply)
    svc = _service(db, json_fetcher=_ok_fetcher, llm=llm)
    _run(svc.refresh(["weibo"]))
    out = _run(svc.suggest_angles())
    assert len(out["angles"]) == 1
    assert out["angles"][0]["source_refs"] == ["weibo#1"]
    assert out["token_used"] == 42
    messages, kwargs = llm.calls[0]
    assert messages[0]["role"] == "system" and "DATA_JSON:" in messages[1]["content"]
    assert kwargs["module"] == "creator_radar"
