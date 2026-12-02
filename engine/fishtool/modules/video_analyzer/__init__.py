"""
视频拆解与复刻工作台模块。
"""
from .rules import DEFAULT_RULES, get_default_rules
from .service import VideoAnalysisService

__all__ = ["DEFAULT_RULES", "get_default_rules", "VideoAnalysisService"]
