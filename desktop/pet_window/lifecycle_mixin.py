"""桌宠生命周期：关闭程序与窗口关闭清理。"""

from __future__ import annotations

from PySide6.QtWidgets import QApplication

from .assets import logger


class LifecycleMixin:
    """生命周期混入：优雅退出应用与全量计时器/线程回收。"""

    def close_application(self):
        """调用现有主窗口退出逻辑，确保程序优雅清理资源。"""
        try:
            for widget in QApplication.topLevelWidgets():
                if hasattr(widget, "quit_application"):
                    self.hide_menu()
                    widget.quit_application()
                    return
            logger.warning("[桌宠] 未找到主窗口，无法执行退出逻辑")
        except Exception as exc:
            logger.error(f"[桌宠] 请求退出失败: {exc}", exc_info=True)

    def closeEvent(self, event):
        """窗口关闭事件：停掉所有物理/行为/动画计时器并关闭 WebSocket 线程。"""
        logger.info("[桌宠] 窗口关闭")
        self._closing = True
        self.hide_menu()
        if hasattr(self, "_menu_hide_timer"):
            self._menu_hide_timer.stop()

        drag_stop = getattr(self, "_stop_drag_follow", None)
        if drag_stop is not None:
            drag_stop()
        drag_press_timer = getattr(self, "_drag_press_timer", None)
        if drag_press_timer is not None:
            drag_press_timer.stop()

        inertia_stop = getattr(self, "_inertia_stop", None)
        if inertia_stop is not None:
            inertia_stop(save_position=False)
        pose_timer = getattr(self, "_pose_timer", None)
        if pose_timer is not None:
            pose_timer.stop()

        behavior_stop = getattr(self, "_stop_behavior", None)
        if behavior_stop is not None:
            behavior_stop()

        label = getattr(self, "image_label", None)
        stop_playback = getattr(label, "stop_playback", None)
        if stop_playback is not None:
            stop_playback()

        if hasattr(self, "_notification_timer"):
            self._notification_timer.stop()
        if hasattr(self, "_speech_timer"):
            self._speech_timer.stop()
        bubble = getattr(self, "speech_bubble", None)
        if bubble is not None:
            bubble.hide_bubble()
            bubble.close()
        webm_cache = getattr(self, "_webm_cache", None)
        if webm_cache is not None:
            webm_cache.shutdown()

        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)

        if hasattr(self, "ws_thread"):
            self.ws_thread.stop()
            self.ws_thread.wait(5000)

        event.accept()
