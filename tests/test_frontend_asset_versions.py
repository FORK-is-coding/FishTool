"""前端静态资源缓存版本号契约。

修复 PR 按约定不改 ``?v=``，由版本号 PR 在最后统一追加后缀，
确保打包版 / 已打开过页面的浏览器加载新资源。

- ``-fix20261027``：PR-04/07/08/09/13/14/24/25 改动过的脚本；
- ``-fix20261030``：本轮改动过的脚本与样式表；
- ``-ui20261101``：前端视觉改版 PR（C+ 白色档案）改动过的脚本与全部样式表；
- ``-v029ui20261101``：桌面端 UI 对齐 + v0.2.9 PR 改动过的脚本与样式表；
- ``-v030``：v0.3.0 PR（版本号与 AGPL-3.0 声明）改动过的脚本；
- ``-v031``：v0.3.1 PR（开场 BUILD 号）改动过的脚本；
- ``-v035``：v0.3.5（前端版本号与开场 BUILD 号）改动过的脚本，必须是 ``app.intro.js`` 最后一段后缀；
- ``-budget20261104``：语义折叠预算模式 / 停止报告 / 预估时间一轮改动的资源；
- ``-flexgap20261105``：给语义预算模式补 flex gap 兜底，``style.flexgap.css`` 追加；
- ``-fix20261107``：文件最后一次修改晚于其 ``?v=`` 最后一次修改的脚本（含之前版本号 PR 漏追加的，#92）。
- ``-commentmode20261109``：抽奖视频评论采集方式（常规 / 楼中楼）改过的脚本与样式表，必须是这两个文件的最后一段后缀。
- ``-dark20261115``：暗色主题 PR（灯泡按钮、暗色变量化与图表联动）改过的资源；在它之前的历史后缀全部保留。
- ``-video20261201``：07 视频拆解 PR 改过的 app.core.js（新增页码）；新增的两个资源以 ``video`` 开头。
- ``-navcue20261202``：窄窗口侧栏滚动与悬停交互 PR（#166）改过的资源。
- ``-v036``：v0.3.6 版本号提交，给开场 BUILD 号所在的 ``app.intro.js`` 和自上次追加后缀以来内容又改过的资源统一追加，
  必须是这些资源的最后一段后缀。
"""
from pathlib import Path
import re

INDEX_HTML = Path(__file__).resolve().parents[1] / "web" / "frontend" / "templates" / "index.html"
BUMPED_SCRIPTS = ("app.core.js", "app.hotspot.js", "app.events.js", "app.up.js", "app.auth.js", "app.lottery.js")
BUMPED_1030 = {
    "js": ("app.core.js", "app.lottery.js", "app.auth.js", "app.config.js", "app.ui.js", "app.hotspot.js"),
    "css": ("style.hotspot.css", "style.modal.css"),
}
BUMPED_UI_1101 = {
    "js": ("app.core.js", "app.auth.js", "app.hotspot.js", "app.up.js", "app.comment.js"),
    "css": (
        "style.lottery.css", "style.resident.css", "style.base.css", "style.pages.css", "style.log.css",
        "style.config.css", "style.comment.css", "style.up.css", "style.modal.css", "style.responsive.css",
        "style.logviewer.css", "style.help.css", "style.hotspot.css", "style.flexgap.css",
    ),
}
BUMPED_V029 = {
    "js": ("app.ui.js", "app.auth.js", "app.lottery.js", "app.intro.js"),
    "css": ("style.base.css", "style.modal.css", "style.flexgap.css"),
}
# v0.3.0 PR：开场 BUILD 号与启动公告里的开源协议名称，两个脚本追加 -v030。
BUMPED_V030 = {
    "js": ("app.intro.js", "app.notice.js"),
}
# v0.3.1 PR：开场 BUILD 号改为 0.3.1，app.intro.js 追加 -v031。
BUMPED_V031 = {
    "js": ("app.intro.js",),
}
# v0.3.5：前端与开场 BUILD 号改为 0.3.5，app.intro.js 追加 -v035。
BUMPED_V035 = {
    "js": ("app.intro.js",),
}
# flex gap 兜底补漏 PR：style.flexgap.css 新增语义预算模式两条规则，追加 -flexgap20261105。
BUMPED_FLEXGAP_1105 = {
    "css": ("style.flexgap.css",),
}
# 语义折叠（可逆）PR：新增 app.comment.semantic.js / style.comment.semantic.css，并给
# app.comment.js 追加 -semantic20261102 后缀（挂入当前 BV 钩子，老缓存必须失效重新加载）。
BUMPED_SEMANTIC = {
    "js": ("app.comment.js",),
}
# 语义折叠预算模式 / 停止报告 / 预估时间 PR：给三个语义资源统一追加 -budget20261104，
# 否则打包版与已打开过页面的浏览器会继续使用旧缓存的面板脚本与样式。
BUMPED_BUDGET = {
    "js": ("app.comment.semantic.js", "app.comment.js"),
    "css": ("style.comment.semantic.css",),
}
# 20261107：文件最后一次修改晚于它的 ?v= 最后一次修改的脚本，统一追加 -fix20261107（#92）。
# 其中一部分是版本号 PR 之后才改的，另一部分在版本号 PR 之前就改了、但那次没追加：
# - app.config.js：单次输出上限输入框与 saveLLMMaxTokens（#76，晚于版本号 PR #71/#72），
#   以及每日上限保存（#61，版本号 PR 漏追加）；旧缓存下点“保存输出上限”会报 saveLLMMaxTokens is not defined。
# - app.hotspot.js / app.events.js / app.lottery.js：展示后端 warning 与每日上限提示（#62，
#   早于版本号 PR #71/#72，但那两次只覆盖了语义与 intro 资源，漏了它们）。
# - app.comment.semantic.js：预计剩余时间的毫秒换算与对时（#90，本分支）。
BUMPED_FIX_1107 = {
    "js": ("app.config.js", "app.hotspot.js", "app.events.js", "app.lottery.js",
           "app.comment.semantic.js"),
}
# 抽奖视频评论采集方式 PR：常规 / 楼中楼选择栏与模式相关文案，两个抽奖资源追加 -commentmode20261109。
BUMPED_COMMENTMODE = {
    "js": ("app.lottery.js",),
    "css": ("style.lottery.css",),
}

# 暗色主题 PR：灯泡按钮 + 全站暗色变量化（14 个样式表）与三份图表脚本的联动改动，
# 统一追加 -dark20261115（只追加，不改历史后缀）。
# style.flexgap.css / style.responsive.css / style.help.css / style.intro.css 本轮未改，不追加。
BUMPED_DARK = {
    "js": ("app.comment.js", "app.hotspot.js", "app.up.js"),
    "css": (
        "style.base.css", "style.pages.css", "style.comment.css", "style.comment.semantic.css",
        "style.config.css", "style.hotspot.css", "style.lottery.css", "style.lottery.patrol.css",
        "style.modal.css", "style.log.css", "style.logviewer.css", "style.resident.css", "style.notice.css",
        "style.up.css",
    ),
}

# AI 伪人巡检：只新增独立资源，不修改任何已有 JS/CSS 的 ?v=（避免触发历史后缀链）。
NEW_PATROL = {"js": ("app.lottery.patrol.js",), "css": ("style.lottery.patrol.css",)}

# 暗色主题：只新增独立脚本与静态纹理，不涉及既有资源的重命名。
NEW_DARK = {"js": ("app.theme.js",)}

# 07 视频拆解 PR：app.core.js 新增 video-analysis 页码（PAGE_EN / PAGE_NO），追加 -video20261201；
# 新增独立资源 app.video_analysis.js / style.video_analysis.css，?v= 以 video 开头。
BUMPED_VIDEO_1201 = {"js": ("app.core.js",)}
NEW_VIDEO_ANALYSIS = {"js": ("app.video_analysis.js",), "css": ("style.video_analysis.css",)}

# 08 创作工作台 PR：新增独立资源；侧栏把日志 / 使用说明挪到最后，app.core.js 页码表改动，追加 -creator20261201。
NEW_CREATOR_LAB = {"js": ("app.creator_lab.js",), "css": ("style.creator_lab.css",)}
BUMPED_CREATOR_1201 = {"js": ("app.core.js",)}

# 窄窗口侧栏滚动与悬停交互 PR（#166）：改动 style.base.css / style.video_analysis.css / style.creator_lab.css / app.core.js。
BUMPED_NAVCUE_1202 = {
    "js": ("app.core.js",),
    "css": ("style.base.css", "style.video_analysis.css", "style.creator_lab.css"),
}

# v0.3.6：开场 BUILD 号改为 0.3.6（app.intro.js），并给最后一次 ?v= 之后内容又改过的资源追加 -v036。
# 其中大部分是 #167（页内分区、主从布局与新手引导）改的；app.lottery.patrol.js（#143）与
# app.video_analysis.js（07 视频拆解调整侧栏顺序）在之前的版本号提交里漏追加，这次一并补上。
BUMPED_V036 = {
    "js": (
        "app.core.js", "app.intro.js", "app.hotspot.js", "app.comment.js", "app.config.js", "app.up.js",
        "app.auth.js", "app.lottery.js", "app.ui.js", "app.comment.ops.js", "app.comment.semantic.js",
        "app.lottery.patrol.js", "app.video_analysis.js", "app.creator_lab.js", "app.notice.js",
    ),
    "css": (
        "style.base.css", "style.pages.css", "style.config.css", "style.comment.semantic.css",
        "style.comment.search.css", "style.up.css", "style.modal.css", "style.logviewer.css",
        "style.hotspot.css", "style.video_analysis.css", "style.creator_lab.css", "style.comment.ops.css",
        "style.flexgap.css",
    ),
}


def _versions(kind: str) -> dict:
    """返回 index.html 中 /static/<kind>/* 的 ?v= 版本号映射。"""
    html = INDEX_HTML.read_text(encoding="utf-8")
    return dict(re.findall(rf'/static/{kind}/([\w.]+\.{kind})\?v=([^"]+)"', html))


def test_fixed_scripts_carry_bumped_version() -> None:
    """20261027 一轮改过的脚本仍保留该轮后缀（后续轮次只在其后追加）。"""
    versions = _versions("js")
    for name in BUMPED_SCRIPTS:
        assert name in versions, f"index.html 未引用 {name}"
        assert "-fix20261027" in versions[name], f"{name} 版本号未更新: {versions[name]}"


def test_assets_changed_in_1030_carry_bumped_version() -> None:
    """20261030 一轮改过的脚本与样式表仍保留 -fix20261030 后缀（后续轮次只在其后追加）。"""
    for kind, names in BUMPED_1030.items():
        versions = _versions(kind)
        for name in names:
            assert name in versions, f"index.html 未引用 {name}"
            assert "-fix20261030" in versions[name], f"{name} 版本号未更新: {versions[name]}"


def test_assets_changed_in_ui_redesign_end_with_ui_suffix() -> None:
    """视觉改版 PR 改过的脚本与样式表都带 -ui20261101；没被后续轮次改过的仍以它结尾。"""
    later = (
        set(BUMPED_V029["js"]) | set(BUMPED_V029["css"]) | set(BUMPED_SEMANTIC["js"]) | set(BUMPED_V030["js"])
        | set(BUMPED_FLEXGAP_1105["css"]) | set(BUMPED_FIX_1107["js"])
        | set(BUMPED_COMMENTMODE["js"]) | set(BUMPED_COMMENTMODE["css"])
        | set(BUMPED_DARK["js"]) | set(BUMPED_DARK["css"])
        | set(BUMPED_VIDEO_1201["js"])
    )
    for kind, names in BUMPED_UI_1101.items():
        versions = _versions(kind)
        for name in names:
            assert name in versions, f"index.html 未引用 {name}"
            assert "-ui20261101" in versions[name], f"{name} 版本号未更新: {versions[name]}"
            if name not in later:
                assert versions[name].endswith("-ui20261101"), f"{name} 版本号未更新: {versions[name]}"


def test_assets_changed_in_v029_end_with_v029_suffix() -> None:
    """桌面端 UI 对齐 + v0.2.9 PR 改过的脚本与样式表都带 -v029ui20261101；没被 v0.3.0 改过的仍以它结尾。"""
    later = (set(BUMPED_V030["js"]) | set(BUMPED_FLEXGAP_1105["css"]) | set(BUMPED_FIX_1107["js"])
             | set(BUMPED_DARK["js"]) | set(BUMPED_DARK["css"]) | set(BUMPED_V036["js"]) | set(BUMPED_V036["css"]))
    later.add("app.ui.js")
    assert _versions("js")["app.ui.js"].endswith("-alert20261202-v036")
    for kind, names in BUMPED_V029.items():
        versions = _versions(kind)
        for name in names:
            assert name in versions, f"index.html 未引用 {name}"
            assert "-v029ui20261101" in versions[name], f"{name} 版本号未更新: {versions[name]}"
            if name not in later:
                assert versions[name].endswith("-v029ui20261101"), f"{name} 版本号未更新: {versions[name]}"


def test_assets_changed_in_v030_end_with_v030_suffix() -> None:
    """v0.3.0 PR 改过的脚本都带 -v030；没被 v0.3.1 / v0.3.6 改过的仍以它结尾（只追加，不改历史后缀）。"""
    versions = _versions("js")
    later = set(BUMPED_V031["js"]) | set(BUMPED_V036["js"])
    for name in BUMPED_V030["js"]:
        assert name in versions, f"index.html 未引用 {name}"
        assert "-v030" in versions[name], f"{name} 版本号未更新: {versions[name]}"
        if name not in later:
            assert versions[name].endswith("-v030"), f"{name} 版本号未更新: {versions[name]}"


def test_assets_changed_in_v031_end_with_v031_suffix() -> None:
    """v0.3.1 PR 改过的脚本保留 -v031，v0.3.5 在其后追加 -v035。"""
    versions = _versions("js")
    later = set(BUMPED_V035["js"])
    for name in BUMPED_V031["js"]:
        assert name in versions, f"index.html 未引用 {name}"
        assert "-v031" in versions[name], f"{name} 版本号未更新: {versions[name]}"
        if name not in later:
            assert versions[name].endswith("-v031"), f"{name} 版本号未更新: {versions[name]}"


def test_assets_changed_in_v035_end_with_v035_suffix() -> None:
    """v0.3.5 改过的脚本保留 -v035，v0.3.6 在其后追加 -v036。"""
    versions = _versions("js")
    later = set(BUMPED_V036["js"])
    for name in BUMPED_V035["js"]:
        assert name in versions, f"index.html 未引用 {name}"
        assert "-v035" in versions[name], f"{name} 版本号未更新: {versions[name]}"
        if name not in later:
            assert versions[name].endswith("-v035"), f"{name} 版本号未更新: {versions[name]}"


def test_assets_changed_in_v036_end_with_v036_suffix() -> None:
    """v0.3.6 追加的 -v036 是这些资源的最后一段后缀，前面的历史后缀原样保留。"""
    for kind, names in BUMPED_V036.items():
        versions = _versions(kind)
        for name in names:
            assert name in versions, f"index.html 未引用 {name}"
            assert versions[name].endswith("-v036"), f"{name} 版本号未更新: {versions[name]}"
            assert versions[name].count("-v036") == 1, f"{name} 重复追加: {versions[name]}"
    js_versions = _versions("js")
    assert js_versions["app.intro.js"].endswith("-v031-v035-v036")
    assert js_versions["app.core.js"].endswith("-navcue20261202-v036")
    assert js_versions["app.notice.js"].endswith("-v030-v036")
    assert _versions("css")["style.flexgap.css"].endswith("-flexgap20261105-v036")



def test_flexgap_fallback_patch_ends_with_its_suffix() -> None:
    """flex gap 兜底补漏 PR 改过的样式表带 -flexgap20261105（只追加，不改历史后缀），v0.3.6 在其后追加 -v036。
    style.flexgap.css 本身未被暗色主题轮改动，不追加 -dark20261115。"""
    versions = _versions("css")
    later = set(BUMPED_V036["css"])
    for name in BUMPED_FLEXGAP_1105["css"]:
        assert name in versions, f"index.html 未引用 {name}"
        assert "-v029ui20261101" in versions[name], f"{name} 版本号未更新: {versions[name]}"
        assert "-flexgap20261105" in versions[name], f"{name} 版本号未更新: {versions[name]}"
        assert "-dark20261115" not in versions[name], f"{name} 不应带暗色主题后缀: {versions[name]}"
        if name not in later:
            assert versions[name].endswith("-flexgap20261105"), f"{name} 版本号未更新: {versions[name]}"


def test_semantic_fold_assets_carry_bumped_version() -> None:
    """语义折叠 PR：app.comment.js 追加 -semantic20261102；新增脚本/样式表各引用一次且带 ?v=。"""
    js_versions = _versions("js")
    later = set(BUMPED_FIX_1107["js"]) | set(BUMPED_DARK["js"])
    for name in BUMPED_SEMANTIC["js"]:
        assert name in js_versions, f"index.html 未引用 {name}"
        assert "-semantic20261102" in js_versions[name], f"{name} 版本号未更新: {js_versions[name]}"
        if name not in later:
            assert js_versions[name].endswith("-semantic20261102-budget20261104"), \
                f"{name} 版本号未更新: {js_versions[name]}"
    # 新增的独立脚本 / 样式表：必须被引用且带独立 ?v=（老缓存失效）。
    assert js_versions.get("app.comment.semantic.js"), "index.html 未引用 app.comment.semantic.js"
    css_versions = _versions("css")
    assert css_versions.get("style.comment.semantic.css"), "index.html 未引用 style.comment.semantic.css"
    html = INDEX_HTML.read_text(encoding="utf-8")
    assert len(re.findall(r"/static/js/app\.comment\.search\.js\?v=commentsearch[\w-]+", html)) == 1
    assert len(re.findall(r"/static/css/style\.comment\.search\.css\?v=commentsearch[\w-]+", html)) == 1


def test_semantic_budget_assets_carry_bumped_version() -> None:
    """预算模式 / 停止报告 / 预估时间一轮：三个语义资源统一追加 -budget20261104；没被后续轮次改过的仍以它结尾。"""
    js_versions = _versions("js")
    css_versions = _versions("css")
    later = set(BUMPED_FIX_1107["js"]) | set(BUMPED_DARK["js"]) | set(BUMPED_DARK["css"])
    for name in BUMPED_BUDGET["js"]:
        assert name in js_versions, f"index.html 未引用 {name}"
        assert "-budget20261104" in js_versions[name], f"{name} 版本号未更新: {js_versions[name]}"
        if name not in later:
            assert js_versions[name].endswith("-budget20261104"), \
                f"{name} 版本号未更新: {js_versions[name]}"
    for name in BUMPED_BUDGET["css"]:
        assert name in css_versions, f"index.html 未引用 {name}"
        assert "-budget20261104" in css_versions[name], f"{name} 版本号未更新: {css_versions[name]}"
        if name not in later:
            assert css_versions[name].endswith("-budget20261104"), \
                f"{name} 版本号未更新: {css_versions[name]}"


def test_assets_changed_after_last_bump_end_with_1107_suffix() -> None:
    """#92：文件改动晚于其 ?v= 的脚本追加 -fix20261107（只追加，不改历史后缀）。"""
    versions = _versions("js")
    later = set(BUMPED_COMMENTMODE["js"]) | set(BUMPED_DARK["js"]) | set(BUMPED_V036["js"])
    for name in BUMPED_FIX_1107["js"]:
        assert name in versions, f"index.html 未引用 {name}"
        assert "-fix20261107" in versions[name], f"{name} 版本号未更新: {versions[name]}"
        if name not in later:
            assert versions[name].endswith("-fix20261107"), f"{name} 版本号未更新: {versions[name]}"
    # 历史后缀保留：不把旧后缀替换掉
    assert "-fix20261030" in versions["app.config.js"]
    assert "-budget20261104" in versions["app.comment.semantic.js"]


def test_lottery_comment_mode_assets_end_with_their_suffix() -> None:
    """抽奖评论采集方式 PR 改过的脚本与样式表以 -commentmode20261109 结尾（只追加，不改历史后缀）。"""
    later = set(BUMPED_DARK["js"]) | set(BUMPED_DARK["css"]) | set(BUMPED_V036["js"]) | set(BUMPED_V036["css"])
    for kind, names in BUMPED_COMMENTMODE.items():
        for name in names:
            assert "-commentmode20261109" in _versions(kind)[name], f"{name} 丢了历史后缀"
    for kind, names in BUMPED_COMMENTMODE.items():
        versions = _versions(kind)
        for name in names:
            assert name in versions, f"index.html 未引用 {name}"
            if name not in later:
                assert versions[name].endswith("-commentmode20261109"), f"{name} 版本号未更新: {versions[name]}"
    # 历史后缀保留
    assert "-fix20261107" in _versions("js")["app.lottery.js"]
    assert "-ui20261101" in _versions("css")["style.lottery.css"]


def test_dark_theme_assets_end_with_their_suffix() -> None:
    """暗色主题 PR 改过的资源保留 -dark20261115（后续 PR 只在其后追加）。"""
    later = (set(BUMPED_NAVCUE_1202["js"]) | set(BUMPED_NAVCUE_1202["css"])
             | set(BUMPED_V036["js"]) | set(BUMPED_V036["css"]))
    for kind, names in BUMPED_DARK.items():
        versions = _versions(kind)
        for name in names:
            assert name in versions, f"index.html 未引用 {name}"
            assert "-dark20261115" in versions[name], f"{name} 版本号未更新: {versions[name]}"
            if name not in later:
                assert versions[name].endswith("-dark20261115"), f"{name} 版本号未更新: {versions[name]}"
    # 历史后缀保留抽查：各资源仍含本轮之前的历史链
    css_versions = _versions("css")
    js_versions = _versions("js")
    assert "-ui20261101" in css_versions["style.base.css"]
    assert "-commentmode20261109" in css_versions["style.lottery.css"]
    assert "-budget20261104" in css_versions["style.comment.semantic.css"]
    assert "-semantic20261102-budget20261104" in js_versions["app.comment.js"]
    assert "-fix20261107" in js_versions["app.hotspot.js"]


def test_dark_theme_new_assets_have_version() -> None:
    """暗色主题新增脚本 app.theme.js 必须被引用一次且带 dark 前缀的 ?v=。"""
    html = INDEX_HTML.read_text(encoding="utf-8")
    for name in NEW_DARK["js"]:
        match = re.search(rf"/static/js/{re.escape(name)}\?v=([\w-]+)", html)
        assert match and match.group(1).startswith("dark"), name


def test_video_analysis_and_creator_lab_core_bumps() -> None:
    """app.core.js 依次带 -video20261201（07 视频拆解）与 -creator20261201（08 创作工作台），历史后缀全部保留。"""
    versions = _versions("js")
    for name in BUMPED_VIDEO_1201["js"] + BUMPED_CREATOR_1201["js"]:
        assert name in versions, f"index.html 未引用 {name}"
        assert "-video20261201-creator20261201" in versions[name], f"{name} 版本号未更新: {versions[name]}"
    assert versions["app.core.js"].startswith("progress-20261026-fix20261027-fix20261030-ui20261101")


def test_navcue_1202_assets_end_with_their_suffix() -> None:
    """PR #166 改动的静态资源带 -navcue20261202 后缀；没被 v0.3.6 再追加的仍以它结尾。"""
    later = set(BUMPED_V036["js"]) | set(BUMPED_V036["css"])
    for kind, names in BUMPED_NAVCUE_1202.items():
        versions = _versions(kind)
        for name in names:
            assert name in versions, f"index.html 未引用 {name}"
            assert "-navcue20261202" in versions[name], f"{name} 版本号未更新: {versions[name]}"
            if name not in later:
                assert versions[name].endswith("-navcue20261202"), f"{name} 版本号未更新: {versions[name]}"


def test_video_analysis_new_assets_have_version() -> None:
    """视频拆解新增脚本 / 样式表各引用一次，?v= 以 video 开头；样式表在 style.intro.css 之前，脚本在 app.ui.js 之后。"""
    html = INDEX_HTML.read_text(encoding="utf-8")
    for kind, names in NEW_VIDEO_ANALYSIS.items():
        for name in names:
            match = re.search(rf"/static/{kind}/{re.escape(name)}\?v=([\w-]+)", html)
            assert match and match.group(1).startswith("video"), name
    assert html.index("style.video_analysis.css") < html.index("style.intro.css")
    assert html.index("/static/js/app.ui.js") < html.index("/static/js/app.video_analysis.js")


def test_creator_lab_new_assets_have_version() -> None:
    """创作工作台新增脚本 / 样式表各引用一次，?v= 以 creator 开头；样式表在 style.intro.css 之前，脚本在 app.ui.js 之后。"""
    html = INDEX_HTML.read_text(encoding="utf-8")
    for kind, names in NEW_CREATOR_LAB.items():
        for name in names:
            match = re.search(rf"/static/{kind}/{re.escape(name)}\?v=([\w-]+)", html)
            assert match and match.group(1).startswith("creator"), name
    assert html.index("style.creator_lab.css") < html.index("style.intro.css")
    assert html.index("/static/js/app.ui.js") < html.index("/static/js/app.creator_lab.js")


def test_patrol_assets_have_version() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    for kind, names in (("js", NEW_PATROL["js"]), ("css", NEW_PATROL["css"])):
        for name in names:
            match = re.search(rf"/static/{kind}/{re.escape(name)}\?v=([\w-]+)", html)
            assert match and match.group(1).startswith("patrol"), name


def test_each_asset_is_referenced_once() -> None:
    """每个业务脚本与样式表只引用一次，避免新旧两个版本同时加载。"""
    html = INDEX_HTML.read_text(encoding="utf-8")
    groups = (
        ("js", BUMPED_SCRIPTS + BUMPED_1030["js"] + BUMPED_UI_1101["js"] + BUMPED_V029["js"]
            + BUMPED_SEMANTIC["js"] + BUMPED_V030["js"] + BUMPED_V031["js"] + BUMPED_FIX_1107["js"]
            + BUMPED_DARK["js"]
            + ("app.comment.semantic.js",) + NEW_PATROL["js"] + NEW_DARK["js"]
            + NEW_VIDEO_ANALYSIS["js"] + NEW_CREATOR_LAB["js"] + ("app.comment.ops.js",) + BUMPED_V036["js"]),
        ("css", BUMPED_1030["css"] + BUMPED_UI_1101["css"] + BUMPED_V029["css"]
            + BUMPED_DARK["css"]
            + ("style.comment.semantic.css",) + NEW_PATROL["css"] + NEW_VIDEO_ANALYSIS["css"]
            + NEW_CREATOR_LAB["css"] + ("style.comment.ops.css",) + BUMPED_V036["css"]),
    )
    for kind, names in groups:
        for name in set(names):
            assert len(re.findall(rf"/static/{kind}/" + re.escape(name) + r"\?", html)) == 1, name
