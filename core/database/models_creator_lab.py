"""10 创作工作台（站外热点雷达 / 多视频横向对比 / 创作 Brief）数据模型。

全部是新表，由 ``Base.metadata.create_all`` 自动创建，不改动任何已有表结构。
"""
from datetime import datetime

from sqlalchemy import Column, DateTime, Index, Integer, JSON, String, Text

from .base import Base


class CreatorRadarSnapshot(Base):
    """站外热点雷达：一次抓取一个来源存一条快照（只存观测事实）。"""

    __tablename__ = "creator_radar_snapshots"

    id = Column(Integer, primary_key=True, autoincrement=True)
    snapshot_id = Column(String(64), unique=True, nullable=False, comment="快照唯一标识")
    source = Column(String(32), nullable=False, comment="来源：weibo/baidu/zhihu/douyin/bilibili")
    status = Column(String(16), nullable=False, default="ok", comment="ok / failed / skipped")
    message = Column(String(300), default="", comment="失败或跳过原因")
    items_json = Column(JSON, comment="[{rank,title,hot_value,url,label}]，最多 100 条")
    item_count = Column(Integer, default=0, nullable=False)
    captured_at = Column(DateTime, default=datetime.now, nullable=False, index=True)

    __table_args__ = (Index("ix_creator_radar_source_time", "source", "captured_at"),)


class CreatorComparison(Base):
    """多视频横向对比报告。"""

    __tablename__ = "creator_comparisons"

    id = Column(Integer, primary_key=True, autoincrement=True)
    comparison_key = Column(String(64), unique=True, nullable=False)
    title = Column(String(200), default="", comment="报告标题")
    task_keys_json = Column(JSON, nullable=False, comment="参与对比的 09 拆解任务 task_key 列表")
    matrix_json = Column(JSON, comment="本地计算的指标矩阵")
    insights_json = Column(JSON, comment="LLM 结论：共性 / 差异 / 建议")
    report_markdown = Column(Text, comment="Markdown 报告")
    generated_by = Column(String(16), default="llm", nullable=False, comment="llm / matrix_only")
    status = Column(String(16), default="completed", nullable=False, comment="completed / failed")
    error = Column(Text, comment="失败原因")
    token_used = Column(Integer, default=0, nullable=False)
    created_at = Column(DateTime, default=datetime.now, nullable=False, index=True)


class CreatorPlan(Base):
    """创作 Brief：选题角度、标题、钩子、段落骨架等结构化方案。"""

    __tablename__ = "creator_plans"

    id = Column(Integer, primary_key=True, autoincrement=True)
    brief_key = Column(String(64), unique=True, nullable=False)
    title = Column(String(200), nullable=False, comment="Brief 标题（选题）")
    source_type = Column(String(20), nullable=False, comment="radar / video_task / comparison / manual")
    source_ref_json = Column(JSON, comment="来源引用（快照条目 / task_key / comparison_key）")
    inputs_json = Column(JSON, comment="生成参数：目标、时长、补充要求、账号定位快照")
    brief_json = Column(JSON, comment="结构化 Brief")
    report_markdown = Column(Text, comment="Markdown 版 Brief")
    generated_by = Column(String(16), default="llm", nullable=False, comment="llm / template")
    status = Column(String(16), default="draft", nullable=False, comment="draft / adopted / archived")
    topic_id = Column(Integer, nullable=True, comment="存入选题库后的 topics.id")
    revision = Column(Integer, default=1, nullable=False, comment="乐观锁版本号，每次编辑 +1")
    token_used = Column(Integer, default=0, nullable=False)
    created_at = Column(DateTime, default=datetime.now, nullable=False, index=True)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False)


class CreatorPreference(Base):
    """创作工作台偏好：雷达关键词、启用来源、账号定位。"""

    __tablename__ = "creator_preferences"

    id = Column(Integer, primary_key=True, autoincrement=True)
    key = Column(String(64), unique=True, nullable=False)
    value_json = Column(JSON, nullable=False)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False)
