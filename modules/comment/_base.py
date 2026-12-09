"""
评论舆情监控器 - 基础 Mixin（__init__ + 基础工具方法）

拆分自 monitor.py 原始 L79-L346（类常量 + 初始化 + 基础方法）。
类常量与 __init__ 必须保留在继承链首位，确保实例化时先初始化。
"""
from typing import List, Dict, Any, Optional, Set, Tuple
from datetime import datetime, timedelta
from collections import deque
import logging

from sqlalchemy.exc import SQLAlchemyError

from bilibili.api import BilibiliAPI
from core.config import config
from core.database import Comment, Video, get_session
from core.exceptions import LLMError
from llm.client import LLMClient
from core.logger import get_logger
from .collector import CommentCollector
from .deduplicator import CommentDeduplicator
from .sentiment import SENTIMENT_LABELS, SentimentAnalyzer, is_llm_refine_candidate, llm_label_batch

logger = get_logger(__name__)

# rpid IN 查询分批大小：兼容旧 SQLite 的绑定参数上限（与 storage_mixin 一致）。
_RPID_CHUNK = 500


def _load_video_title(bvid: str) -> str:
    """短会话读取 Video.title，读完立即关闭会话。"""
    session = get_session()
    try:
        row = session.query(Video.title).filter(Video.bvid == bvid).first()
    finally:
        session.close()
    return str(row[0] or '').strip() if row else ''


def _load_stored_labels(rpids: List[str]) -> Dict[str, Tuple[str, float]]:
    """短会话读取已落库的 AI 精标（sentiment_score 非空且标签合法），读完立即关闭会话。"""
    stored: Dict[str, Tuple[str, float]] = {}
    session = get_session()
    try:
        for start in range(0, len(rpids), _RPID_CHUNK):
            rows = (
                session.query(Comment.rpid, Comment.sentiment, Comment.sentiment_score)
                .filter(Comment.rpid.in_(rpids[start:start + _RPID_CHUNK]), Comment.sentiment_score.isnot(None))
                .all()
            )
            stored.update({rpid: (label, float(score)) for rpid, label, score in rows if label in SENTIMENT_LABELS})
    finally:
        session.close()
    return stored


def _persist_refined_labels(labels: Dict[str, str]) -> int:
    """短会话按标签分组条件回写：只更新 sentiment_score 仍为 NULL 的行；返回实际更新行数（已被他处精标的不重算）。"""
    rpids_by_label: Dict[str, List[str]] = {}
    for rpid, label in labels.items():
        rpids_by_label.setdefault(label, []).append(rpid)
    updated = 0
    session = get_session()
    try:
        for label, rpids in rpids_by_label.items():
            for start in range(0, len(rpids), _RPID_CHUNK):
                updated += session.query(Comment).filter(
                    Comment.rpid.in_(rpids[start:start + _RPID_CHUNK]),
                    Comment.sentiment_score.is_(None),
                ).update({Comment.sentiment: label, Comment.sentiment_score: 1.0}, synchronize_session=False)
        session.commit()
    finally:
        session.close()
    return int(updated)


class MonitorBaseMixin:
    """基础 Mixin：初始化 + 数据整理工具方法"""

    NEGATIVE_RATIO_THRESHOLD = 0.3  # 负面占比超过30%预警

    COMMENT_SURGE_THRESHOLD = 2.0   # 评论数突增2倍预警

    RISK_COUNT_THRESHOLD = 5        # 风险评论超过5条预警

    MAX_REFINE_PER_RUN = 100        # 单次监控最多取 100 条候选送 AI 复核（按点赞降序），限制全量采集的耗时与费用

    REFINE_BATCH_SIZE = 20          # 每次 LLM 请求复核的评论条数

    def __init__(self,
                 api: BilibiliAPI,
                 llm_client: Optional[LLMClient] = None,
                 alert_callback: Optional[callable] = None):
        """初始化监控器

        Args:
            api: B站API实例
            llm_client: LLM客户端（可选）
            alert_callback: 预警回调函数（可选），用于实时推送预警
        """
        # 保存B站API客户端引用
        self.api = api
        # 保存LLM客户端引用（可选，用于深度分析）
        self.llm_client = llm_client
        # 保存预警回调函数引用（可选，用于实时推送预警消息）
        self.alert_callback = alert_callback

        # 初始化子模块
        # 采集器：默认普通策略
        self.collector = CommentCollector(api)
        # 去重器：默认参数
        self.deduplicator = CommentDeduplicator()
        # 情感分析器：LLM 注入但默认不启用总结（省成本）
        self.analyzer = SentimentAnalyzer(llm_client, use_llm_summary=False)

        # 监控历史
        # 键为 bvid，值为定长队列（最近10次评论数）
        self._monitoring_history: Dict[str, deque] = {}

        # 自定义预警关键词
        self.custom_keywords: Set[str] = set()
        self.noise_rules: List[str] = []
        self.alert_dedupe_window_hours: int = 0

    def _video_title(self, bvid: str) -> str:
        """取视频真实标题作情感话题语境：采集器缓存优先，其次短会话查库；占位标题视为无标题。"""
        titles = getattr(self.collector, '_video_titles', None) or {}
        title = str(titles.get(bvid) or '').strip()
        if not title:
            try:
                title = _load_video_title(bvid)
            except SQLAlchemyError as exc:
                logger.warning("读取视频标题失败，按无标题继续 bvid=%s: %s", bvid, exc)
        return '' if title == f'视频_{bvid}' else title

    def _analyze_with_title(self, comments: List[Dict[str, Any]], video_title: str) -> Dict[str, Any]:
        """规则批量分析；有真实标题时临时作为缺语境评论的 topic，触发争议话题反讽降置信。

        直接传入原列表，分析后移除临时字段，评论列表与元素引用都保持不变。
        """
        tagged = [c for c in comments if video_title and 'topic' not in c and 'video_title' not in c]
        for comment in tagged:
            comment['topic'] = video_title
        try:
            return self.analyzer.analyze_batch(comments)
        finally:
            for comment in tagged:
                del comment['topic']

    async def _refine_sentiment_with_llm(self,
                                         bvid: str,
                                         comments: List[Dict[str, Any]],
                                         sentiment_result: Optional[Dict[str, Any]], *,
                                         video_title: str = '',
                                         llm_refine_enabled: Optional[bool] = None) -> Optional[Dict[str, Any]]:
        """复用已落库 AI 精标，按开关把疑难评论送 LLM 复核，再重算情感分布与占比。

        两段数据库访问都是用完即关的短会话，LLM 请求期间不持有会话；
        LLM 失败只记警告并保留规则标签，不中断监控。

        Args:
            bvid: 视频 BV 号（日志用）。
            comments: 与 sentiment_result 同批的原始评论。
            sentiment_result: analyze_batch 的返回值，原地更新。
            video_title: 视频真实标题，随评论送审作反讽语境。
            llm_refine_enabled: 显式开关；None 时读取 monitor.llm_refine_enabled。

        Returns:
            更新后的 sentiment_result，新增 llm_refined_count（AI 复核条数）与 llm_changed_count（改判条数）。
        """
        if not comments or not sentiment_result or 'analyzed_comments' not in sentiment_result:
            return sentiment_result
        analyzed = sentiment_result['analyzed_comments']
        analyses = {str(item.get('rpid')): item for item in analyzed if item.get('rpid') is not None}
        try:
            stored = _load_stored_labels(list(analyses))
        except SQLAlchemyError as exc:
            logger.warning("读取已落库 AI 精标失败，本次保留规则标签 bvid=%s: %s", bvid, exc)
            return sentiment_result
        # 已有 AI 精标优先于规则结果：重复采集不覆盖，也不再次送审。
        for rpid, (label, score) in stored.items():
            analyses[rpid].update(sentiment=label, confidence=score)

        refined: Dict[str, str] = {}
        raw_enabled = config.get('monitor.llm_refine_enabled', False) if llm_refine_enabled is None else llm_refine_enabled
        # 严格只认布尔 True，防止配置文件里手填 "false" 等非空字符串被当成真开启外发
        if (raw_enabled is True) and self.llm_client is not None:
            candidates = [
                comment for comment in comments
                if str(comment.get('rpid')) in analyses and str(comment.get('rpid')) not in stored
                and is_llm_refine_candidate(comment, analyses[str(comment.get('rpid'))])
            ]
            refined = await self._request_llm_labels(bvid, candidates, video_title)

        persisted_count = 0
        changed = 0
        if refined:
            try:
                persisted_count = _persist_refined_labels(refined)
                # 若并发竞态导致部分行已被另一任务抢先写入，按库内胜出标签重读同步，保证内存与数据库一致
                if persisted_count < len(refined):
                    winners = _load_stored_labels(list(refined))
                else:
                    winners = {}
            except SQLAlchemyError as exc:
                logger.warning("AI 复核结果落库失败，仅本次监控生效 bvid=%s: %s", bvid, exc)
                winners = {}
            for rpid, label in refined.items():
                final_label, final_score = winners.get(rpid, (label, 1.0))
                if analyses[rpid].get('sentiment') != final_label:
                    changed += 1
                analyses[rpid].update(sentiment=final_label, confidence=final_score)
            logger.info("评论 AI 复核完成 bvid=%s 复核=%d 落库=%d 改判=%d", bvid, len(refined), persisted_count, changed)

        counts = {label: 0 for label in SENTIMENT_LABELS}
        for item in analyzed:
            label = item.get('sentiment')
            counts[label if label in counts else 'neutral'] += 1
        total = len(analyzed)
        sentiment_result['sentiment_distribution'] = counts
        for label in SENTIMENT_LABELS:
            sentiment_result[f'{label}_ratio'] = counts[label] / total if total else 0
        sentiment_result['llm_refined_count'] = len(refined)
        sentiment_result['llm_changed_count'] = changed
        return sentiment_result

    async def _request_llm_labels(self, bvid: str, candidates: List[Dict[str, Any]], video_title: str) -> Dict[str, str]:
        """取点赞最高的 MAX_REFINE_PER_RUN 条候选，按归一化正文精确分组，每组送 1 条代表，结果回填同组全部 rpid。"""
        ranked = sorted(candidates, key=lambda item: int(item.get('like') or 0), reverse=True)[:self.MAX_REFINE_PER_RUN]
        groups: Dict[str, Tuple[str, List[str]]] = {}
        for comment in ranked:
            content = str(comment.get('content') or '')
            groups.setdefault(self.deduplicator._normalize_content(content), (content, []))[1].append(str(comment['rpid']))

        refined: Dict[str, str] = {}
        items = list(groups.values())
        for start in range(0, len(items), self.REFINE_BATCH_SIZE):
            batch = items[start:start + self.REFINE_BATCH_SIZE]
            try:
                labels = await llm_label_batch(self.llm_client, [content for content, _ in batch], video_title)
            except (LLMError, ValueError, TypeError, KeyError) as exc:
                # json.JSONDecodeError 属于 ValueError；失败后不再请求剩余批次，未复核评论保留规则标签。
                logger.warning("评论 AI 复核失败，剩余评论保留规则标签 bvid=%s: %s", bvid, exc)
                break
            for (_, rpids), label in zip(batch, labels):
                if label:
                    refined.update(dict.fromkeys(rpids, label))
        return refined

    @staticmethod
    def _apply_sentiment_results(comments: List[Dict[str, Any]], sentiment_result: Dict[str, Any]) -> None:
        """将情感分析结果按评论 ID 回写，保证后续统计读取到真实标签。

        Args:
            comments: 原始评论字典列表，将在原地补充 sentiment 等字段。
            sentiment_result: SentimentAnalyzer.analyze_batch 返回的分析结果。

        Returns:
            None: 本函数原地更新评论列表。
        """
        analyses = sentiment_result.get('analyzed_comments', []) if sentiment_result else []
        analysis_by_rpid = {str(item.get('rpid')): item for item in analyses if item.get('rpid') is not None}
        for comment in comments:
            analysis = analysis_by_rpid.get(str(comment.get('rpid')))
            if not analysis:
                continue
            comment['sentiment'] = analysis.get('sentiment') or 'neutral'
            # 内存字典供当次可视化/预警参考规则置信度；库里同名的 sentiment_score 仅由 _persist_refined_labels 写入。
            comment['sentiment_score'] = analysis.get('confidence', 0)
            comment['matched_keywords'] = analysis.get('matched_keywords', {})

    @staticmethod
    def _empty_visualization_data() -> Dict[str, Any]:
        """返回字段完整的空大屏数据，供无数据状态稳定渲染。

        Returns:
            dict: 所有图表和列表均可直接消费的空结构。
        """
        return {
            'sentiment_distribution': {},
            'date_comment_counts': [],
            'dedup_statistics': {
                'before_count': 0,
                'after_count': 0,
                'removed_count': 0,
                'reasons': {
                    'same_user_repeat': 0,
                    'cross_user_aggregation': 0,
                    'fuzzy_similarity': 0,
                    'time_window_hotspot': 0,
                },
            },
            'top10_voice_comments': [],
        }

    def _build_visualization_data(self, raw_comments: List[Dict[str, Any]], processed_comments: List[Dict[str, Any]], dedup_result: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """构造前端大屏所需的情感、日期、去重和 Top10 统计结构。"""
        # 日期字段可能是 datetime、时间戳或字符串，统一截取自然日。
        date_counts: Dict[str, int] = {}
        for comment in raw_comments:
            value = comment.get('ctime')
            day = value.date().isoformat() if isinstance(value, datetime) else str(value or '')[:10]
            if day:
                date_counts[day] = date_counts.get(day, 0) + 1
        details = dedup_result or {}
        reasons = {
            'same_user_repeat': len(details.get('user_duplicates', [])),
            'cross_user_aggregation': len(details.get('cross_user_groups', [])),
            'fuzzy_similarity': len(details.get('fuzzy_groups', [])),
            'time_window_hotspot': len(details.get('time_hotspots', [])),
        }
        # 声量分同时考虑点赞与跨用户复读权重，确保“高声量”不退化为单纯点赞榜。
        def voice_score(item: Dict[str, Any]) -> int:
            """计算单条评论的展示声量分。"""
            likes = int(item.get('like', 0) or 0)
            weight = max(1, int(item.get('voice_weight', item.get('duplicate_count', 1)) or 1))
            return likes + (weight - 1) * 10

        top10 = sorted(processed_comments, key=voice_score, reverse=True)[:10]
        return {
            'sentiment_distribution': self._sentiment_counts(raw_comments),
            'date_comment_counts': [{'date': day, 'count': date_counts[day]} for day in sorted(date_counts)],
            'dedup_statistics': {
                'before_count': len(raw_comments),
                'after_count': len(processed_comments),
                'removed_count': max(0, len(raw_comments) - len(processed_comments)),
                'reasons': reasons,
            },
            'top10_voice_comments': [self._serialize_comment(item) for item in top10],
        }

    @staticmethod
    def _sentiment_counts(comments: List[Dict[str, Any]]) -> Dict[str, int]:
        """统计评论情感标签，未知标签归入 neutral。"""
        counts: Dict[str, int] = {}
        for comment in comments:
            label = comment.get('sentiment') or 'neutral'
            counts[label] = counts.get(label, 0) + 1
        return counts

    @staticmethod
    def _serialize_comment(comment: Dict[str, Any]) -> Dict[str, Any]:
        """提取高声量评论字段，并生成前端可解释的清洗结论。

        Args:
            comment: 去重处理后的评论字典。

        Returns:
            dict: 包含内容、点赞、情感、声量分与清洗原因的安全字段。
        """
        weight = max(1, int(comment.get('voice_weight', comment.get('duplicate_count', 1)) or 1))
        likes = int(comment.get('like', 0) or 0)
        duplicate_type = comment.get('duplicate_type')
        voice_type = comment.get('voice_type')
        if voice_type == 'cross_user_same':
            cleaning_reason = f'跨用户同内容聚合，合并 {weight} 条声量'
        elif duplicate_type == 'user_repeat':
            cleaning_reason = f'同用户重复评论折叠，保留 1 条代表'
        elif duplicate_type == 'fuzzy_similar':
            cleaning_reason = '相似内容去重，保留互动更高的代表评论'
        elif comment.get('is_duplicate'):
            cleaning_reason = '历史去重标记，保留代表评论'
        else:
            cleaning_reason = '唯一内容，清洗后保留'
        return {
            'rpid': comment.get('rpid'),
            'uname': comment.get('uname') or '匿名用户',
            'content': comment.get('content') or '',
            'like': likes,
            'ctime': comment.get('ctime'),
            'voice_weight': weight,
            'voice_score': likes + (weight - 1) * 10,
            'sentiment': comment.get('sentiment') or 'neutral',
            'cleaning_reason': cleaning_reason,
        }
