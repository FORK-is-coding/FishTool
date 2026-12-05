"""主界面功能模块页清单：桌宠「功能模块」菜单与主窗口切页共用。

顺序、编号、分组与 ``web/frontend/templates/index.html`` 侧栏的 ``.nav-item`` / ``.nav-divider`` 一致，
``tests/test_web_pages_nav_contract.py`` 会逐项比对；侧栏增删页面或改名时同步这里。
本模块不 import Qt，CI（不装 PySide6）也能跑这条契约测试。
"""
from __future__ import annotations

from typing import NamedTuple


class WebPage(NamedTuple):
    """一个可跳转的主界面页面。"""

    #: 侧栏 ``data-page``，也是前端 ``navigateTo()`` 的参数。
    page: str
    #: 侧栏编号（00–10）。
    no: str
    #: 侧栏名称。
    label: str


#: 按侧栏分隔线分组。
WEB_PAGE_GROUPS: tuple[tuple[WebPage, ...], ...] = (
    (
        WebPage("welcome", "00", "欢迎"),
        WebPage("hotspot", "01", "热点发现"),
        WebPage("comment", "02", "评论监控"),
    ),
    (
        WebPage("config", "03", "配置"),
    ),
    (
        WebPage("analysis", "04", "头部UP拆解"),
        WebPage("self-diagnosis", "05", "账号自诊"),
        WebPage("lottery", "06", "抽奖工具"),
        WebPage("video-analysis", "07", "视频拆解"),
        WebPage("creator-lab", "08", "创作工作台"),
    ),
    (
        WebPage("logs", "09", "日志"),
        WebPage("usage", "10", "使用说明"),
    ),
)

#: 主窗口只接受这些页面 id，不把任意字符串拼进 runJavaScript。
WEB_PAGE_IDS: frozenset[str] = frozenset(item.page for group in WEB_PAGE_GROUPS for item in group)
