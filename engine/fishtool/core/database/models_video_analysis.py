"""
视频拆解与复刻工作台数据模型。
"""
from datetime import datetime
from sqlalchemy import Boolean, Column, DateTime, Float, Integer, JSON, String, Text

from .base import Base


class VideoAnalysisTask(Base):
    """单条视频拆解任务与分析结果持久化表。"""

    __tablename__ = "video_analysis_tasks"

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_key = Column(String(64), unique=True, nullable=False, comment="对外唯一任务标识")
    bvid = Column(String(20), nullable=False, index=True, comment="B站BV号")
    page_num = Column(Integer, default=1, nullable=False, comment="分P序号(从1起)")
    source_url = Column(String(500), comment="用户原始输入或视频链接")

    title = Column(String(500), comment="视频标题")
    author = Column(String(100), comment="UP主昵称")
    mid = Column(Integer, comment="UP主UID")
    duration = Column(Integer, default=0, comment="视频总时长(秒)")
    cover = Column(String(500), comment="封面URL")

    rule_key = Column(String(64), nullable=False, default="bili_viral_replication", comment="拆解模板键")
    fps = Column(Float, nullable=False, default=2.0, comment="抽帧密度(fps)")
    max_duration_s = Column(Integer, nullable=False, default=600, comment="最大分析时长(秒)")

    status = Column(String(32), nullable=False, default="queued", comment="任务状态")
    progress = Column(Integer, nullable=False, default=0, comment="进度 0-100")
    stage_message = Column(String(300), default="", comment="当前阶段描述")
    data_adequacy = Column(String(64), default="", comment="数据充分度标记")

    metadata_json = Column(JSON, comment="视频互动指标与弹幕诊断JSON")
    timeline_json = Column(JSON, comment="分镜时间轴与画面/字幕拆解JSON")
    report_markdown = Column(Text, comment="完整运营拆解与复刻思路Markdown")
    replication_json = Column(JSON, comment="结构化复刻逻辑与剪辑思路JSON")

    frames_dir = Column(String(500), comment="关键帧缓存子目录名")
    frame_count = Column(Integer, default=0, comment="提取关键帧总数")
    storyboard_count = Column(Integer, default=0, comment="故事板网格图数量")
    token_used = Column(Integer, default=0, comment="累计消耗Token")
    error = Column(Text, comment="失败原因")

    created_at = Column(DateTime, default=datetime.now, nullable=False)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False)
    completed_at = Column(DateTime, nullable=True)


class VideoAnalysisRule(Base):
    """视频拆解规则模板（系统预设 + 用户自定义）。"""

    __tablename__ = "video_analysis_rules"

    id = Column(Integer, primary_key=True, autoincrement=True)
    rule_key = Column(String(64), unique=True, nullable=False, comment="规则唯一键")
    name = Column(String(120), nullable=False, comment="规则名称")
    description = Column(String(500), default="", comment="规则说明")
    prompt_template = Column(Text, nullable=False, comment="分析维度与输出结构模板")
    is_system = Column(Boolean, default=False, nullable=False, comment="是否系统预设")
    created_at = Column(DateTime, default=datetime.now, nullable=False)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False)
