"""10 创作工作台路由：本机鉴权、总开关 404、未装配 503、参数边界与业务错误码翻译。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.exceptions import BiliOpsException, LLMNotConfiguredError, TokenLimitExceededError
from modules.creator_lab.brief import BriefConflict
from modules.creator_lab.radar import RadarCooldown
from web.local_guard import get_local_guard
from web.routers import creator_lab as router_module

KEY = "a" * 32


class _Prefs:
    def __init__(self):
        self.saved = []

    def load(self):
        return {"keywords": {"mine": [], "track": [], "competitor": []}, "sources": ["weibo"], "profile": {}}

    def save(self, patch):
        self.saved.append(patch)
        return self.load()


class _Radar:
    def __init__(self):
        self.error = None
        self.refreshed = []

    def latest(self):
        return {"sources": [], "hits": []}

    async def refresh(self, sources):
        if self.error:
            raise self.error
        self.refreshed.append(sources)
        return self.latest()

    async def suggest_angles(self, *, top_n):
        if self.error:
            raise self.error
        return {"angles": []}


class _Comparison:
    def __init__(self):
        self.created = []

    def list(self, *, limit):
        return []

    async def create(self, keys, *, title):
        self.created.append(keys)
        if keys[0] == "f" * 32:
            raise BiliOpsException("拆解任务不存在", "TASK_NOT_FOUND")
        return {"comparison_key": "c" * 32}

    def get(self, key):
        return {"comparison_key": key} if key == KEY else None

    def delete(self, key):
        return key == KEY


class _Brief:
    def __init__(self):
        self.calls = []

    def list(self, *, status, limit):
        return []

    async def generate(self, **kwargs):
        self.calls.append(kwargs)
        return {"brief_key": "b" * 32}

    def get(self, key):
        if key != KEY:
            return None
        return {"brief_key": key, "title": 'A/B:"x"', "report_markdown": "# brief\n"}

    def update(self, key, **kwargs):
        if kwargs["expected_revision"] == 99:
            raise BriefConflict()
        return {"brief_key": key} if key == KEY else None

    def delete(self, key):
        return key == KEY

    def save_to_topic_library(self, key):
        return {"topic_id": 1, "created": True} if key == KEY else None


@pytest.fixture()
def env(monkeypatch):
    services = {"prefs": _Prefs(), "radar": _Radar(), "comparison": _Comparison(), "brief": _Brief()}
    router_module.set_creator_lab_services(services)
    settings = {"creator_lab.enabled": True}
    monkeypatch.setattr(router_module, "runtime_config",
                        SimpleNamespace(get=lambda key, default=None: settings.get(key, default)))
    app = FastAPI()
    app.include_router(router_module.router, prefix="/api")
    client = TestClient(app, base_url="http://127.0.0.1")
    headers = {"X-Local-Token": get_local_guard().issue_token()}
    yield SimpleNamespace(client=client, headers=headers, settings=settings, **services)
    router_module.set_creator_lab_services(None)


def test_write_requires_token_and_reads_block_cross_site(env) -> None:
    assert env.client.post("/api/creator-lab/radar/refresh", json={}).status_code == 403
    assert env.radar.refreshed == []
    assert env.client.get("/api/creator-lab/radar", headers={"Origin": "https://evil.example"}).status_code == 403
    assert env.client.get("/api/creator-lab/radar").status_code == 200


def test_disabled_and_unassembled(env) -> None:
    env.settings["creator_lab.enabled"] = False
    assert env.client.get("/api/creator-lab/prefs").status_code == 404
    env.settings["creator_lab.enabled"] = True
    router_module.set_creator_lab_services(None)
    resp = env.client.get("/api/creator-lab/prefs")
    assert resp.status_code == 503 and resp.json()["detail"]["error_code"] == "creator_lab_unavailable"


def test_prefs_validation(env) -> None:
    ok = env.client.put("/api/creator-lab/prefs", headers=env.headers,
                        json={"keywords": {"mine": ["原神"]}, "profile": {"track": "游戏区"}})
    assert ok.status_code == 200 and env.prefs.saved[-1]["keywords"] == {"mine": ["原神"]}
    for bad in ({"keywords": {"evil": ["x"]}}, {"profile": {"password": "x"}}, {"unknown": 1}):
        assert env.client.put("/api/creator-lab/prefs", headers=env.headers, json=bad).status_code == 422


def test_refresh_sources_validated_and_cooldown_429(env) -> None:
    assert env.client.post("/api/creator-lab/radar/refresh", headers=env.headers,
                           json={"sources": ["https://evil.example"]}).status_code == 422
    env.radar.error = RadarCooldown(["weibo"], 42)
    resp = env.client.post("/api/creator-lab/radar/refresh", headers=env.headers, json={"sources": ["weibo"]})
    assert resp.status_code == 429
    assert resp.json()["detail"]["retry_after_s"] == 42


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (LLMNotConfiguredError(), 503, "llm_not_configured"),
        (TokenLimitExceededError.__new__(TokenLimitExceededError), 429, "token_limit"),
        (BiliOpsException("还没有可用的热榜数据", "RADAR_EMPTY"), 400, "radar_empty"),
    ],
)
def test_angles_error_translation(env, error, status, code) -> None:
    if isinstance(error, TokenLimitExceededError):
        BiliOpsException.__init__(error, "limit", "TOKEN_LIMIT")
    env.radar.error = error
    resp = env.client.post("/api/creator-lab/radar/angles", headers=env.headers, json={})
    assert resp.status_code == status and resp.json()["detail"]["error_code"] == code


def test_comparison_routes(env) -> None:
    assert env.client.post("/api/creator-lab/comparisons", headers=env.headers,
                           json={"task_keys": [KEY]}).status_code == 422
    assert env.client.post("/api/creator-lab/comparisons", headers=env.headers,
                           json={"task_keys": [KEY, "../etc/passwd"]}).status_code == 404
    assert env.client.post("/api/creator-lab/comparisons", headers=env.headers,
                           json={"task_keys": ["f" * 32, KEY]}).status_code == 404
    assert env.client.post("/api/creator-lab/comparisons", headers=env.headers,
                           json={"task_keys": [KEY, "b" * 32]}).status_code == 200
    assert env.client.get(f"/api/creator-lab/comparisons/{KEY}").status_code == 200
    assert env.client.get("/api/creator-lab/comparisons/" + "9" * 32).status_code == 404
    assert env.client.delete(f"/api/creator-lab/comparisons/{KEY}", headers=env.headers).status_code == 200


@pytest.mark.parametrize(
    "payload",
    [
        {"source_type": "radar", "source_ref": {"snapshot_id": "x", "rank": 1}},
        {"source_type": "radar", "source_ref": {"snapshot_id": KEY, "rank": True}},
        {"source_type": "video_task", "source_ref": {"task_key": "../../x"}},
        {"source_type": "comparison", "source_ref": {}},
    ],
)
def test_brief_source_ref_validation(env, payload) -> None:
    assert env.client.post("/api/creator-lab/briefs", headers=env.headers, json=payload).status_code == 400
    assert env.brief.calls == []


def test_brief_routes(env) -> None:
    resp = env.client.post("/api/creator-lab/briefs", headers=env.headers, json={
        "source_type": "radar", "source_ref": {"snapshot_id": KEY, "rank": 3, "evil": "x"}, "goal": "engagement",
    })
    assert resp.status_code == 200
    assert env.brief.calls[0]["source_ref"] == {"snapshot_id": KEY, "rank": 3}
    assert env.client.post("/api/creator-lab/briefs", headers=env.headers,
                           json={"source_type": "manual", "duration_s": 5}).status_code == 422
    assert env.client.put(f"/api/creator-lab/briefs/{KEY}", headers=env.headers,
                          json={"expected_revision": 99}).status_code == 409
    assert env.client.put(f"/api/creator-lab/briefs/{KEY}", headers=env.headers,
                          json={"expected_revision": 1, "status": "bogus"}).status_code == 422
    assert env.client.put(f"/api/creator-lab/briefs/{KEY}", headers=env.headers,
                          json={"expected_revision": "1"}).status_code == 422
    assert env.client.post(f"/api/creator-lab/briefs/{KEY}/topic", headers=env.headers).json()["data"]["topic_id"] == 1
    export = env.client.get(f"/api/creator-lab/briefs/{KEY}/export")
    assert export.status_code == 200 and export.text == "# brief\n"
    name = export.headers["content-disposition"].split("''", 1)[1]
    assert all(ch not in name for ch in '"<>/:')
    assert env.client.delete(f"/api/creator-lab/briefs/{KEY}", headers=env.headers).status_code == 200
    assert env.client.get("/api/creator-lab/briefs/" + "9" * 32).status_code == 404
