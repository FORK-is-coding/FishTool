"""09 视频拆解路由：本机鉴权、503 未装配、404 总开关、参数校验、帧读取路径安全、导出、视觉配置接口。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.exceptions import BiliOpsException
from web.local_guard import get_local_guard
from web.routers import video_analysis as router_module

TASK_KEY = "a" * 32
TASK = {
    "task_key": TASK_KEY, "bvid": "BV1xx411c7mD", "page_num": 1, "title": 'A/B:"测试"<视频>', "author": "UP",
    "status": "completed", "data_adequacy": "meta_only", "metadata": {"view": 10, "like_rate_pct": 1.0},
    "timeline": [{"time_label": "00:00.0 - 00:02.0", "shot_type": "真人", "visual_summary": "a|b",
                  "on_screen_text": "", "pacing_note": "", "hook_role": "钩子"}],
    "report_markdown": "## 报告\n[00:03] 钩子", "replication": {"core_formula": "反差", "script_skeleton": ["段落1"]},
    "frames": [],
}


class _FakeService:
    def __init__(self):
        self.created = []
        self.tasks = {TASK_KEY: dict(TASK)}

    def list_rules(self):
        return [{"rule_key": "bili_viral_replication", "name": "推荐", "is_system": True}]

    def create_rule(self, *, name, description, prompt_template):
        return {"rule_key": "custom_000000000001", "name": name, "is_system": False}

    def delete_rule(self, rule_key):
        if rule_key == "bili_viral_replication":
            raise BiliOpsException("系统预设规则不可删除")
        return rule_key == "custom_000000000001"

    def create_task(self, **kwargs):
        self.created.append(kwargs)
        return {"task_key": "b" * 32, "status": "queued"}

    def get_task(self, key):
        return self.tasks.get(key)

    def cancel_task(self, key):
        return key in self.tasks

    def list_history(self, *, keyword, limit, offset):
        return {"total": 1, "items": [{"task_key": TASK_KEY}]}

    def delete_task(self, key):
        return self.tasks.pop(key, None) is not None


@pytest.fixture()
def env(monkeypatch):
    svc = _FakeService()
    router_module.set_video_analysis_service(svc)
    settings = {"video_analysis.enabled": True}
    fake_config = SimpleNamespace(
        get=lambda key, default=None: settings.get(key, default),
        get_secret=lambda key, default=None: default,
    )
    monkeypatch.setattr(router_module, "runtime_config", fake_config)
    app = FastAPI()
    app.include_router(router_module.router, prefix="/api")
    client = TestClient(app, base_url="http://127.0.0.1")
    headers = {"X-Local-Token": get_local_guard().issue_token()}
    yield SimpleNamespace(client=client, svc=svc, headers=headers, settings=settings)
    router_module.set_video_analysis_service(None)


def test_write_requires_local_token(env) -> None:
    resp = env.client.post("/api/video-analysis/tasks", json={"url_or_bvid": "BV1xx411c7mD"})
    assert resp.status_code == 403
    assert env.svc.created == []


def test_cross_site_origin_blocked_for_reads(env) -> None:
    resp = env.client.get("/api/video-analysis/history", headers={"Origin": "https://evil.example"})
    assert resp.status_code == 403


def test_disabled_switch_returns_404(env) -> None:
    env.settings["video_analysis.enabled"] = False
    assert env.client.get("/api/video-analysis/capabilities").status_code == 404
    assert env.client.post("/api/video-analysis/tasks", json={"url_or_bvid": "BV1xx411c7mD"},
                           headers=env.headers).status_code == 404


def test_unassembled_service_returns_503(env) -> None:
    router_module.set_video_analysis_service(None)
    resp = env.client.get("/api/video-analysis/rules")
    assert resp.status_code == 503
    assert resp.json()["detail"]["error_code"] == "video_analysis_unavailable"


def test_capabilities_never_leak_keys(env, monkeypatch) -> None:
    monkeypatch.setattr(router_module, "find_ffmpeg_executable", lambda: None)
    data = env.client.get("/api/video-analysis/capabilities").json()["data"]
    assert data["ffmpeg_available"] is False
    assert "key" not in " ".join(k for k in data if k != "limits").lower().replace("vision_model", "")


def test_create_task_extracts_bvid_from_link(env) -> None:
    resp = env.client.post(
        "/api/video-analysis/tasks",
        json={"url_or_bvid": "看看这个 https://www.bilibili.com/video/BV1xx411c7mD?p=2", "page_num": 2},
        headers=env.headers,
    )
    assert resp.status_code == 200
    assert env.svc.created[0]["url_or_bvid"] == "BV1xx411c7mD"
    assert env.svc.created[0]["page_num"] == 2


@pytest.mark.parametrize(
    "payload",
    [
        {"url_or_bvid": "https://b23.tv/abc123"},
        {"url_or_bvid": "http://169.254.169.254/latest"},
        {"url_or_bvid": "BV1xx411c7mD", "rule_key": "../../etc"},
    ],
)
def test_create_task_rejects_bad_input(env, payload) -> None:
    resp = env.client.post("/api/video-analysis/tasks", json=payload, headers=env.headers)
    assert resp.status_code == 400
    assert env.svc.created == []


@pytest.mark.parametrize(
    "payload",
    [
        {"url_or_bvid": "BV1xx411c7mD", "fps": 5},
        {"url_or_bvid": "BV1xx411c7mD", "max_duration_s": 3600},
        {"url_or_bvid": "BV1xx411c7mD", "unknown": 1},
    ],
)
def test_create_task_validates_limits(env, payload) -> None:
    assert env.client.post("/api/video-analysis/tasks", json=payload, headers=env.headers).status_code == 422


def test_task_key_format_checked(env) -> None:
    assert env.client.get("/api/video-analysis/tasks/..%2F..%2Fetc").status_code == 404
    assert env.client.get("/api/video-analysis/tasks/" + "z" * 32).status_code == 404
    assert env.client.get(f"/api/video-analysis/tasks/{TASK_KEY}").json()["data"]["bvid"] == "BV1xx411c7mD"


def test_frame_route_rejects_traversal(env) -> None:
    for name in ("..%2F..%2Fconfig%2F.secrets", "frame_1.jpg", "board_000001.png"):
        assert env.client.get(f"/api/video-analysis/frames/{TASK_KEY}/{name}").status_code == 404


def test_frame_route_serves_jpeg_with_nosniff(env, monkeypatch, tmp_path) -> None:
    frame = tmp_path / "frame_000001.jpg"
    frame.write_bytes(b"\xff\xd8\xff\xd9")
    monkeypatch.setattr(router_module, "resolve_frame_file", lambda key, name: frame)
    resp = env.client.get(f"/api/video-analysis/frames/{TASK_KEY}/frame_000001.jpg")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/jpeg"
    assert resp.headers["x-content-type-options"] == "nosniff"


def test_system_rule_delete_conflict(env) -> None:
    assert env.client.delete("/api/video-analysis/rules/bili_viral_replication", headers=env.headers).status_code == 409
    assert env.client.delete("/api/video-analysis/rules/custom_000000000001", headers=env.headers).status_code == 200
    assert env.client.delete("/api/video-analysis/rules/custom_ffffffffffff", headers=env.headers).status_code == 404


def test_export_markdown_sanitizes_filename(env) -> None:
    resp = env.client.get(f"/api/video-analysis/history/{TASK_KEY}/export")
    assert resp.status_code == 200
    disposition = resp.headers["content-disposition"]
    assert disposition.startswith("attachment; filename*=UTF-8''")
    for bad in ('"', "<", ">", "/", ":"):
        assert bad not in disposition.split("''", 1)[1]
    body = resp.text
    assert "## 报告" in body and "母题公式" in body
    # 表格单元格里的竖线被替换，避免打乱 Markdown 表格列
    assert "| a/b |" in body and "a|b" not in body


def test_delete_history(env) -> None:
    assert env.client.delete(f"/api/video-analysis/history/{TASK_KEY}", headers=env.headers).status_code == 200
    assert env.client.delete(f"/api/video-analysis/history/{TASK_KEY}", headers=env.headers).status_code == 404


# ---------------------------------------------------------------------------
# /api/config/llm/vision 与脱敏
# ---------------------------------------------------------------------------
class _MemConfig:
    plain: dict = {}
    secrets: dict = {}

    def __init__(self, *a, **k):
        pass

    def get(self, key, default=None):
        node = type(self).plain
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def set(self, key, value):
        parts = key.split(".")
        node = type(self).plain
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value

    def get_secret(self, key, default=None):
        return type(self).secrets.get(key, default)

    def save_secret(self, key, value):
        type(self).secrets[key] = value

    def save_config(self):
        return None

    @property
    def all(self):
        return dict(type(self).plain)


@pytest.fixture()
def config_client(monkeypatch):
    import sys

    from web.routers import config as config_module

    _MemConfig.plain = {"llm": {"api_base": "https://main.example/v1", "model": "m"}}
    _MemConfig.secrets = {"llm_api_key": "sk-main-0000000000000", "llm_vision_api_key": "sk-vision-1111111111"}
    monkeypatch.setattr(config_module, "ConfigManager", _MemConfig)

    async def _no_dns(base_url):
        return None

    monkeypatch.setattr(config_module, "_reject_blocked_resolution", _no_dns)
    monkeypatch.setattr(sys.modules["core.config"], "config", SimpleNamespace(reload=lambda: None))
    app = FastAPI()
    app.include_router(config_module.router, prefix="/api/config")
    return TestClient(app)


def test_vision_key_is_masked_in_config_responses(config_client) -> None:
    for url in ("/api/config/", "/api/config/llm"):
        text = config_client.get(url).text
        assert "sk-vision-1111111111" not in text and "sk-main-0000000000000" not in text
    llm = config_client.get("/api/config/llm").json()["config"]
    assert llm["vision_api_key_masked"].startswith("sk-visio") and "***" in llm["vision_api_key_masked"]


def test_vision_base_change_requires_key(config_client) -> None:
    resp = config_client.post("/api/config/llm/vision", json={"base_url": "https://vision.example/v1"})
    assert resp.status_code == 400
    assert _MemConfig.plain["llm"].get("vision_api_base") is None


def test_vision_config_saves_base_with_key_and_clears(config_client) -> None:
    resp = config_client.post("/api/config/llm/vision",
                              json={"model": "vl", "base_url": "https://vision.example/v1", "api_key": "sk-new-2222222222"})
    assert resp.status_code == 200
    assert _MemConfig.plain["llm"]["vision_api_base"] == "https://vision.example/v1"
    assert _MemConfig.secrets["llm_vision_api_key"] == "sk-new-2222222222"
    # 回到复用主端点时清空独立密钥
    assert config_client.post("/api/config/llm/vision", json={"base_url": ""}).status_code == 200
    assert _MemConfig.plain["llm"]["vision_api_base"] == ""
    assert _MemConfig.secrets["llm_vision_api_key"] == ""


@pytest.mark.parametrize("base", ["file:///etc/passwd", "http://169.254.169.254/v1", "https://u:p@x.example/v1"])
def test_vision_config_rejects_unsafe_base(config_client, base) -> None:
    resp = config_client.post("/api/config/llm/vision", json={"base_url": base, "api_key": "sk-x-3333333333"})
    assert resp.status_code == 400


@pytest.mark.parametrize("key", ["llm.vision_api_base", "llm.vision_api_key", "video_analysis.ffmpeg_path"])
def test_protected_keys_cannot_be_put(config_client, key) -> None:
    resp = config_client.put("/api/config/", json={"key": key, "value": "x"})
    assert resp.status_code == 400
