"""02 评论监控 · 预警处理闭环业务测试。"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import sqlite3

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import inspect

from core.database import CommentAlert, DatabaseManager, Video, get_session
from core.exceptions import LLMError, LLMNotConfiguredError
from modules.comment import CommentMonitor, alerts_service
from web import main as web_main
from web.local_guard import get_local_guard


def _headers() -> dict[str, str]:
    return {"Host": "127.0.0.1", "X-Local-Token": get_local_guard().issue_token()}


def test_legacy_alert_table_migration_backfills_once(tmp_path):
    """旧库 comment_alerts 补列时应按 is_handled 回填 status/last_triggered_at，重复启动不覆盖新状态。"""
    db_path = tmp_path / "legacy_alerts.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE videos (id INTEGER PRIMARY KEY, bvid VARCHAR(20) NOT NULL)")
        conn.execute(
            "CREATE TABLE comment_alerts ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, video_id INTEGER NOT NULL, "
            "alert_type VARCHAR(50), alert_level VARCHAR(20), trigger_value FLOAT, "
            "threshold FLOAT, message TEXT, details JSON, is_read BOOLEAN, "
            "is_handled BOOLEAN, created_at DATETIME)"
        )
        conn.execute("INSERT INTO videos (id, bvid) VALUES (1, 'BV1legacy')")
        conn.execute(
            "INSERT INTO comment_alerts (video_id, alert_type, alert_level, message, is_read, is_handled, created_at) "
            "VALUES (1, 'negative_surge', 'medium', 'm1', 0, 0, '2026-11-01 10:00:00'), "
            "       (1, 'risk_keywords', 'high', 'm2', 1, 1, '2026-11-02 10:00:00')"
        )
        conn.commit()
    finally:
        conn.close()

    mgr = DatabaseManager(str(db_path))
    cols = {c["name"] for c in inspect(mgr.engine).get_columns("comment_alerts")}
    assert {"status", "hit_count", "last_triggered_at", "note", "llm_review", "handled_at"} <= cols

    s = mgr.get_session()
    try:
        rows = s.query(CommentAlert).order_by(CommentAlert.id.asc()).all()
        assert [r.status for r in rows] == ["new", "confirmed"]
        assert all(r.last_triggered_at is not None for r in rows)
        rows[1].status = "new"
        s.commit()
    finally:
        s.close()

    # 二次建表不应把人为改回 new 的行再改回 confirmed
    mgr.create_tables()
    s2 = mgr.get_session()
    try:
        assert s2.query(CommentAlert).filter_by(id=2).first().status == "new"
    finally:
        s2.close()


def test_dedupe_window_merges_and_escalates_push():
    """窗口期内同视频同类未处理预警应合并并累加 hit_count；仅升级为 high 时再次推送。"""
    pushed = []

    async def on_alert(payload):
        pushed.append(payload)

    monitor = CommentMonitor(api=object(), llm_client=None, alert_callback=on_alert)
    monitor.alert_dedupe_window_hours = 6

    first = {
        "type": "negative_surge",
        "level": "medium",
        "message": "负面评论占比过高: 35.0%",
        "data": {"negative_ratio": 0.35, "threshold": 0.3},
        "evidence": {"samples": [{"rpid": 1, "content": "卡顿", "ctime": "2026-12-01T10:00:00"}]},
    }
    second_same = {
        "type": "negative_surge",
        "level": "medium",
        "message": "负面评论占比过高: 40.0%",
        "data": {"negative_ratio": 0.4, "threshold": 0.3},
        "evidence": {"samples": [{"rpid": 2, "content": "掉帧", "ctime": "2026-12-01T10:05:00"}]},
    }
    third_high = {
        "type": "negative_surge",
        "level": "high",
        "message": "负面评论占比过高: 55.0%",
        "data": {"negative_ratio": 0.55, "threshold": 0.3},
        "evidence": {"samples": [{"rpid": 3, "content": "闪退", "ctime": "2026-12-01T10:10:00"}]},
    }

    asyncio.run(monitor._save_monitoring_record("BV1merge", [], [first]))
    assert len(pushed) == 1 and pushed[0]["id"] is not None and "评论预警" in pushed[0]["title"]

    asyncio.run(monitor._save_monitoring_record("BV1merge", [], [second_same]))
    assert len(pushed) == 1  # 同级合并静默

    asyncio.run(monitor._save_monitoring_record("BV1merge", [], [third_high]))
    assert len(pushed) == 2 and pushed[1]["level"] == "high"

    overview = alerts_service.get_alerts_overview()
    assert overview["counts"]["total"] == 1
    item = overview["items"][0]
    assert item["hit_count"] == 3
    assert item["level"] == "high"
    assert [s["rpid"] for s in item["details"]["samples"]] == [3, 2, 1]


def test_resident_baseline_records_zeros_and_triggers_surge():
    """常驻基线应记录 0 评论轮次，满足样本与均值门槛后才触发突增。"""
    for count in (0, 6, 6):
        alert = alerts_service.record_and_check_resident_surge("BV1base", count, multiplier=2.0)
        assert alert is None

    # 前三次均值 (0+6+6)/3 = 4.0，本次 10 > 4.0 * 2.0 触发突增
    surge = alerts_service.record_and_check_resident_surge("BV1base", 10, multiplier=2.0)
    assert surge is not None and surge["type"] == "comment_surge"
    assert surge["data"]["avg_count"] == 4.0


def test_noise_filter_only_suppresses_alerts_not_dashboard_counts():
    """降噪规则应只抑制预警触发，不篡改看板统计的原始评论数。"""
    monitor = CommentMonitor(api=object(), llm_client=None)
    monitor.noise_rules = ["玩梗词"]

    raw = [
        {"rpid": 1, "uname": "u1", "content": "垃圾玩梗词真差劲", "ctime": datetime.now(), "like": 1},
        {"rpid": 2, "uname": "u2", "content": "非常好支持", "ctime": datetime.now(), "like": 2},
    ]

    async def fake_collect(bvid, strategy="normal"):
        return list(raw)

    monitor.collector.collect_video_comments = fake_collect
    res = asyncio.run(monitor.monitor_video("BV1noise"))
    assert res["collected_count"] == 2
    assert res["noise_filtered_count"] == 1
    assert res["alerts"] == []


def test_alert_closure_endpoints_and_ai_review(monkeypatch):
    """覆盖路由鉴权、状态流转、一键加降噪并忽略、清理及按需 AI 复核。"""
    s = get_session()
    try:
        v = Video(bvid="BV1ops", title="测试视频")
        s.add(v)
        s.flush()
        a = CommentAlert(
            video_id=v.id,
            alert_type="negative_surge",
            alert_level="medium",
            trigger_value=0.42,
            threshold=0.3,
            message="负面评论占比过高: 42.0%",
            details={"samples": [{"rpid": 9, "uname": "路人甲", "content": "更新后一直掉帧", "like": 5}]},
            status="new",
            hit_count=1,
        )
        s.add(a)
        s.commit()
        alert_id = a.id
    finally:
        s.close()

    with TestClient(web_main.app) as client:
        # 写接口未带 token 应返回 403
        assert client.patch(f"/api/comment/alerts/{alert_id}", json={"status": "watch"}).status_code == 403

        headers = _headers()
        # 规则保存与读取
        r_rules = client.put(
            "/api/comment/alert-rules",
            headers=headers,
            json={"custom_keywords": ["闪退", "回档"], "dedupe_window_hours": 8},
        )
        assert r_rules.status_code == 200
        assert r_rules.json()["data"]["custom_keywords"] == ["闪退", "回档"]

        # 状态流转到 watch + 备注
        r_patch = client.patch(
            f"/api/comment/alerts/{alert_id}",
            headers=headers,
            json={"status": "watch", "note": "先观察半小时"},
        )
        assert r_patch.status_code == 200
        assert r_patch.json()["data"]["status"] == "watch"
        assert r_patch.json()["data"]["is_handled"] is False

        # 一键加降噪并忽略
        r_noise = client.post(
            f"/api/comment/alerts/{alert_id}/noise",
            headers=headers,
            json={"keywords": ["掉帧"]},
        )
        assert r_noise.status_code == 200
        assert r_noise.json()["data"]["alert"]["status"] == "ignored"
        assert r_noise.json()["data"]["alert"]["is_handled"] is True
        assert "掉帧" in r_noise.json()["data"]["rules"]["noise_rules"]

        # AI 复核：未配置模型时返回 503
        monkeypatch.setattr(
            alerts_service,
            "get_llm_client",
            lambda: (_ for _ in ()).throw(LLMNotConfiguredError("未配置")),
        )
        assert client.post(f"/api/comment/alerts/{alert_id}/review", headers=headers).status_code == 503

        # AI 复核：正常返回 JSON，且发给模型的载荷不含评论人昵称
        sent_messages = []

        class _FakeLLM:
            model = "deepseek-chat"

            async def chat_completion(self, messages, **kwargs):
                sent_messages.extend(messages)
                return {
                    "choices": [
                        {
                            "message": {
                                "content": (
                                    '{"is_incident": true, "nature": "集中吐槽", "severity": "medium", '
                                    '"summary": "玩家反馈更新后掉帧", "suggested_action": "置顶说明优化进展", '
                                    '"rationale": "样本指向版本更新后的性能退化"}'
                                )
                            },
                            "finish_reason": "stop",
                        }
                    ]
                }

        monkeypatch.setattr(alerts_service, "get_llm_client", lambda: _FakeLLM())
        r_rev = client.post(f"/api/comment/alerts/{alert_id}/review", headers=headers)
        assert r_rev.status_code == 200
        review = r_rev.json()["data"]["llm_review"]
        assert review["is_incident"] is True and review["nature"] == "集中吐槽"
        assert "路人甲" not in str(sent_messages)

        # AI 复核：模型返回残缺字段时返回 502 且不覆盖已有复核结果
        class _BadLLM:
            model = "deepseek-chat"

            async def chat_completion(self, messages, **kwargs):
                return {"choices": [{"message": {"content": '{"is_incident": "yes"}'}, "finish_reason": "stop"}]}

        monkeypatch.setattr(alerts_service, "get_llm_client", lambda: _BadLLM())
        assert client.post(f"/api/comment/alerts/{alert_id}/review", headers=headers).status_code == 502

        # 清理已忽略预警
        r_clear = client.post("/api/comment/alerts/clear", headers=headers, json={"scope": "ignored"})
        assert r_clear.status_code == 200 and r_clear.json()["data"]["deleted"] == 1
