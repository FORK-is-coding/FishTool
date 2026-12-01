"""10 创作工作台：站外热点雷达、多视频横向对比、创作 Brief。"""
from .brief import BriefConflict, BriefService
from .comparison import ComparisonService, build_matrix
from .prefs import PreferenceStore, normalize_prefs
from .radar import RadarCooldown, RadarService, match_keywords

__all__ = [
    "BriefConflict", "BriefService",
    "ComparisonService", "build_matrix",
    "PreferenceStore", "normalize_prefs",
    "RadarCooldown", "RadarService", "match_keywords",
]
