"""桌宠菜单：左键单击弹出的「功能模块」菜单，与右键 dsh-pet 内核菜单。"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QTimer, QUrl
from PySide6.QtGui import QCursor, QDesktopServices
from PySide6.QtWidgets import QApplication, QFileDialog, QMenu

from desktop.ui_theme import menu_style
from desktop.web_pages import WEB_PAGE_GROUPS

from .assets import logger, user_pet_packs_dir
from .dsh_kernel import SLINGSHOT_DOUBLE_MS


class MenuMixin:
    """菜单混入：左键单击 → 功能模块菜单（跳主界面对应页面）；右键 → 动作 / 形象 / 状态菜单。"""

    #: 单击后先等双击窗口（dsh-pet 弹弓判定 200ms）过去再弹菜单；这期间第二下按下会取消，
    #: 弹出的菜单就不会抢走双击弹弓、拖拽或空中接住的鼠标事件。
    MODULE_MENU_DELAY_MS = SLINGSHOT_DOUBLE_MS + 40

    @staticmethod
    def _find_main_window(method: str):
        """在顶层窗口里找带 ``method`` 方法的主窗口（鸭子类型，桌宠不 import 主窗口）。"""
        for widget in QApplication.topLevelWidgets():
            if callable(getattr(widget, method, None)):
                return widget
        return None

    def build_module_menu(self) -> QMenu:
        """构建功能模块菜单：顺序、编号与分组同网页侧栏（desktop.web_pages）。"""
        parent = self if hasattr(self, "windowFlags") else None
        menu = QMenu(parent)
        menu.setStyleSheet(menu_style())
        for index, group in enumerate(WEB_PAGE_GROUPS):
            if index:
                menu.addSeparator()
            for item in group:
                action = menu.addAction(f"{item.no}  {item.label}")
                action.triggered.connect(lambda _checked=False, page=item.page: self.open_module(page))
        return menu

    def show_module_menu(self, global_pos: QPoint | None = None) -> QMenu | None:
        """在指定全局坐标弹出功能模块菜单（非阻塞 popup）。"""
        if getattr(self, "_closing", False):
            return None
        self.hide_menu()
        menu = self.build_module_menu()
        self._module_menu = menu
        menu.popup(global_pos if global_pos is not None else QCursor.pos())
        return menu

    def _ensure_module_menu_timer(self) -> QTimer:
        timer = getattr(self, "_module_menu_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._on_module_menu_timeout)
            self._module_menu_timer = timer
        return timer

    def schedule_module_menu(self, global_pos: QPoint | None = None) -> bool:
        """单击桌宠后排期弹出功能模块菜单；没有主窗口（独立运行桌宠）时不弹。"""
        if getattr(self, "_closing", False) or self._find_main_window("open_web_page") is None:
            return False
        self._module_menu_pos = QPoint(global_pos) if global_pos is not None else None
        self._ensure_module_menu_timer().start(self.MODULE_MENU_DELAY_MS)
        return True

    def cancel_module_menu(self) -> None:
        """取消还没弹出的功能模块菜单（再次按下、右键、关窗时调用）。"""
        timer = getattr(self, "_module_menu_timer", None)
        if timer is not None:
            timer.stop()

    def _on_module_menu_timeout(self) -> None:
        if getattr(self, "_left_button_pressed", False) or getattr(self, "flight_active", False):
            return
        self.show_module_menu(getattr(self, "_module_menu_pos", None))

    def open_module(self, page: str) -> None:
        """让主窗口显示并切到指定功能模块页。"""
        self.hide_menu()
        try:
            main = self._find_main_window("open_web_page")
            if main is not None:
                main.open_web_page(page)
                return
            logger.warning("[桌宠] 未找到主窗口，无法打开功能模块 %s", page)
        except Exception as exc:
            logger.error("[桌宠] 打开功能模块失败 (%s): %s", page, exc, exc_info=True)

    def hide_menu(self):
        """收起功能模块菜单与右键菜单，并取消还没弹出的功能模块菜单。"""
        self.cancel_module_menu()
        for attr in ("_module_menu", "_context_menu"):
            menu = getattr(self, attr, None)
            if menu is not None:
                menu.hide()

    def build_context_menu(self) -> QMenu:
        """构建右键 dsh-pet 内核菜单（复用 ui_theme 白色档案样式）。"""
        parent = self if hasattr(self, "windowFlags") else None
        menu = QMenu(parent)
        menu.setStyleSheet(menu_style())

        open_action = menu.addAction("打开主面板")
        open_action.triggered.connect(self.open_main_panel)

        pack = getattr(self, "pet_pack", None)
        play_manual = getattr(self, "play_manual_animation", None)
        if pack is not None and play_manual is not None:
            anim_menu = menu.addMenu("切换动作")
            anim_menu.setStyleSheet(menu_style())

            def _add_group(title: str, names, *, kind: str = "action", no_mirror: bool = False):
                if not names:
                    return
                sub = anim_menu.addMenu(title)
                sub.setStyleSheet(menu_style())
                for anim_name in names:
                    act = sub.addAction(anim_name)
                    act.triggered.connect(
                        lambda _checked=False, n=anim_name, k=kind, nm=no_mirror: play_manual(
                            n, kind=k, no_mirror=nm
                        )
                    )

            _add_group("待机", pack.idle, kind="idle")
            _add_group("转向", pack.turn, kind="turn")
            _add_group("移动", pack.move_names(), kind="move")
            for cat in pack.categories:
                _add_group(cat.id, cat.actions, kind="action", no_mirror=cat.no_mirror)

        switch_pack = getattr(self, "switch_pet_pack", None)
        list_packs = getattr(self, "list_pet_packs", None)
        if pack is not None and switch_pack is not None and list_packs is not None:
            skin_menu = menu.addMenu("切换形象")
            skin_menu.setStyleSheet(menu_style())
            for item in list_packs():
                label = item.display_name
                if item.source_kind == "dsh-pack":
                    label = f"{label}（dsh-pet）"
                skin_act = skin_menu.addAction(label)
                skin_act.setCheckable(True)
                skin_act.setChecked(item.pack_id == pack.pack_id)
                skin_act.triggered.connect(
                    lambda _checked=False, pid=item.pack_id: switch_pack(pid)
                )

            skin_menu.addSeparator()
            import_dir_act = skin_menu.addAction("导入 dsh-pet 角色包（文件夹）…")
            import_dir_act.triggered.connect(lambda _checked=False: self._prompt_import_pet_pack_dir())

            import_file_act = skin_menu.addAction("导入 dsh-pet 角色包（配置/压缩包）…")
            import_file_act.triggered.connect(lambda _checked=False: self._prompt_import_pet_pack_file())

            open_dir_act = skin_menu.addAction("打开角色包目录")
            open_dir_act.triggered.connect(lambda _checked=False: self._open_pet_packs_dir())

        menu.addSeparator()

        sleeping = bool(getattr(getattr(self, "behavior", None), "sleeping", False))
        has_sleep = pack is None or bool(pack.sleep_sets) or sleeping
        if has_sleep:
            sleep_action = menu.addAction("起来" if sleeping else "睡觉")
            sleep_fn = getattr(self, "toggle_sleep", None)
            if sleep_fn is not None:
                sleep_action.triggered.connect(lambda _checked=False: sleep_fn())

        home_action = menu.addAction("回到原位")
        home_fn = getattr(self, "return_home", None)
        if home_fn is not None:
            home_action.triggered.connect(lambda _checked=False: home_fn())

        throw_action = menu.addAction("轻轻抛一下")
        throw_fn = getattr(self, "throw_with", None)
        if throw_fn is not None:
            throw_action.triggered.connect(lambda _checked=False: throw_fn(60.0, 0.85))

        menu.addSeparator()

        fixed_action = menu.addAction("固定不动")
        fixed_action.setCheckable(True)
        fixed_action.setChecked(bool(getattr(self, "fixed_enabled", False)))
        set_fixed = getattr(self, "set_fixed_enabled", None)
        if set_fixed is not None:
            fixed_action.toggled.connect(set_fixed)

        confine_action = menu.addAction("锁定当前屏幕")
        confine_action.setCheckable(True)
        confine_action.setChecked(bool(getattr(self, "confine_to_screen", False)))
        set_confine = getattr(self, "set_confine_to_screen", None)
        if set_confine is not None:
            confine_action.toggled.connect(set_confine)

        menu.addSeparator()

        quit_action = menu.addAction("关闭程序")
        quit_action.triggered.connect(self.close_application)
        return menu

    def show_context_menu(self, global_pos: QPoint | None = None) -> QMenu:
        """在指定全局坐标弹出右键菜单（非阻塞 popup，不卡住事件循环）。"""
        self.hide_menu()
        menu = self.build_context_menu()
        self._context_menu = menu
        menu.popup(global_pos if global_pos is not None else QCursor.pos())
        return menu

    def open_main_panel(self):
        """查找现有主窗口并调用其显示逻辑。"""
        try:
            main = self._find_main_window("show_window")
            if main is not None:
                main.show_window()
                self.hide_menu()
                return
            logger.warning("[桌宠] 未找到主窗口，无法打开主面板")
        except Exception as exc:
            logger.error(f"[桌宠] 打开主面板失败: {exc}", exc_info=True)

    def _run_pack_import(self, selected: str) -> None:
        if not selected:
            return
        importer = getattr(self, "import_pet_pack_from_path", None)
        if importer is None:
            return
        try:
            importer(selected)
        except Exception as exc:
            logger.warning("[桌宠] 导入角色包失败 (%s): %s", selected, exc)
            toast = getattr(self, "show_toast", None)
            if toast is not None:
                toast({"title": "导入角色包失败", "message": str(exc)})

    def _prompt_import_pet_pack_dir(self) -> None:
        """弹出文件夹选择器，直接导入 dsh-pet 角色包目录。"""
        parent = self if hasattr(self, "windowFlags") else None
        chosen = QFileDialog.getExistingDirectory(parent, "选择 dsh-pet 角色包文件夹")
        self._run_pack_import(chosen)

    def _prompt_import_pet_pack_file(self) -> None:
        """弹出文件选择器，直接导入 dsh-pet 角色包配置文件或 .zip 压缩包。"""
        parent = self if hasattr(self, "windowFlags") else None
        chosen, _filter = QFileDialog.getOpenFileName(
            parent,
            "选择 dsh-pet 角色包配置或压缩包",
            "",
            "dsh-pet 角色包 (*.zip *.json *.jsonc);;所有文件 (*.*)",
        )
        self._run_pack_import(chosen)

    def _open_pet_packs_dir(self) -> None:
        """在系统文件管理器中打开用户角色包目录，方便直接拖入 dsh-pet 角色包。"""
        packs_dir = user_pet_packs_dir()
        packs_dir.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(packs_dir)))
