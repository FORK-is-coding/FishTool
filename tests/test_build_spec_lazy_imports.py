"""打包配置与懒加载导出的契约（PR #168 回归）。

desktop/__init__.py、desktop/pet_window/__init__.py 用 ``__getattr__`` + ``import_module`` 按需加载子模块，
PyInstaller 的静态分析看不到这些目标。build.spec 不收集 desktop 子模块时，exe 一启动就报
``ModuleNotFoundError: No module named 'desktop.pet_window.base'``，主窗口和桌宠都起不来。

这里只读源码文本和 AST，不 import Qt，也不真正打包。
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "build.spec"
PET_INIT = ROOT / "desktop" / "pet_window" / "__init__.py"


def _exports() -> dict[str, str]:
    """读 desktop/pet_window/__init__.py 里的 _EXPORTS 字面量。"""
    tree = ast.parse(PET_INIT.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "_EXPORTS" for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError("desktop/pet_window/__init__.py 里找不到 _EXPORTS")


def test_build_spec_collects_lazily_imported_desktop_submodules():
    """spec 必须把 desktop 的全部子模块塞进 hiddenimports，且收集前把仓库根放进 sys.path。"""
    spec = SPEC.read_text(encoding="utf-8")
    assert "from PyInstaller.utils.hooks import collect_submodules" in spec
    assert re.search(r"hiddenimports\s*\+=\s*collect_submodules\(\s*['\"]desktop['\"]\s*\)", spec)
    assert "sys.path.insert(0, project_root)" in spec
    assert spec.index("sys.path.insert(0, project_root)") < spec.index("collect_submodules('desktop')")


def test_lazy_export_targets_exist_as_modules():
    """_EXPORTS 指向的每个子模块都要真实存在，否则源码运行同样会在首次访问时失败。"""
    exports = _exports()
    assert exports, "_EXPORTS 为空"
    for name, module in exports.items():
        assert module.startswith("."), f"{name} 应使用相对模块路径: {module}"
        rel = module[1:].replace(".", "/")
        candidates = (PET_INIT.parent / f"{rel}.py", PET_INIT.parent / rel / "__init__.py")
        assert any(p.is_file() for p in candidates), f"{name} -> {module} 对应的文件不存在"
