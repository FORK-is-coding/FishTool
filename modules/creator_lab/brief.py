"""创作 Brief 工作台：从雷达条目 / 拆解任务 / 对比报告 / 手填主题生成可执行的拍摄方案。

- LLM 可用时生成完整 Brief；不可用时按来源拼出模板骨架（``generated_by="template"``），不报错。
- 编辑只允许白名单字段，逐项截断长度；用 ``updated_at`` 做乐观锁（不一致返回冲突）。
- 「存入选题库」写 ``topics``（``source="creator_brief"``），重复调用返回同一 topic_id。
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from bilibili.link import VideoInputError, coerce_bvid
from core.database import (
    Comment,
    CreatorPlan,
    CreatorComparison,
    Topic,
    Video,
    VideoAnalysisTask,
    get_session,
)
from core.exceptions import BiliOpsException, LLMError, LLMNotConfiguredError, TokenLimitExceededError
from core.logger import get_logger

from .common import INJECTION_GUARD, clip_list, clip_text, extract_json_object, md_list, usage_tokens
from .prefs import PreferenceStore

logger = get_logger(__name__)

SOURCE_TYPES = ("radar", "video_task", "comparison", "manual")
GOALS = {"growth": "涨粉", "engagement": "互动", "conversion": "转化", "reputation": "口碑"}
STATUSES = ("draft", "adopted", "archived")
TOPIC_SOURCE = "creator_brief"
#: brief_json 整体序列化后的字符上限（逐字段截断之外的总量兜底）。
MAX_BRIEF_JSON_CHARS = 20000

#: brief_json 字段白名单：(字段, 类型, 单项长度, 最多项数)
BRIEF_FIELDS = {
    "angle": ("text", 200, 1),
    "audience": ("text", 200, 1),
    "titles": ("list", 60, 5),
    "cover_text": ("list", 30, 4),
    "hook_script": ("text", 600, 1),
    "outline": ("outline", 200, 12),
    "materials": ("list", 100, 15),
    "editing_notes": ("list", 150, 12),
    "interaction_design": ("list", 150, 8),
    "risks": ("list", 150, 8),
}


class BriefConflict(BiliOpsException):
    """乐观锁冲突：记录已被其它窗口修改。"""

    def __init__(self) -> None:
        super().__init__("这份方案已在别处改过，请刷新后再编辑", "BRIEF_CONFLICT")


def sanitize_brief(raw: Any) -> Dict[str, Any]:
    """按白名单规整 brief_json；未知字段丢弃。"""
    data = raw if isinstance(raw, dict) else {}
    out: Dict[str, Any] = {}
    for key, (kind, limit, max_items) in BRIEF_FIELDS.items():
        value = data.get(key)
        if kind == "text":
            out[key] = clip_text(value, limit)
        elif kind == "list":
            out[key] = clip_list(value, item_limit=limit, max_items=max_items)
        else:
            rows = []
            for row in value if isinstance(value, list) else []:
                if not isinstance(row, dict):
                    continue
                beat = clip_text(row.get("beat"), 40)
                content = clip_text(row.get("content"), limit)
                if not (beat or content):
                    continue
                rows.append({"start_s": _sec(row.get("start_s")), "end_s": _sec(row.get("end_s")),
                             "beat": beat, "content": content})
            out[key] = rows[:max_items]
    return out


def _sec(value: Any) -> Optional[int]:
    try:
        sec = int(float(value))
    except (TypeError, ValueError):
        return None
    return max(0, min(7200, sec))


def _fmt_ts(sec: Optional[int]) -> str:
    if sec is None:
        return "--:--"
    return f"{sec // 60:02d}:{sec % 60:02d}"


def render_brief_markdown(title: str, brief: Dict[str, Any], source_note: str = "") -> str:
    lines = [f"# {title}", ""]
    if source_note:
        lines += [f"> 来源：{source_note}", ""]
    if brief.get("angle"):
        lines += ["## 选题角度", brief["angle"], ""]
    if brief.get("audience"):
        lines += ["## 目标受众", brief["audience"], ""]
    lines += md_list("标题备选", brief.get("titles"))
    lines += md_list("封面文案", brief.get("cover_text"))
    if brief.get("hook_script"):
        lines += ["## 前 15 秒钩子", brief["hook_script"], ""]
    if brief.get("outline"):
        lines.append("## 段落骨架")
        for row in brief["outline"]:
            lines.append(f"- [{_fmt_ts(row.get('start_s'))}-{_fmt_ts(row.get('end_s'))}] **{row.get('beat')}** {row.get('content')}")
        lines.append("")
    lines += md_list("素材清单", brief.get("materials"))
    lines += md_list("剪辑要点", brief.get("editing_notes"))
    lines += md_list("互动设计", brief.get("interaction_design"))
    lines += md_list("风险提示", brief.get("risks"))
    return "\n".join(lines).strip() + "\n"


class BriefService:
    def __init__(
        self,
        *,
        session_factory: Callable[[], Any] = get_session,
        prefs: Optional[PreferenceStore] = None,
        radar_item_lookup: Optional[Callable[[str, int], Optional[Dict[str, Any]]]] = None,
        llm_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        self._session_factory = session_factory
        self._prefs = prefs or PreferenceStore(session_factory)
        self._radar_item_lookup = radar_item_lookup
        self._llm_factory = llm_factory

    # ---------------------------------------------------------------- 来源解析
    def _resolve_source(self, source_type: str, source_ref: Dict[str, Any], topic: str) -> Dict[str, Any]:
        """返回 ``{title, note, context, ref}``；context 交给 LLM，ref 落库。"""
        if source_type == "manual":
            title = clip_text(topic, 120)
            if not title:
                raise BiliOpsException("请填写选题主题", "BRIEF_TOPIC_REQUIRED")
            return {"title": title, "note": "手填主题", "context": {"topic": title}, "ref": {}}
        if source_type == "radar":
            snapshot_id = str(source_ref.get("snapshot_id") or "")
            rank = source_ref.get("rank")
            item = self._radar_item_lookup(snapshot_id, int(rank)) if (self._radar_item_lookup and isinstance(rank, int)) else None
            if item is None:
                raise BiliOpsException("热榜条目不存在或已过期，请刷新雷达后重选", "BRIEF_SOURCE_NOT_FOUND")
            title = clip_text(topic, 120) or item["title"]
            return {
                "title": title,
                "note": f"{item['source_label']} 第 {item['rank']} 名「{item['title']}」（{item['captured_at'][:16]}）",
                "context": {"hot_item": {k: item.get(k) for k in ("source_label", "rank", "title", "hot_value", "captured_at")},
                            "topic": clip_text(topic, 120)},
                "ref": {"snapshot_id": snapshot_id, "rank": rank, "source": item["source"], "title": item["title"]},
            }
        db = self._session_factory()
        try:
            if source_type == "video_task":
                key = str(source_ref.get("task_key") or "")
                row = db.query(VideoAnalysisTask).filter(VideoAnalysisTask.task_key == key).first()
                if row is None or row.status != "completed":
                    raise BiliOpsException("拆解任务不存在或尚未完成", "BRIEF_SOURCE_NOT_FOUND")
                title = clip_text(topic, 120) or f"复刻：{row.title or row.bvid}"
                return {
                    "title": title,
                    "note": f"07 视频拆解 {row.bvid}《{clip_text(row.title, 60)}》",
                    "context": {
                        "reference_video": {"bvid": row.bvid, "title": clip_text(row.title, 120),
                                            "metrics": {k: (row.metadata_json or {}).get(k) for k in
                                                        ("view", "like_rate_pct", "coin_rate_pct", "favorite_rate_pct",
                                                         "danmaku_per_min", "viral_archetypes")},
                                            "replication": row.replication_json or {},
                                            "timeline": [{k: s.get(k) for k in ("time_label", "hook_role", "visual_summary")}
                                                         for s in (row.timeline_json or [])[:15]]},
                        "topic": clip_text(topic, 120),
                    },
                    "ref": {"task_key": row.task_key, "bvid": row.bvid},
                }
            key = str(source_ref.get("comparison_key") or "")
            row = db.query(CreatorComparison).filter(CreatorComparison.comparison_key == key).first()
            if row is None:
                raise BiliOpsException("对比报告不存在", "BRIEF_SOURCE_NOT_FOUND")
            insights = row.insights_json or {}
            title = clip_text(topic, 120) or clip_text(row.title, 120)
            return {
                "title": title,
                "note": f"横向对比「{clip_text(row.title, 60)}」",
                "context": {"comparison": {k: insights.get(k) for k in ("common_patterns", "differentiators", "recommendations")},
                            "topic": clip_text(topic, 120)},
                "ref": {"comparison_key": row.comparison_key},
            }
        finally:
            db.close()

    # ---------------------------------------------------------------- 本地评论反馈摘要（不发网、不含用户身份）
    def _load_comment_feedback(self, comment_bvid: str) -> Optional[Dict[str, Any]]:
        raw = (comment_bvid or "").strip()
        if not raw:
            return None
        try:
            bvid = coerce_bvid(raw)
        except VideoInputError as exc:
            raise BiliOpsException(str(exc), "BRIEF_COMMENT_BVID_INVALID") from exc
        db = self._session_factory()
        try:
            video = db.query(Video).filter(Video.bvid == bvid).first()
            if video is None:
                raise BiliOpsException("未找到该视频的本地评论数据，请先在「02 评论监控」采集", "BRIEF_COMMENT_NOT_FOUND")
            total = db.query(Comment).filter(Comment.video_id == video.id).count()
            if total == 0:
                raise BiliOpsException("该视频还没有已落库的本地评论，请先在「02 评论监控」采集", "BRIEF_COMMENT_NOT_FOUND")

            def _top(sentiments: tuple[str, ...], limit: int) -> List[Dict[str, Any]]:
                rows = (
                    db.query(Comment)
                    .filter(Comment.video_id == video.id, Comment.sentiment.in_(sentiments), Comment.content.isnot(None))
                    .order_by(Comment.like.desc(), Comment.duplicate_count.desc(), Comment.id.desc())
                    .limit(limit)
                    .all()
                )
                return [
                    {"content": clip_text(r.content, 120), "like": int(r.like or 0), "voice": int(r.duplicate_count or 1)}
                    for r in rows if str(r.content or "").strip()
                ]

            pain_points = _top(("negative", "risk"), 5)
            highlights = _top(("positive",), 3)
            hot_voices = _top(("neutral",), 2)
            # 若评论只入库尚未落回情感分析标签（sentiment_score 为空且全为 neutral），
            # 用 SentimentAnalyzer 对高赞样本做一次只读补标，避免痛点/亮点漏选。
            if not pain_points and not highlights:
                from modules.comment.sentiment import SentimentAnalyzer

                sample_rows = (
                    db.query(Comment)
                    .filter(Comment.video_id == video.id, Comment.content.isnot(None))
                    .order_by(Comment.like.desc(), Comment.duplicate_count.desc(), Comment.id.desc())
                    .limit(120)
                    .all()
                )
                analyzer = SentimentAnalyzer()
                hot_voices = []
                for r in sample_rows:
                    text = clip_text(r.content, 120)
                    if not text:
                        continue
                    item = {"content": text, "like": int(r.like or 0), "voice": int(r.duplicate_count or 1)}
                    label = analyzer.analyze_comment({"content": text}).get("sentiment") or "neutral"
                    if label in ("negative", "risk") and len(pain_points) < 5:
                        pain_points.append(item)
                    elif label == "positive" and len(highlights) < 3:
                        highlights.append(item)
                    elif label == "neutral" and len(hot_voices) < 2:
                        hot_voices.append(item)

            return {
                "bvid": video.bvid,
                "video_title": clip_text(video.title or video.bvid, 100),
                "total_comments": total,
                "pain_points": pain_points,
                "highlights": highlights,
                "hot_voices": hot_voices,
            }
        finally:
            db.close()

    # ---------------------------------------------------------------- 生成
    async def generate(
        self,
        *,
        source_type: str,
        source_ref: Optional[Dict[str, Any]] = None,
        topic: str = "",
        goal: str = "growth",
        duration_s: int = 180,
        extra: str = "",
        comment_bvid: str = "",
    ) -> Dict[str, Any]:
        if source_type not in SOURCE_TYPES:
            raise BiliOpsException("未知的来源类型", "BRIEF_SOURCE_TYPE")
        goal = goal if goal in GOALS else "growth"
        duration_s = max(30, min(1200, int(duration_s)))
        source = self._resolve_source(source_type, source_ref or {}, topic)
        feedback = self._load_comment_feedback(comment_bvid)
        profile = self._prefs.load()["profile"]
        inputs = {"goal": goal, "duration_s": duration_s, "extra": clip_text(extra, 500), "profile": profile}
        if feedback:
            source = dict(
                source,
                note=f"{source['note']}；附评论反馈 {feedback['bvid']}（{feedback['total_comments']} 条）",
                context=dict(source["context"], audience_comment_feedback=feedback),
                ref=dict(source["ref"], comment_bvid=feedback["bvid"]),
            )
            inputs["comment_bvid"] = feedback["bvid"]

        brief: Dict[str, Any] = {}
        generated_by = "template"
        notice = ""
        token_used = 0
        if self._llm_factory is not None:
            try:
                brief, token_used = await self._run_llm(source, inputs)
                generated_by = "llm"
            except LLMNotConfiguredError:
                notice = "没配大模型，先给一份填空模板"
            except TokenLimitExceededError as exc:
                notice = getattr(exc, "user_message", "") or "今日大模型额度已用完，先给一份填空模板"
            except LLMError as exc:
                logger.warning("创作方案 LLM 生成失败: %s", exc)
                notice = "大模型调用失败，先给一份填空模板"
        else:
            notice = "没配大模型，先给一份填空模板"
        if generated_by == "template" or not any(brief.values()):
            brief = self._template_brief(source, inputs)
            generated_by = "template"

        key = uuid.uuid4().hex
        report = render_brief_markdown(source["title"], brief, source["note"])
        db = self._session_factory()
        try:
            db.add(CreatorPlan(
                brief_key=key, title=source["title"], source_type=source_type,
                source_ref_json=dict(source["ref"], note=source["note"]),
                inputs_json=dict(inputs, notice=notice), brief_json=brief, report_markdown=report,
                generated_by=generated_by, status="draft", token_used=token_used,
            ))
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
        return self.get(key)

    async def _run_llm(self, source: Dict[str, Any], inputs: Dict[str, Any]):
        from llm.client import extract_reply

        data = {"source": source["context"], "goal": GOALS[inputs["goal"]], "duration_s": inputs["duration_s"],
                "account_profile": inputs["profile"], "extra_requirements": inputs["extra"]}
        prompt = (
            "为 B站 UP 主写一份拿到就能开拍的视频创作方案。账号定位、时长与目标见 DATA_JSON；"
            "参考来源只用于提炼方法，不得照搬原视频文案。避开账号定位里写明的禁区。"
            "严格输出 JSON 对象：{\"angle\":\"选题角度\",\"audience\":\"目标受众\",\"titles\":[\"3 个标题，每个30字内\"],"
            "\"cover_text\":[\"2 条封面大字，每条12字内\"],\"hook_script\":\"前15秒逐秒脚本\","
            "\"outline\":[{\"start_s\":0,\"end_s\":15,\"beat\":\"段落作用\",\"content\":\"拍什么、说什么\"}],"
            "\"materials\":[\"需要准备的素材\"],\"editing_notes\":[\"剪辑与包装要点\"],"
            "\"interaction_design\":[\"弹幕/评论区互动埋点\"],\"risks\":[\"版权、事实核查、平台规则等风险\"]}\n"
            f"DATA_JSON: {json.dumps(data, ensure_ascii=False)}"
        )
        from llm.client import configured_max_tokens

        # Brief 输出结构较大，单次输出上限至少 3000，避免默认 2000 被截断（截断由 extract_reply 抛出）。
        max_tokens = max(3000, int(configured_max_tokens() or 2000))
        client = self._llm_factory()
        result = await client.chat_completion(
            [{"role": "system", "content": INJECTION_GUARD}, {"role": "user", "content": prompt}],
            temperature=0.7, max_tokens=max_tokens, module="creator_brief",
        )
        reply = extract_reply(result, max_tokens=max_tokens)
        try:
            return sanitize_brief(extract_json_object(reply)), usage_tokens(result)
        except (ValueError, TypeError) as exc:
            logger.warning("Brief JSON 解析失败，改用模板: %s", exc)
            return {}, usage_tokens(result)

    @staticmethod
    def _template_brief(source: Dict[str, Any], inputs: Dict[str, Any]) -> Dict[str, Any]:
        """无 LLM 时的骨架：结构完整、内容为提示语，方便用户直接改写。"""
        title = source["title"]
        duration = inputs["duration_s"]
        rep = ((source["context"].get("reference_video") or {}).get("replication") or {})
        skeleton = rep.get("script_skeleton") if isinstance(rep.get("script_skeleton"), list) else []
        feedback = source["context"].get("audience_comment_feedback") or {}
        body_end = max(30, duration - 15)
        outline = [
            {"start_s": 0, "end_s": 15, "beat": "钩子", "content": f"开场直接抛出「{title}」最反常识 / 最有用的一点"},
            {"start_s": 15, "end_s": min(60, body_end), "beat": "铺垫", "content": "交代背景与为什么值得看完"},
            {"start_s": min(60, body_end), "end_s": body_end, "beat": "主体", "content": "分 2–3 个要点展开，每点配一个画面证据"},
            {"start_s": body_end, "end_s": duration, "beat": "收尾", "content": "总结 + 抛出一个评论区问题"},
        ]
        brief = {
            "angle": f"围绕「{title}」，结合账号定位给出自己的视角",
            "audience": inputs["profile"].get("audience") or "",
            "titles": [title[:30], f"{title[:22]}，看完就懂"[:30], f"关于{title[:20]}，我想说清楚"[:30]],
            "cover_text": [title[:12]],
            "hook_script": f"0–3 秒：一句话点题「{title[:30]}」；3–15 秒：给出看完能得到什么。",
            "outline": outline,
            "materials": ["与主题相关的画面素材", "数据或截图证据（注明来源）"],
            "editing_notes": [str(x) for x in (rep.get("editing_playbook") or [])][:5] or ["关键结论放大花字", "每 5–8 秒切一次景别"],
            "interaction_design": ["结尾提一个开放问题引导评论"],
            "risks": ["使用他人素材注意版权", "热点信息发布前核实来源"],
        }
        if skeleton:
            brief["materials"].append("参考原视频脚本骨架：" + "；".join(str(x) for x in skeleton[:5]))
        if feedback:
            for p in (feedback.get("pain_points") or [])[:2]:
                brief["risks"].append(f"回应观众槽点：{p['content'][:60]}")
            for h in (feedback.get("highlights") or [])[:2]:
                brief["interaction_design"].append(f"延续评论区好评点：{h['content'][:60]}")
        return sanitize_brief(brief)

    # ---------------------------------------------------------------- 读写
    def get(self, key: str) -> Optional[Dict[str, Any]]:
        db = self._session_factory()
        try:
            row = db.query(CreatorPlan).filter(CreatorPlan.brief_key == key).first()
            return self._serialize(row, detail=True) if row else None
        finally:
            db.close()

    def list(self, *, status: str = "", limit: int = 50) -> List[Dict[str, Any]]:
        db = self._session_factory()
        try:
            query = db.query(CreatorPlan)
            if status in STATUSES:
                query = query.filter(CreatorPlan.status == status)
            rows = query.order_by(CreatorPlan.updated_at.desc(), CreatorPlan.id.desc()).limit(max(1, min(100, limit))).all()
            return [self._serialize(r, detail=False) for r in rows]
        finally:
            db.close()

    def update(self, key: str, *, expected_revision: int, title: Optional[str] = None,
               status: Optional[str] = None, brief: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        """按整数 revision 做乐观锁：读到的版本号不一致即冲突；提交时再用 ``WHERE revision=?`` 兜住并发。"""
        db = self._session_factory()
        try:
            row = db.query(CreatorPlan).filter(CreatorPlan.brief_key == key).first()
            if row is None:
                return None
            if int(row.revision or 1) != int(expected_revision):
                raise BriefConflict()
            new_title = row.title
            new_status = row.status
            new_brief = row.brief_json or {}
            if title is not None:
                new_title = clip_text(title, 200)
                if not new_title:
                    raise BiliOpsException("标题不能为空", "BRIEF_TITLE_REQUIRED")
            if status is not None:
                if status not in STATUSES:
                    raise BiliOpsException("未知状态", "BRIEF_STATUS")
                new_status = status
            if brief is not None:
                new_brief = sanitize_brief(brief)
            if len(json.dumps(new_brief, ensure_ascii=False)) > MAX_BRIEF_JSON_CHARS:
                raise BiliOpsException("方案内容过长", "BRIEF_TOO_LARGE")
            current = int(row.revision or 1)
            changed = (
                db.query(CreatorPlan)
                .filter(CreatorPlan.brief_key == key, CreatorPlan.revision == current)
                .update({
                    CreatorPlan.title: new_title,
                    CreatorPlan.status: new_status,
                    CreatorPlan.brief_json: new_brief,
                    CreatorPlan.report_markdown: render_brief_markdown(
                        new_title, new_brief, (row.source_ref_json or {}).get("note", "")),
                    CreatorPlan.revision: current + 1,
                    CreatorPlan.updated_at: datetime.now(),
                }, synchronize_session=False)
            )
            if changed != 1:
                db.rollback()
                raise BriefConflict()
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
        return self.get(key)

    def delete(self, key: str) -> bool:
        db = self._session_factory()
        try:
            row = db.query(CreatorPlan).filter(CreatorPlan.brief_key == key).first()
            if row is None:
                return False
            db.delete(row)
            db.commit()
            return True
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def save_to_topic_library(self, key: str) -> Optional[Dict[str, Any]]:
        """写入 01 选题库（``topics.status='pending'``）；已写过则返回原 topic_id（幂等）。

        并发安全：先插入 topic，再用 ``UPDATE ... WHERE topic_id IS NULL`` 抢占回写；
        抢占失败说明另一请求已写入，回滚本次插入并返回对方的 topic_id。
        """
        db = self._session_factory()
        try:
            row = db.query(CreatorPlan).filter(CreatorPlan.brief_key == key).first()
            if row is None:
                return None
            if row.topic_id and db.query(Topic).filter(Topic.id == row.topic_id).first() is not None:
                return {"topic_id": row.topic_id, "created": False}
            brief = row.brief_json or {}
            goal = (row.inputs_json or {}).get("goal")
            topic = Topic(
                title=clip_text(row.title, 500),
                description=brief.get("angle") or "",
                category=clip_text((self._prefs.load()["profile"] or {}).get("track"), 50) or None,
                tags=[],
                source=TOPIC_SOURCE,
                status="pending",
                # 字段对齐 topic_generator._build_ai_suggestions，01 选题库可直接回读。
                ai_suggestions={
                    "reason": brief.get("angle") or "",
                    "direction": "创作方案",
                    "difficulty": "",
                    "keywords": [],
                    "generated_at": datetime.now().isoformat(),
                    "angle": brief.get("angle"),
                    "format": GOALS.get(goal, goal),
                    "outline": [f"{o.get('beat')}：{o.get('content')}" for o in brief.get("outline") or []],
                    "creator_plan_key": row.brief_key,
                },
            )
            db.add(topic)
            db.flush()
            claimed = (
                db.query(CreatorPlan)
                .filter(CreatorPlan.brief_key == key,
                        (CreatorPlan.topic_id.is_(None)) | (CreatorPlan.topic_id == row.topic_id))
                .update({CreatorPlan.topic_id: topic.id}, synchronize_session=False)
            )
            if claimed != 1:
                db.rollback()
                winner = db.query(CreatorPlan).filter(CreatorPlan.brief_key == key).first()
                return {"topic_id": winner.topic_id if winner else None, "created": False}
            db.commit()
            return {"topic_id": topic.id, "created": True}
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _serialize(row: CreatorPlan, *, detail: bool) -> Dict[str, Any]:
        out = {
            "brief_key": row.brief_key, "title": row.title, "source_type": row.source_type,
            "source_note": (row.source_ref_json or {}).get("note", ""), "generated_by": row.generated_by,
            "status": row.status, "topic_id": row.topic_id, "token_used": row.token_used or 0,
            "revision": int(row.revision or 1),
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }
        if detail:
            out.update(source_ref=row.source_ref_json or {}, inputs=row.inputs_json or {},
                       brief=row.brief_json or {}, report_markdown=row.report_markdown or "")
        return out
