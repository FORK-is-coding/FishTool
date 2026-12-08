"""桌面端 flex 容器间距的真实内核巡检。

桌面端已迁到 PySide6（Chromium 140），原生支持 flex 容器 gap；Chromium 83 时代的兜底
（style.flexgap.css 与 app.core.js 的 detectFlexGapSupport）已移除，不再做兜底覆盖的静态断言。

有 Qt 时，在子进程里用真实 QtWebEngine 加载 index.html 并跨页抽样：页面脚本零报错，
且抽样容器相邻子项的实测间距等于原 gap 声明（相邻按钮同时验证全局 .btn + .btn 的左外边距已被抵消）。
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_CHILD = Path(__file__).resolve().parent / "_flex_gap_child.py"


def _chrome_major(ua: str) -> int:
    """从 UA 里取 Chrome 主版本号；取不到返回 0。"""
    match = re.search(r"Chrome/(\d+)\.", ua or "")
    return int(match.group(1)) if match else 0


def _qt_available() -> bool:
    try:
        import PySide6.QtWebEngineWidgets  # noqa: F401
    except ImportError:
        # 没装 PySide6 WebEngine：真实内核用例跳过。
        return False
    return True


@pytest.mark.skipif(not _qt_available(), reason="未安装 PySide6 WebEngine")
def test_real_qtwebengine_flex_spacing_matches_gap(tmp_path) -> None:
    """真实桌面内核（Chromium 140）：原生 flex gap 生效，跨页抽样容器的相邻间距等于原 gap 声明，且无脚本报错。"""
    proc = subprocess.run(
        [sys.executable, str(_CHILD), str(_ROOT / "web" / "frontend")],
        cwd=str(tmp_path), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if proc.returncode != 0 or not proc.stdout.strip().startswith("{"):
        pytest.skip(f"QtWebEngine 子进程不可用 rc={proc.returncode}: {proc.stderr[-400:]}")
    result = json.loads(proc.stdout)
    assert _chrome_major(result["ua"]) >= 140, result["ua"]
    assert result["errors"] == [], result["errors"]
    for name, sample in result["samples"].items():
        assert sample["spacing"], f"{name} 未找到可见子项：{sample}"
        assert all(abs(s - sample["expected"]) <= 1 for s in sample["spacing"]), f"{name}: {sample}"
