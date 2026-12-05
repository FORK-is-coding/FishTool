"""桌宠「功能模块」菜单的页面清单与网页侧栏一致（desktop/web_pages.py ↔ index.html）。

只读模板文本，不 import Qt；CI（不装 PySide6）也会跑，网页侧栏改动时能及时发现桌宠菜单没跟上。
"""
from __future__ import annotations

import re
from pathlib import Path

from desktop.web_pages import WEB_PAGE_GROUPS, WEB_PAGE_IDS

INDEX = Path(__file__).resolve().parents[1] / "web" / "frontend" / "templates" / "index.html"
_ITEM = re.compile(
    r'<a href="#(?P<page>[\w-]+)" class="nav-item[^"]*" data-page="(?P=page)">.*?'
    r'<span class="nav-label">(?P<label>[^<]+)<b>(?P<no>\d+)</b></span>',
    re.S,
)


def _sidebar_groups() -> list[tuple[tuple[str, str, str], ...]]:
    """按 .nav-divider 切分侧栏，返回每组的 (page, no, label)。"""
    html = INDEX.read_text(encoding="utf-8")
    nav = re.search(r'<nav class="nav-menu">(.*?)</nav>', html, re.S)
    assert nav, "index.html 里找不到侧栏 .nav-menu"
    chunks = re.split(r'<span class="nav-divider"[^>]*></span>', nav.group(1))
    return [tuple((m["page"], m["no"], m["label"].strip()) for m in _ITEM.finditer(chunk)) for chunk in chunks]


def test_pet_module_menu_matches_sidebar():
    """页面 id、编号、名称、顺序与分组都和侧栏一致。"""
    expected = [tuple(tuple(item) for item in group) for group in WEB_PAGE_GROUPS]
    assert _sidebar_groups() == expected


def test_page_ids_are_plain_identifiers():
    """页面 id 只含小写字母和连字符，主窗口据此拼 navigateTo 调用。"""
    assert WEB_PAGE_IDS
    for page in WEB_PAGE_IDS:
        assert re.fullmatch(r"[a-z][a-z-]*", page), page
