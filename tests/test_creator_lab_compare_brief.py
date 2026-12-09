"""多视频横向对比与创作方案（Brief）：指标矩阵、LLM 结论与降级、Brief 来源解析、编辑乐观锁、存入选题库、导出。"""
from __future__ import annotations

import asyncio
import json

import pytest

from core.database import Comment, CreatorPlan, DatabaseManager, Topic, Video, VideoAnalysisTask
from core.exceptions import BiliOpsException, LLMNotConfiguredError
from modules.creator_lab.brief import BriefConflict, BriefService, render_brief_markdown, sanitize_brief
from modules.creator_lab.comparison import ComparisonService, build_matrix
from modules.creator_lab.prefs import PreferenceStore


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture()
def db(tmp_path):
    return DatabaseManager(str(tmp_path / "creator.db"))


def _add_task(db, key, bvid, *, status="completed", view=1000, like=5.0, duration=120, timeline=None):
    session = db.get_session()
    try:
        session.add(VideoAnalysisTask(
            task_key=key, bvid=bvid, title=f"视频{bvid}", author="UP", duration=duration, status=status,
            data_adequacy="full_vision_and_transcript",
            metadata_json={"view": view, "like_rate_pct": like, "coin_rate_pct": None, "viral_archetypes": ["高收藏"]},
            timeline_json=timeline if timeline is not None else [
                {"start_s": 0, "time_label": "00:00", "hook_role": "钩子", "visual_summary": "开场冲突"},
                {"start_s": 20, "time_label": "00:20", "hook_role": "干货", "visual_summary": "讲解"},
            ],
            replication_json={"core_formula": "反差+干货", "script_skeleton": ["段落1", "段落2"],
                              "editing_playbook": ["快切"]},
        ))
        session.commit()
    finally:
        session.close()


class _FakeLLM:
    def __init__(self, reply=None, error=None):
        self.reply = reply
        self.error = error
        self.calls = []

    async def chat_completion(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        if self.error:
            raise self.error
        return {"choices": [{"message": {"content": self.reply}, "finish_reason": "stop"}], "usage": {"total_tokens": 99}}


# ---------------------------------------------------------------------------
# 对比
# ---------------------------------------------------------------------------
def test_build_matrix_ranks_and_missing_values() -> None:
    tasks = [
        {"task_key": "a", "bvid": "BV1", "duration": 100, "metadata": {"view": 100, "like_rate_pct": 2.0}, "timeline": []},
        {"task_key": "b", "bvid": "BV2", "duration": 200, "metadata": {"view": 300, "like_rate_pct": None}, "timeline": [{"start_s": 1}]},
        {"task_key": "c", "bvid": "BV3", "duration": 300, "metadata": {"view": 200, "like_rate_pct": 4.0}, "timeline": []},
    ]
    matrix = build_matrix(tasks)
    view = next(m for m in matrix["metrics"] if m["key"] == "view")
    assert view["median"] == 200
    assert [view["cells"][k]["rank"] for k in "abc"] == [3, 1, 2]
    assert view["cells"]["b"]["vs_median"] == 1.5
    like = next(m for m in matrix["metrics"] if m["key"] == "like_rate_pct")
    assert like["cells"]["b"] == {"value": None, "rank": None, "vs_median": None}
    duration = next(m for m in matrix["metrics"] if m["key"] == "duration")
    assert duration["rankable"] is False and duration["cells"]["a"]["rank"] is None


def test_matrix_ignores_segments_without_vision() -> None:
    base = {"duration": 60, "metadata": {"view": 1}, "timeline": [{"start_s": 0, "hook_role": "口播段落"}]}
    tasks = [
        dict(base, task_key="a", bvid="BV1", data_adequacy="full_vision_and_transcript"),
        dict(base, task_key="b", bvid="BV2", data_adequacy="transcript_and_meta_only"),
    ]
    matrix = build_matrix(tasks)
    seg = next(m for m in matrix["metrics"] if m["key"] == "segment_count")
    assert seg["cells"]["a"]["value"] == 1.0 and seg["cells"]["b"]["value"] is None
    hooks = {v["task_key"]: v["opening_hook"] for v in matrix["videos"]}
    assert hooks["a"] is not None and hooks["b"] is None


def test_compare_requires_completed_tasks_and_count(db) -> None:
    _add_task(db, "a" * 32, "BV1aaaaaaaaa")
    _add_task(db, "b" * 32, "BV1bbbbbbbbb", status="extracting")
    svc = ComparisonService(session_factory=db.get_session)
    with pytest.raises(BiliOpsException):
        _run(svc.create(["a" * 32]))
    with pytest.raises(BiliOpsException):
        _run(svc.create(["a" * 32, "a" * 32]))
    with pytest.raises(BiliOpsException) as info:
        _run(svc.create(["a" * 32, "b" * 32]))
    assert info.value.code == "TASK_NOT_COMPLETED"
    with pytest.raises(BiliOpsException):
        _run(svc.create(["a" * 32, "c" * 32]))


def test_compare_matrix_only_without_llm(db) -> None:
    _add_task(db, "a" * 32, "BV1aaaaaaaaa", view=1000)
    _add_task(db, "b" * 32, "BV1bbbbbbbbb", view=5000)
    out = _run(ComparisonService(session_factory=db.get_session).create(["a" * 32, "b" * 32]))
    assert out["generated_by"] == "matrix_only"
    assert "未配置大模型" in out["insights"]["notice"]
    assert "| 播放 |" in out["report_markdown"]


def test_compare_with_llm_filters_unknown_bvids(db) -> None:
    _add_task(db, "a" * 32, "BV1aaaaaaaaa")
    _add_task(db, "b" * 32, "BV1bbbbbbbbb")
    reply = json.dumps({
        "common_patterns": ["前 3 秒都有冲突"],
        "differentiators": [{"bvid": "BV1aaaaaaaaa", "point": "节奏更快"}, {"bvid": "BVfake", "point": "x"}],
        "recommendations": ["开场放结论"], "summary_markdown": "综合",
    }, ensure_ascii=False)
    llm = _FakeLLM(reply)
    svc = ComparisonService(session_factory=db.get_session, llm_factory=lambda: llm)
    out = _run(svc.create(["a" * 32, "b" * 32], title="测试对比"))
    assert out["generated_by"] == "llm" and out["token_used"] == 99
    assert out["insights"]["differentiators"] == [{"bvid": "BV1aaaaaaaaa", "point": "节奏更快"}]
    assert "## 共性规律" in out["report_markdown"]
    assert llm.calls[0][1]["module"] == "creator_compare"
    assert len(svc.list()) == 1 and svc.delete(out["comparison_key"]) and svc.get(out["comparison_key"]) is None


def test_compare_degrades_when_llm_not_configured(db) -> None:
    _add_task(db, "a" * 32, "BV1aaaaaaaaa")
    _add_task(db, "b" * 32, "BV1bbbbbbbbb")
    llm = _FakeLLM(error=LLMNotConfiguredError())
    out = _run(ComparisonService(session_factory=db.get_session, llm_factory=lambda: llm).create(["a" * 32, "b" * 32]))
    assert out["generated_by"] == "matrix_only"


# ---------------------------------------------------------------------------
# Brief
# ---------------------------------------------------------------------------
def test_sanitize_brief_whitelist_and_limits() -> None:
    raw = {
        "angle": "a" * 500, "titles": ["t" * 100] * 9, "evil": "<script>",
        "outline": [{"start_s": "-5", "end_s": "99999", "beat": "钩子", "content": "c"}, {"beat": "", "content": ""}, "x"],
    }
    clean = sanitize_brief(raw)
    assert "evil" not in clean and len(clean["angle"]) == 200
    assert len(clean["titles"]) == 5 and len(clean["titles"][0]) == 60
    assert clean["outline"] == [{"start_s": 0, "end_s": 7200, "beat": "钩子", "content": "c"}]


def _brief_service(db, llm=None, lookup=None):
    return BriefService(session_factory=db.get_session, llm_factory=(lambda: llm) if llm else None,
                        radar_item_lookup=lookup)


def test_manual_brief_template_without_llm(db) -> None:
    PreferenceStore(db.get_session).save({"profile": {"audience": "大学生", "track": "知识区"}})
    out = _run(_brief_service(db).generate(source_type="manual", topic="怎么读论文", duration_s=240))
    assert out["generated_by"] == "template" and out["status"] == "draft"
    assert out["brief"]["audience"] == "大学生"
    assert out["brief"]["outline"][-1]["end_s"] == 240
    assert "# 怎么读论文" in out["report_markdown"] and "> 来源：手填主题" in out["report_markdown"]
    with pytest.raises(BiliOpsException):
        _run(_brief_service(db).generate(source_type="manual", topic="  "))
    with pytest.raises(BiliOpsException):
        _run(_brief_service(db).generate(source_type="evil", topic="x"))


def test_video_task_brief_with_llm(db) -> None:
    _add_task(db, "a" * 32, "BV1aaaaaaaaa")
    reply = json.dumps({"angle": "角度", "titles": ["标题1", "标题2"], "hook_script": "0-3s",
                        "outline": [{"start_s": 0, "end_s": 15, "beat": "钩子", "content": "冲突"}]}, ensure_ascii=False)
    llm = _FakeLLM(reply)
    out = _run(_brief_service(db, llm=llm).generate(source_type="video_task", source_ref={"task_key": "a" * 32}))
    assert out["generated_by"] == "llm" and out["brief"]["angle"] == "角度"
    assert out["title"].startswith("复刻：") and out["source_ref"]["bvid"] == "BV1aaaaaaaaa"
    prompt = llm.calls[0][0][1]["content"]
    assert "DATA_JSON:" in prompt and "反差+干货" in prompt
    assert llm.calls[0][1]["module"] == "creator_brief"
    with pytest.raises(BiliOpsException):
        _run(_brief_service(db, llm=llm).generate(source_type="video_task", source_ref={"task_key": "z" * 32}))


def test_brief_llm_bad_json_falls_back_to_template(db) -> None:
    out = _run(_brief_service(db, llm=_FakeLLM("不是 JSON")).generate(source_type="manual", topic="主题"))
    assert out["generated_by"] == "template" and out["brief"]["titles"]


def test_radar_brief_uses_lookup(db) -> None:
    item = {"title": "热点X", "rank": 3, "source": "weibo", "source_label": "微博热搜",
            "hot_value": 1, "captured_at": "2026-12-01T10:00:00"}
    lookup = lambda sid, rank: item if (sid == "s1" and rank == 3) else None  # noqa: E731
    out = _run(_brief_service(db, lookup=lookup).generate(source_type="radar", source_ref={"snapshot_id": "s1", "rank": 3}))
    assert out["title"] == "热点X" and "微博热搜 第 3 名" in out["source_note"]
    with pytest.raises(BiliOpsException):
        _run(_brief_service(db, lookup=lookup).generate(source_type="radar", source_ref={"snapshot_id": "s1", "rank": 4}))


def test_update_optimistic_lock_and_topic_library(db, monkeypatch) -> None:
    svc = _brief_service(db)
    out = _run(svc.generate(source_type="manual", topic="主题A"))
    key = out["brief_key"]
    assert out["revision"] == 1
    updated = svc.update(key, expected_revision=1, title="主题B", status="adopted",
                         brief={"angle": "新角度", "titles": ["T"]})
    assert updated["revision"] == 2
    assert updated["title"] == "主题B" and updated["status"] == "adopted" and updated["brief"]["angle"] == "新角度"
    assert "# 主题B" in updated["report_markdown"]
    with pytest.raises(BriefConflict):
        svc.update(key, expected_revision=1, title="X")
    with pytest.raises(BiliOpsException):
        svc.update(key, expected_revision=2, status="bogus")
    with pytest.raises(BiliOpsException):
        svc.update(key, expected_revision=2, title="   ")
    assert svc.get(key)["revision"] == 2  # 失败的编辑不会推进版本号

    first = svc.save_to_topic_library(key)
    second = svc.save_to_topic_library(key)
    assert first["created"] is True and second == {"topic_id": first["topic_id"], "created": False}
    session = db.get_session()
    try:
        topic = session.query(Topic).filter(Topic.id == first["topic_id"]).one()
        assert topic.source == "creator_brief" and topic.status == "pending"
        assert topic.ai_suggestions["creator_plan_key"] == key
        assert topic.ai_suggestions["direction"] == "创作方案"
        assert session.query(Topic).count() == 1
    finally:
        session.close()

    # 01 选题库能原样回读（字段对齐 topic_generator._build_ai_suggestions）
    from modules.hotspot import topic_generator as tg

    monkeypatch.setattr(tg, "get_session", db.get_session)
    library = _run(tg.TopicGenerator.get_topic_library(object.__new__(tg.TopicGenerator)))
    assert library[0]["title"] == "主题B" and library[0]["angle"] == "新角度"
    assert svc.update("missing", expected_revision=1) is None
    assert svc.save_to_topic_library("missing") is None
    assert [b["brief_key"] for b in svc.list(status="adopted")] == [key]
    assert svc.delete(key) and not svc.delete(key)


def test_brief_attaches_desensitized_local_comment_feedback(db) -> None:
    session = db.get_session()
    try:
        video = Video(bvid="BV1ccccccccc", title="测试样本视频")
        session.add(video)
        session.flush()
        session.add_all([
            Comment(rpid="1", video_id=video.id, uid=999001, uname="隐私昵称A", content="节奏太拖了", sentiment="negative", sentiment_score=1.0, like=88, duplicate_count=3),
            Comment(rpid="2", video_id=video.id, uid=999002, uname="隐私昵称B", content="干货很足", sentiment="positive", sentiment_score=1.0, like=120, duplicate_count=1),
        ])
        session.commit()
    finally:
        session.close()

    llm = _FakeLLM(json.dumps({"angle": "切入", "titles": ["T1"]}, ensure_ascii=False))
    out = _run(_brief_service(db, llm=llm).generate(
        source_type="manual", topic="主题C", comment_bvid="https://www.bilibili.com/video/BV1ccccccccc",
    ))
    assert out["source_ref"]["comment_bvid"] == "BV1ccccccccc"
    assert "附评论反馈 BV1ccccccccc" in out["source_note"]
    prompt = llm.calls[0][0][1]["content"]
    assert "节奏太拖了" in prompt and "干货很足" in prompt
    assert "隐私昵称" not in prompt and "999001" not in prompt

    with pytest.raises(BiliOpsException) as missing:
        _run(_brief_service(db).generate(source_type="manual", topic="主题C", comment_bvid="BV1dddddddddd"))
    assert missing.value.code == "BRIEF_COMMENT_NOT_FOUND"

    # 仅采集入库、尚未写回情感标签的评论（全为默认 neutral），也能靠本地词典识别出痛点/亮点；
    # 超过第 120 条的低赞已精标 risk 评论也能被分页扫描捞到，不被前 120 条截断漏掉。
    session = db.get_session()
    try:
        v2 = Video(bvid="BV1eeeeeeeee", title="未标情感视频")
        session.add(v2)
        session.flush()
        session.add_all([
            Comment(rpid="11", video_id=v2.id, content="真的好垃圾太差了", sentiment="neutral", like=50),
            Comment(rpid="12", video_id=v2.id, content="讲解太棒很喜欢", sentiment="neutral", like=60),
        ])
        v3 = Video(bvid="BV1fffffffff", title="低赞高危视频")
        session.add(v3)
        session.flush()
        filler = [Comment(rpid=f"f{i}", video_id=v3.id, content="前排打卡", sentiment="neutral", sentiment_score=1.0, like=100 - (i % 50)) for i in range(125)]
        low_like_risk = Comment(rpid="f_risk", video_id=v3.id, content="涉嫌抄袭已实锤", sentiment="risk", sentiment_score=1.0, like=1)
        session.add_all([*filler, low_like_risk])
        session.commit()
    finally:
        session.close()
    tpl = _run(_brief_service(db).generate(source_type="manual", topic="主题D", comment_bvid="BV1eeeeeeeee"))
    assert any("垃圾" in r for r in tpl["brief"]["risks"])
    assert any("太棒" in i for i in tpl["brief"]["interaction_design"])
    tpl3 = _run(_brief_service(db).generate(source_type="manual", topic="主题E", comment_bvid="BV1fffffffff"))
    assert any("抄袭" in r for r in tpl3["brief"]["risks"])


def test_render_brief_markdown_sections() -> None:
    md = render_brief_markdown("标题", sanitize_brief({
        "angle": "角度", "titles": ["A"], "outline": [{"start_s": 65, "end_s": 70, "beat": "钩子", "content": "c"}],
    }), "来源说明")
    assert "> 来源：来源说明" in md and "## 标题备选" in md and "[01:05-01:10] **钩子** c" in md
