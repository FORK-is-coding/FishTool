"""02 评论监控 · 评论关键词检索、CSV 导出与脱敏 AI 归纳报告测试。"""
from __future__ import annotations

from datetime import datetime

from fastapi.testclient import TestClient

from core.database import Comment, Video, get_session
from core.exceptions import LLMNotConfiguredError
from modules.comment import search as search_service
from web import main as web_main
from web.local_guard import get_local_guard


def _headers() -> dict[str, str]:
    return {"Host": "127.0.0.1", "X-Local-Token": get_local_guard().issue_token()}


def _seed_comments() -> None:
    s = get_session()
    try:
        v1 = Video(bvid="BV1searchA", title="测试视频A")
        v2 = Video(bvid="BV1searchB", title="测试视频B")
        s.add_all([v1, v2])
        s.flush()
        rows = [
            Comment(
                rpid="10001",
                video_id=v1.id,
                uid=11,
                uname="玩家甲",
                content="更新之后严重 frame drop，太差太垃圾了 100% 掉帧",
                ctime=datetime(2026, 11, 20, 12, 0, 0),
                like=30,
                reply_count=2,
                sentiment="neutral",
                sentiment_score=None,
            ),
            Comment(
                rpid="10002",
                video_id=v1.id,
                uid=12,
                uname="玩家乙",
                content="frame drop 确实有，不过整体还行，广告抽奖勿扰",
                ctime=datetime(2026, 11, 21, 15, 0, 0),
                like=10,
                reply_count=0,
                sentiment="neutral",
                sentiment_score=None,
            ),
            Comment(
                rpid="non-digit-id",
                video_id=v2.id,
                uid=13,
                uname="玩家丙",
                content="=SUM(1,2) 涉嫌抄袭和洗稿，要求下架",
                ctime=None,
                like=50,
                reply_count=5,
                sentiment="neutral",
                sentiment_score=None,
            ),
        ]
        s.add_all(rows)
        s.commit()
    finally:
        s.close()


def test_search_filters_wildcards_sentiment_and_null_ctime():
    """检索应支持含空格短语、排除词、LIKE 通配符字面量转义、实时词典情感及空时间排序。"""
    _seed_comments()

    # 英文短语（含空格）+ 排除词
    res = search_service.search_comments(keywords="frame drop", exclude_keywords="广告抽奖")
    assert res["total"] == 1
    item = res["items"][0]
    assert item["rpid"] == "10001"
    assert item["sentiment"] == "negative"  # sentiment_score 为 NULL 时按词典实时补算
    assert item["url"] == "https://www.bilibili.com/video/BV1searchA#reply10001"

    # LIKE 元字符 100% 只匹配真含 "100%" 的那条，不把 % 当通配符
    pct_res = search_service.search_comments(keywords="100%")
    assert pct_res["total"] == 1 and pct_res["items"][0]["rpid"] == "10001"

    # all 模式：同时包含 "frame drop" 与 "100%"
    all_res = search_service.search_comments(keywords="frame drop, 100%", match_mode="all")
    assert all_res["total"] == 1

    # 情感筛选 risk + 非数字 rpid 不拼跳转链接 + ctime 为 None 在无日期过滤时保留
    risk_res = search_service.search_comments(sentiment="risk")
    assert risk_res["total"] == 1
    assert risk_res["items"][0]["rpid"] == "non-digit-id"
    assert risk_res["items"][0]["url"] is None
    assert risk_res["summary"]["data_adequacy"] == "limited"

    # 传日期范围时排除 ctime IS NULL
    dated = search_service.search_comments(start_date="2026-11-20", end_date="2026-11-20")
    assert dated["total"] == 1 and dated["items"][0]["rpid"] == "10001"


def test_search_routes_csv_export_and_desensitized_report(monkeypatch):
    """覆盖路由参数校验、CSV 公式注入防护、无命中 400 门禁与 AI 报告脱敏。"""
    _seed_comments()

    with TestClient(web_main.app) as client:
        # 视频下拉列表
        vids = client.get("/api/comment/videos", headers={"Host": "127.0.0.1"}).json()["data"]["videos"]
        assert {v["bvid"] for v in vids} == {"BV1searchA", "BV1searchB"}

        # 非法日期范围返回 400
        bad = client.get(
            "/api/comment/search",
            params={"start_date": "2026-11-25", "end_date": "2026-11-20"},
            headers={"Host": "127.0.0.1"},
        )
        assert bad.status_code == 400

        # CSV 导出带 UTF-8 BOM 且对 =SUM 前置单引号防公式注入
        csv_resp = client.get("/api/comment/search/export", headers={"Host": "127.0.0.1"})
        assert csv_resp.status_code == 200
        assert csv_resp.headers["X-Export-Truncated"] == "false"
        assert csv_resp.text.startswith("\ufeff")
        assert "'=SUM(1,2)" in csv_resp.text

        # 报告写接口缺 token 返回 403
        assert client.post("/api/comment/search/report", json={"keywords": "frame drop"}).status_code == 403

        headers = _headers()
        # 命中为 0 时返回 400，不调用模型
        no_hit = client.post(
            "/api/comment/search/report",
            headers=headers,
            json={"keywords": "根本不存在的词xyz"},
        )
        assert no_hit.status_code == 400
        assert no_hit.json()["detail"]["error_code"] == "no_matched_comments"

        # 未配置模型返回 503
        monkeypatch.setattr(
            search_service,
            "get_global_llm_client",
            lambda: (_ for _ in ()).throw(LLMNotConfiguredError("未配置")),
        )
        assert (
            client.post("/api/comment/search/report", headers=headers, json={"keywords": "frame drop"}).status_code
            == 503
        )

        # 正常生成报告，且送入模型的载荷不包含玩家昵称与 UID
        captured = []

        class _FakeLLM:
            async def chat_completion(self, messages, **kwargs):
                captured.extend(messages)
                return {
                    "choices": [
                        {
                            "message": {
                                "content": (
                                    '{"summary": "玩家集中反馈更新后掉帧", '
                                    '"report_markdown": "### 主要问题\\n- 更新后出现 frame drop 掉帧"}'
                                )
                            },
                            "finish_reason": "stop",
                        }
                    ]
                }

        monkeypatch.setattr(search_service, "get_global_llm_client", lambda: _FakeLLM())
        rep = client.post(
            "/api/comment/search/report",
            headers=headers,
            json={"keywords": "frame drop", "requirements": "关注性能退化"},
        )
        assert rep.status_code == 200
        data = rep.json()["data"]
        assert data["total_matched"] == 2
        assert "frame drop" in data["report_markdown"]
        assert "玩家甲" not in str(captured) and "玩家乙" not in str(captured)
