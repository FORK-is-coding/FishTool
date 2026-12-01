"""创作工作台偏好：雷达关键词、启用来源、账号定位。

偏好存 ``creator_preferences``（key → JSON），读取时总是经过 :func:`normalize_prefs`，
保证字段齐全、长度受限；写入前同样规整，非法值直接丢弃而不是报错（前端表单友好）。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List

from core.database import CreatorPreference, get_session

PREF_KEY = "creator_lab"

#: 雷达支持的全部来源（顺序即界面列顺序）。
RADAR_SOURCES = ("bilibili", "weibo", "baidu", "zhihu", "douyin")

MAX_KEYWORDS_PER_GROUP = 50
MAX_KEYWORD_LEN = 30
_PROFILE_LIMITS = {
    "name": 60,       # 账号名
    "track": 60,      # 赛道 / 分区
    "audience": 200,  # 目标受众
    "style": 200,     # 内容风格
    "taboo": 300,     # 禁区（不碰的话题、措辞）
}

#: 默认启用的来源：抖音热榜接口是旧版公开接口，可用性不稳定，默认关闭，用户可手动开启。
DEFAULT_SOURCES = ("bilibili", "weibo", "baidu", "zhihu")

DEFAULT_PREFS: Dict[str, Any] = {
    "keywords": {"mine": [], "track": [], "competitor": []},
    "sources": list(DEFAULT_SOURCES),
    "profile": {key: "" for key in _PROFILE_LIMITS},
}


def _clean_keywords(raw: Any) -> List[str]:
    """关键词去空白、去重（大小写不敏感）、截断长度与数量。"""
    if isinstance(raw, str):
        raw = raw.replace("，", ",").replace("\n", ",").split(",")
    if not isinstance(raw, list):
        return []
    seen = set()
    out: List[str] = []
    for item in raw:
        word = str(item or "").strip()[:MAX_KEYWORD_LEN]
        if not word or word.lower() in seen:
            continue
        seen.add(word.lower())
        out.append(word)
        if len(out) >= MAX_KEYWORDS_PER_GROUP:
            break
    return out


def normalize_prefs(raw: Any) -> Dict[str, Any]:
    """把任意输入规整为完整偏好结构。"""
    data = raw if isinstance(raw, dict) else {}
    keywords = data.get("keywords") if isinstance(data.get("keywords"), dict) else {}
    sources_raw = data.get("sources")
    if isinstance(sources_raw, list):
        sources = [s for s in RADAR_SOURCES if s in {str(x) for x in sources_raw}]
    else:
        sources = list(DEFAULT_SOURCES)
    profile_raw = data.get("profile") if isinstance(data.get("profile"), dict) else {}
    profile = {key: str(profile_raw.get(key) or "").strip()[:limit] for key, limit in _PROFILE_LIMITS.items()}
    return {
        "keywords": {group: _clean_keywords(keywords.get(group)) for group in ("mine", "track", "competitor")},
        "sources": sources,
        "profile": profile,
    }


class PreferenceStore:
    """偏好读写（单行 JSON）。"""

    def __init__(self, session_factory: Callable[[], Any] = get_session) -> None:
        self._session_factory = session_factory

    def load(self) -> Dict[str, Any]:
        db = self._session_factory()
        try:
            row = db.query(CreatorPreference).filter(CreatorPreference.key == PREF_KEY).first()
            return normalize_prefs(row.value_json if row is not None else DEFAULT_PREFS)
        finally:
            db.close()

    def save(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        """按顶层键合并后整体规整保存；未出现的顶层键保持原值。"""
        current = self.load()
        merged = dict(current)
        for key in ("keywords", "sources", "profile"):
            if key in patch:
                if key in ("keywords", "profile") and isinstance(patch[key], dict):
                    merged[key] = dict(current[key], **patch[key])
                else:
                    merged[key] = patch[key]
        value = normalize_prefs(merged)
        db = self._session_factory()
        try:
            row = db.query(CreatorPreference).filter(CreatorPreference.key == PREF_KEY).first()
            if row is None:
                db.add(CreatorPreference(key=PREF_KEY, value_json=value))
            else:
                row.value_json = value
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
        return value
