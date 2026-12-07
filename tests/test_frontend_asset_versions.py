"""前端静态资源缓存与引用不变量契约。

只守护真正防止线上事故的三条通用不变量，不再把历史 `?v=` 后缀链写死：
1. 每个业务 JS / CSS 在 `index.html` 中只引用一次（避免新旧两份同时加载互踩）；
2. 每个业务 JS / CSS 都带非空 `?v=` 版本参数，配合 `Cache-Control: no-cache` 做缓存穿透；
3. `index.html` 引用的每个 `/static/*` 本地文件在磁盘上真实存在（防拼写或删改后 404）。
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import re

_FRONTEND = Path(__file__).resolve().parents[1] / "web" / "frontend"
INDEX_HTML = _FRONTEND / "templates" / "index.html"
_STATIC = _FRONTEND / "static"

# 仅第三方预打包库允许不带 ?v=（不随业务版本修改）；其余业务 JS/CSS 必须带 ?v=。
_VERSIONLESS_ALLOWED = {"/static/vendor/echarts.min.js"}


def _html() -> str:
    return INDEX_HTML.read_text(encoding="utf-8")


def _asset_refs() -> list[tuple[str, str]]:
    """提取 index.html 中所有 <link rel="stylesheet"> 和 <script src="/static/..."> 引用。"""
    html = _html()
    css = re.findall(r'<link\s+[^>]*href="(/static/[^"?]+\.css)(?:\?v=([^"]*))?"', html)
    js = re.findall(r'<script\s+[^>]*src="(/static/[^"?]+\.js)(?:\?v=([^"]*))?"', html)
    return css + js


def test_each_static_asset_is_referenced_once() -> None:
    """每个 /static/*.css 与 /static/*.js 在 index.html 中只能出现一次，避免合并冲突双加载。"""
    refs = _asset_refs()
    assert refs, "index.html 未匹配到任何 /static/ 资源引用"
    counts = Counter(path for path, _ in refs)
    duplicates = {path: count for path, count in counts.items() if count > 1}
    assert not duplicates, f"index.html 存在重复引用的静态资源: {duplicates}"


def test_business_assets_carry_nonempty_version_query() -> None:
    """所有业务 JS/CSS 必须带非空 ?v= 参数，确保发版后浏览器/打包壳刷新缓存。"""
    missing_ver = [
        path for path, version in _asset_refs()
        if path not in _VERSIONLESS_ALLOWED and not version.strip()
    ]
    assert not missing_ver, f"以下静态资源缺少非空 ?v= 参数: {missing_ver}"


def test_all_referenced_static_files_exist_on_disk() -> None:
    """index.html 引用的所有 /static/* 路径（含 data-three / data-logo）必须真实存在。"""
    raw_paths = set(re.findall(r'(/static/[^"\s?]+)', _html()))
    missing = sorted(
        p for p in raw_paths
        if not (_STATIC / p[len("/static/"):]).is_file()
    )
    assert not missing, f"index.html 引用了不存在的静态文件: {missing}"
