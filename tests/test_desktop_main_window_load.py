"""主窗口 loadFinished 回调不得在生产页面注入弹窗验收探针（#10）。

旧实现每次业务页加载完成后都会注入一段脚本：点击「加入群聊」「校验中奖名单」
按钮并删除 ``.app-modal-backdrop``，既会误删加载时真实弹出的提示，也让每次
加载都走一遍中奖名单校验入口。回调应只保留 ``__FISHTOOL_DESKTOP__`` 标记注入。

为什么不构造真实 MainWindow：
    WebEngine 只在子进程里构造（见 tests/test_desktop_webengine_isolation.py），因此这里用最小替身
    直接调用未绑定方法，只验证回调本身的行为。
"""
from __future__ import annotations

import pytest

# 模块级 import（PySide6 下导入顺序没有要求；保持在模块级只是为了收集期就暴露导入错误）
from desktop.main_window import MainWindow

WEB_URL = "http://localhost:8000"
DESKTOP_FLAG_SCRIPT = "window.__FISHTOOL_DESKTOP__ = true;"


class _Url:
    """QUrl 替身，仅提供 toString。"""

    def __init__(self, value: str) -> None:
        """保存 URL 文本。"""
        self._value = value

    def toString(self) -> str:  # noqa: N802 - 与 Qt API 同名
        """返回 URL 文本。"""
        return self._value


class _Page:
    """QWebEnginePage 替身，记录被注入的脚本。"""

    def __init__(self) -> None:
        """初始化脚本记录。"""
        self.scripts: list[str] = []

    def runJavaScript(self, script, *callback) -> None:  # noqa: N802 - 与 Qt API 同名
        """记录注入脚本，忽略回调。"""
        self.scripts.append(script)


class _View:
    """QWebEngineView 替身。"""

    def __init__(self, url: str) -> None:
        """保存当前 URL 与页面替身。"""
        self._url = url
        self._page = _Page()

    def url(self) -> _Url:
        """返回当前 URL。"""
        return _Url(self._url)

    def page(self) -> _Page:
        """返回页面替身。"""
        return self._page


class _Host:
    """承载 _on_web_load_finished 所需属性的最小宿主。"""

    web_url = WEB_URL

    def __init__(self, url: str) -> None:
        """构造指向给定 URL 的视图替身。"""
        self.web_view = _View(url)


def test_business_page_load_only_injects_desktop_flag():
    """业务页加载成功后只注入桌面标记，不再点击按钮或删除弹窗遮罩。"""
    host = _Host(f"{WEB_URL}/?desktop_start=1")

    MainWindow._on_web_load_finished(host, True)

    scripts = host.web_view.page().scripts
    assert scripts == [DESKTOP_FLAG_SCRIPT]
    for script in scripts:
        assert ".click()" not in script
        assert "app-modal-backdrop" not in script
        assert "lottery-verify-winners-button" not in script


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        (f"{WEB_URL}/?desktop_start=1", False),
        ("about:blank", True),
        ("data:text/html,loading", True),
    ],
)
def test_failed_or_placeholder_load_injects_nothing(url, ok):
    """加载失败或内嵌加载页（非 web_url）不注入任何脚本。"""
    host = _Host(url)

    MainWindow._on_web_load_finished(host, ok)

    assert host.web_view.page().scripts == []


def test_web_load_timeout_reloads_when_service_ready():
    """业务页超时未完成加载且后端就绪时自动重试，最多重试 2 次。"""
    class _RecoveryHost(_Host):
        def __init__(self) -> None:
            super().__init__(f"{WEB_URL}/?desktop_start=1")
            self._web_loaded_once = False
            self._web_load_retries = 0
            self.reloads = 0

        @staticmethod
        def check_web_service() -> bool:
            return True

        def load_web_ui(self) -> None:
            self.reloads += 1

    host = _RecoveryHost()
    MainWindow._on_web_load_timeout(host)
    MainWindow._on_web_load_timeout(host)
    MainWindow._on_web_load_timeout(host)  # 达到上限不再重试
    assert host.reloads == 2
    assert host._web_load_retries == 2


class _RetryHost(_Host):
    """记录 loadFinished 失败后是否排了自动重载。"""

    def __init__(self, *, loaded_once: bool) -> None:
        super().__init__(f"{WEB_URL}/?desktop_start=1")
        self._web_loaded_once = loaded_once
        self._web_load_retries = 0

    def load_web_ui(self) -> None:
        """不会被直接调用：重试经 QTimer.singleShot 排期。"""


def _capture_single_shot(monkeypatch) -> list:
    scheduled: list = []
    monkeypatch.setattr(
        "desktop.main_window.QTimer.singleShot",
        lambda ms, callback: scheduled.append((ms, callback)),
    )
    return scheduled


def test_failed_first_load_schedules_retry(monkeypatch):
    """首次加载就失败（服务刚起、连接被拒等）：1.5 秒后自动重试。"""
    scheduled = _capture_single_shot(monkeypatch)
    host = _RetryHost(loaded_once=False)

    MainWindow._on_web_load_finished(host, False)

    assert [ms for ms, _ in scheduled] == [1500]
    assert host._web_load_retries == 1


def test_failed_load_after_success_does_not_reload(monkeypatch):
    """加载成功过之后再报失败（导出 CSV 变成下载）：不重载，不打断当前页面和保存对话框。"""
    scheduled = _capture_single_shot(monkeypatch)
    host = _RetryHost(loaded_once=True)

    MainWindow._on_web_load_finished(host, False)

    assert scheduled == []
    assert host._web_load_retries == 0
    assert host.web_view.page().scripts == []


class _PageHost(_Host):
    """open_web_page 所需的窗口方法替身。"""

    def __init__(self, *, loaded_once: bool = True) -> None:
        super().__init__(f"{WEB_URL}/?desktop_start=1")
        self._web_loaded_once = loaded_once
        self.calls: list[str] = []

    def isMinimized(self) -> bool:  # noqa: N802 - 与 Qt API 同名
        return True

    def showNormal(self) -> None:  # noqa: N802
        self.calls.append("showNormal")

    def show_window(self) -> None:
        self.calls.append("show_window")

    def raise_(self) -> None:
        self.calls.append("raise_")


def test_open_web_page_shows_window_and_navigates():
    """桌宠「功能模块」菜单：还原并显示主窗口，再让网页切到对应页面。"""
    host = _PageHost()

    assert MainWindow.open_web_page(host, "video-analysis") is True

    assert host.calls == ["showNormal", "show_window", "raise_"]
    assert host.web_view.page().scripts == [
        "if (typeof navigateTo === 'function') navigateTo(\"video-analysis\");"
    ]


def test_open_web_page_rejects_unknown_page_and_waits_for_first_load():
    """不在页面白名单里的 id 一律拒绝（不拼进 JS）；业务页还没加载完只显示窗口。"""
    host = _PageHost()
    assert MainWindow.open_web_page(host, "config'); alert(1); ('") is False
    assert host.calls == []
    assert host.web_view.page().scripts == []

    pending = _PageHost(loaded_once=False)
    assert MainWindow.open_web_page(pending, "config") is True
    assert "show_window" in pending.calls
    assert pending.web_view.page().scripts == []


class _HealthHost:
    """check_web_service 所需的最小宿主替身（仅提供 web_port）。"""

    def __init__(self, web_port: int = 18765) -> None:
        self.web_port = web_port


def test_check_web_service_uses_loopback_httpx_without_env_proxy(monkeypatch):
    """健康检查直连 127.0.0.1:{web_port}/health，0.5s 超时且不读环境代理。"""
    import httpx

    seen = {}

    class _Resp:
        def __init__(self, status_code: int) -> None:
            self.status_code = status_code

    def fake_get(url, **kwargs):
        seen["url"] = url
        seen["kwargs"] = kwargs
        return _Resp(200)

    monkeypatch.setattr("desktop.main_window.httpx.get", fake_get)
    assert MainWindow.check_web_service(_HealthHost(18765)) is True
    assert seen["url"] == "http://127.0.0.1:18765/health"
    assert seen["kwargs"] == {"timeout": 0.5, "trust_env": False}

    monkeypatch.setattr("desktop.main_window.httpx.get", lambda url, **kwargs: _Resp(503))
    assert MainWindow.check_web_service(_HealthHost(18765)) is False

    def raise_connect_error(url, **kwargs):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr("desktop.main_window.httpx.get", raise_connect_error)
    assert MainWindow.check_web_service(_HealthHost(18765)) is False

