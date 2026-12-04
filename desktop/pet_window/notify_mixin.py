"""桌宠通知气泡、轻气泡台词与事件过滤。"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QRect, QTimer
from PySide6.QtWidgets import QApplication

from .assets import logger
from .speech_bubble import format_alert_html, format_speech_html


class NotifyMixin:
    """通知混入：独立聊天气泡弹窗、睡眠/交互台词气泡与应用级点击收起菜单。"""

    def _bubble_anchor_rects(self) -> tuple[QRect, QRect | None]:
        """返回桌宠外框矩形与当前屏可用工作区矩形，供气泡贴头顶定位。"""
        pet_rect = self.frameGeometry()
        screen_getter = getattr(self, "_current_screen", None)
        screen = screen_getter() if screen_getter is not None else None
        if screen is None:
            screen = QApplication.screenAt(pet_rect.center()) or QApplication.primaryScreen()
        screen_rect = screen.availableGeometry() if screen is not None else None
        return pet_rect, screen_rect

    def _sync_bubble_position(self) -> None:
        """桌宠移动/拖拽/飞行时同步头顶聊天气泡位置。"""
        bubble = getattr(self, "speech_bubble", None)
        if bubble is None or not bubble.isVisible():
            return
        pet_rect, screen_rect = self._bubble_anchor_rects()
        bubble.sync_position(pet_rect, screen_rect)

    def _on_bubble_dismissed(self) -> None:
        """用户轻戳气泡时立即收起当前消息或台词。"""
        if getattr(self, "_alert_visible", False):
            timer = getattr(self, "_notification_timer", None)
            if timer is not None:
                timer.stop()
            self.hide_notification()
            return
        speech_timer = getattr(self, "_speech_timer", None)
        if speech_timer is not None:
            speech_timer.stop()
        self.hide_speech_bubble()

    def show_notification(self, alert_data: dict):
        """显示预警通知聊天气泡，5 秒后自动隐藏。"""
        logger.info(f"[桌宠] 显示通知: {alert_data}")
        self._alert_visible = True

        speech_timer = getattr(self, "_speech_timer", None)
        if speech_timer is not None:
            speech_timer.stop()

        self.set_state(self.STATE_NOTIFY)

        title = alert_data.get("title", "新通知")
        message = alert_data.get("message", "")
        kind = "error" if str(alert_data.get("level", "")).lower() == "error" else "alert"
        rich_text = format_alert_html(title, message, kind=kind)

        bubble = getattr(self, "speech_bubble", None)
        if bubble is not None:
            pet_rect, screen_rect = self._bubble_anchor_rects()
            bubble.show_content(rich_text, kind=kind, pet_rect=pet_rect, screen_rect=screen_rect)
        elif hasattr(self, "notify_label"):
            self.notify_label.setText(rich_text)
            self.notify_label.show()

        if not hasattr(self, "_notification_timer"):
            self._notification_timer = QTimer(self)
            self._notification_timer.setSingleShot(True)
            self._notification_timer.timeout.connect(self.hide_notification)
        self._notification_timer.start(5000)

    def show_toast(self, toast_data: dict):
        """展示后端推送的高优先级错误 toast。"""
        title = str(toast_data.get("title") or "操作失败")
        message = str(toast_data.get("message") or "")
        if not message:
            return
        logger.warning("[桌宠] 错误通知: %s - %s", title, message)
        self.show_notification({"title": title, "message": message, "level": "error"})

    def show_speech_bubble(self, text: str, duration_ms: int = 3200):
        """展示 dsh-pet 睡眠/唤醒/拒绝等轻气泡文案；不覆盖正在展示的预警通知。"""
        if not text or getattr(self, "_alert_visible", False):
            return
        bubble = getattr(self, "speech_bubble", None)
        if bubble is not None:
            pet_rect, screen_rect = self._bubble_anchor_rects()
            bubble.show_content(
                format_speech_html(str(text)),
                kind="speech",
                pet_rect=pet_rect,
                screen_rect=screen_rect,
            )
        elif hasattr(self, "notify_label"):
            self.notify_label.setText(str(text))
            self.notify_label.show()
        else:
            return
        if not hasattr(self, "_speech_timer"):
            self._speech_timer = QTimer(self)
            self._speech_timer.setSingleShot(True)
            self._speech_timer.timeout.connect(self.hide_speech_bubble)
        self._speech_timer.start(max(200, int(duration_ms)))

    def hide_speech_bubble(self):
        """收起轻气泡文案（不干扰真实预警通知或当前睡眠态）。"""
        if getattr(self, "_alert_visible", False):
            return
        bubble = getattr(self, "speech_bubble", None)
        if bubble is not None:
            bubble.hide_bubble()
        elif hasattr(self, "notify_label"):
            self.notify_label.hide()

    def hide_notification(self):
        """隐藏预警通知气泡并恢复桌宠当前行为状态。"""
        self._alert_visible = False
        bubble = getattr(self, "speech_bubble", None)
        if bubble is not None:
            bubble.hide_bubble()
        elif hasattr(self, "notify_label"):
            self.notify_label.hide()
        refresher = getattr(self, "_refresh_pet_visual", None)
        if refresher is not None:
            refresher()
        else:
            self.set_state(self.STATE_IDLE)

    def eventFilter(self, watched, event):
        """处理应用级点击事件，点击菜单和桌宠之外区域时收起快捷菜单。"""
        if event.type() == QEvent.MouseButtonPress and hasattr(self, "menu_panel"):
            if self.menu_panel.isVisible():
                position = event.globalPosition().toPoint()
                inside_pet = self.geometry().contains(self.mapFromGlobal(position))
                inside_menu = self.menu_panel.geometry().contains(position)
                if not inside_pet and not inside_menu:
                    self._menu_hide_timer.start(120)
        return super().eventFilter(watched, event)
