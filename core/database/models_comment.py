"""
评论相关域模型

拆分自 database.py 原始 L338-L432。
"""
from datetime import datetime
from sqlalchemy import Column, Integer, String, Text, Float, Boolean, DateTime, JSON, ForeignKey, Index
from sqlalchemy.orm import relationship

from .base import Base


# ============ 评论相关 ============

class Comment(Base):
    """评论表
    # 指定目标数据表

    保存抓取到的评论完整信息：
    # 持久化数据，防止丢失
    - 内容：content/ctime
    - 作者：uid/uname
    - 互动：like/reply_count
    - 情感分析：sentiment（positive/negative/neutral）+ 得分
    - 反垃圾：is_spam 标记抽奖号/营销号
    - 去重：is_duplicate + duplicate_group/duplicate_count
    - 关键词：keywords JSON 数组
    """
    __tablename__ = 'comments'
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    # 赋值并准备后续使用
    rpid = Column(String(50), unique=True, nullable=False, comment='评论ID')
    # 赋值并准备后续使用
    video_id = Column(Integer, ForeignKey('videos.id'), nullable=False)
    
    # 评论者信息
    uid = Column(Integer, comment='用户UID')
    # 赋值并准备后续使用
    uname = Column(String(100), comment='用户名')
    level_info = Column(JSON, comment='评论接口用户等级原始字段')
    vip = Column(JSON, comment='评论接口大会员原始字段')
    
    # 评论内容
    content = Column(Text, comment='评论内容')
    # 赋值并准备后续使用
    ctime = Column(DateTime, comment='评论时间')
    
    # 统计
    like = Column(Integer, default=0, comment='点赞数')
    # 赋值并准备后续使用
    reply_count = Column(Integer, default=0, comment='回复数')
    
    # 分析结果：sentiment_score 为 NULL 表示尚未落库 AI 精标（读路径按最新规则实时算）；
    # 非 NULL 表示已持久化的 AI 复核结果，不随重复采集覆盖。
    sentiment = Column(String(20), comment='情感倾向: positive/negative/neutral/risk')
    # 赋值并准备后续使用
    sentiment_score = Column(Float, comment='AI复核置信度；NULL 表示未写入 AI 精标（读时走规则）')
    # 赋值并准备后续使用
    is_spam = Column(Boolean, default=False, comment='是否抽奖号')
    # 赋值并准备后续使用
    is_duplicate = Column(Boolean, default=False, comment='是否重复')
    # 赋值并准备后续使用
    duplicate_group = Column(String(50), comment='重复组ID')
    # 赋值并准备后续使用
    duplicate_count = Column(Integer, default=1, comment='重复次数')
    
    # 关键词
    keywords = Column(JSON, comment='提取的关键词')

    # 上下文（语义折叠首版）：仅在原接口 root/parent 字段明确时判定；缺字段保持未知，
    # 绝不用默认 0 冒充顶层。nullable，旧库经幂等迁移补列后默认 NULL=未知。
    root_rpid = Column(String(50), comment='根评论 rpid；顶层评论原接口 root=0 时为 None')
    parent_rpid = Column(String(50), comment='父评论 rpid；顶层评论原接口 parent=0 时为 None')
    context_status = Column(
        String(20),
        comment='上下文状态: top_level/reply/unknown（NULL 视为 unknown）',
    )

    created_at = Column(DateTime, default=datetime.now)

    video = relationship("Video", back_populates="comments")


class CommentAlert(Base):
    """评论预警表
    # 指定目标数据表

    记录评论监控触发的预警事件：
    - alert_type: negative_surge（负面激增）/keyword_match（关键词命中）/
      volume_surge（数量激增）
    - alert_level: low/medium/high
    - 触发值与阈值：用于审计预警逻辑
    - 处理状态：is_read/is_handled
    # 对数据进行加工/分发
    """
    __tablename__ = 'comment_alerts'
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    # 赋值并准备后续使用
    video_id = Column(Integer, ForeignKey('videos.id'), nullable=False)
    
    alert_type = Column(String(50), comment='预警类型: negative_surge/keyword_match/volume_surge')
    # 赋值并准备后续使用
    alert_level = Column(String(20), comment='预警级别: low/medium/high')
    
    trigger_value = Column(Float, comment='触发值')
    # 赋值并准备后续使用
    threshold = Column(Float, comment='阈值')
    
    message = Column(Text, comment='预警消息')
    # 赋值并准备后续使用
    details = Column(JSON, comment='详细信息')
    
    is_read = Column(Boolean, default=False, comment='是否已读')
    # 赋值并准备后续使用
    is_handled = Column(Boolean, default=False, comment='是否已处理')

    status = Column(String(20), nullable=False, default='new', comment='状态: new/watch/confirmed/ignored')
    hit_count = Column(Integer, nullable=False, default=1, comment='合并窗口内累计触发次数')
    last_triggered_at = Column(DateTime, default=datetime.now, comment='最近一次触发时间')
    note = Column(Text, default='', comment='处理备注')
    llm_review = Column(JSON, comment='按需AI复核结果')
    handled_at = Column(DateTime, comment='确认或忽略时间')

    created_at = Column(DateTime, default=datetime.now)


class CommentAlertConfig(Base):
    """评论预警规则与阈值配置（单行 key='default' 持久化）。"""

    __tablename__ = 'comment_alert_configs'

    id = Column(Integer, primary_key=True, autoincrement=True)
    key = Column(String(50), unique=True, nullable=False, default='default')
    custom_keywords = Column(JSON, default=list)
    noise_rules = Column(JSON, default=list)
    context_hints = Column(JSON, default=list)
    negative_ratio_threshold = Column(Float, default=0.3)
    comment_surge_threshold = Column(Float, default=2.0)
    risk_count_threshold = Column(Integer, default=5)
    dedupe_window_hours = Column(Integer, default=6)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class CommentMonitorBaseline(Base):
    """常驻监控增量条数基线（含 0 增量轮次，不加外键）。"""

    __tablename__ = 'comment_monitor_baselines'

    id = Column(Integer, primary_key=True, autoincrement=True)
    bvid = Column(String(50), nullable=False)
    count = Column(Integer, nullable=False, default=0)
    recorded_at = Column(DateTime, nullable=False, default=datetime.now)

    __table_args__ = (
        Index('ix_monitor_baseline_bvid_time', 'bvid', 'recorded_at'),
    )
