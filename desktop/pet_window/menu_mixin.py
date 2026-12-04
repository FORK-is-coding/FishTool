"""桌宠快捷卡片菜单与 dsh-pet 内核右键菜单。"""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QParallelAnimationGroup, QPoint, QPropertyAnimation, QUrl
from PySide6.QtGui import QCursor, QDesktopServices
from PySide6.QtWidgets import QApplication, QFileDialog, QMenu, QToolTip

from desktop.ui_theme import menu_style

from .assets import logger, user_pet_packs_dir
from .menu_panel import PetMenuPanel


class MenuMixin:
    """菜单混入：左键快捷卡片与右键 dsh-pet 动作菜单。"""

    def toggle_menu(self):
        """显示或收起桌宠快捷菜单，并播放淡入位移动画。"""
        if hasattr(self, "menu_panel") and self.menu_panel.isVisible():
            self.hide_menu()
            return
        self.show_menu()

    def _sync_menu_position(self):
        """根据桌宠当前全局坐标同步快捷卡片位置。"""
        if not hasattr(self, "menu_panel"):
            return
        origin = self.mapToGlobal(QPoint(0, 0))
        x = origin.x() + self.width() + 8
        y = origin.y()
        screen = QApplication.screenAt(origin) or QApplication.primaryScreen()
        if screen is not None:
            bounds = screen.availableGeometry()
            if x + self.menu_panel.width() > bounds.right():
                x = origin.x() - self.menu_panel.width() - 8
            x = max(bounds.left(), min(x, bounds.right() - self.menu_panel.width()))
            y = max(bounds.top(), min(y, bounds.bottom() - self.menu_panel.height()))
        self.menu_panel.move(QPoint(x, y))

    def show_menu(self):
        """创建并显示三个快捷卡片动作，复用已有主窗口接口。"""
        if not hasattr(self, "menu_panel"):
            self.menu_panel = PetMenuPanel()
            self.menu_panel.open_button.clicked.connect(self.open_main_panel)
            self.menu_panel.live_button.clicked.connect(self.show_pending_message)
            self.menu_panel.quit_button.clicked.connect(self.close_application)
        self._menu_hide_timer.stop()
        self._sync_menu_position()
        target = self.menu_panel.pos()
        self.menu_panel.move(target + QPoint(0, 8))
        self.menu_panel.setWindowOpacity(0.0)
        self.menu_panel.show()
        self.menu_panel.raise_()
        fade = QPropertyAnimation(self.menu_panel, b"windowOpacity")
        fade.setDuration(180)
        fade.setStartValue(0.0)
        fade.setEndValue(1.0)
        fade.setEasingCurve(QEasingCurve.OutCubic)
        slide = QPropertyAnimation(self.menu_panel, b"pos")
        slide.setDuration(180)
        slide.setStartValue(target + QPoint(0, 8))
        slide.setEndValue(target)
        slide.setEasingCurve(QEasingCurve.OutCubic)
        animation = QParallelAnimationGroup(self)
        animation.addAnimation(fade)
        animation.addAnimation(slide)
        self._menu_animation = animation
        animation.start()

    def hide_menu(self):
        """立即收起快捷菜单与上下文菜单并清理动画引用。"""
        if hasattr(self, "menu_panel"):
            self.menu_panel.hide()
        ctx_menu = getattr(self, "_context_menu", None)
        if ctx_menu is not None:
            ctx_menu.hide()
        self._menu_animation = None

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
            for widget in QApplication.topLevelWidgets():
                if hasattr(widget, "show_window"):
                    widget.show_window()
                    self.hide_menu()
                    return
            logger.warning("[桌宠] 未找到主窗口，无法打开主面板")
        except Exception as exc:
            logger.error(f"[桌宠] 打开主面板失败: {exc}", exc_info=True)

    def show_pending_message(self):
        """显示待更新提示，不触发任何业务或网络操作。"""
        QToolTip.showText(QCursor.pos(), "舆情预警实况功能待更新")
        self.hide_menu()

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
